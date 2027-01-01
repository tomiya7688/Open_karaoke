"""
#108.4 限定再解析の実行制御(RepairExecutor)。

RepairPlanの区間を、注入された`run_window`へ委譲して再解析し、結果のflagを元レポートへ反映する。
モデル推論・I/Oはここでは行わない(呼び出し側のAdapterが担う)。上限・キャンセル・時間上限・出典記録だけを守る。
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import dataclass, replace

from .adapters import AnalysisCancelled
from .contracts import ServiceError
from .quality_report import (
    Attempt,
    QualityFlag,
    QualityReport,
    QualityReportError,
    build_quality_report,
)
from .repair_planner import RepairPlan, RepairWindow

# 1区間の再解析結果。再評価したflag(曲全体のsample座標)を返す。空なら解消済み。
WindowRunner = Callable[[RepairWindow, "WindowMap"], tuple[QualityFlag, ...]]


@dataclass(frozen=True)
class WindowMap:
    """
    {
      責務: [WindowMap: 区間内のlocal sampleと曲全体のsong sampleの写像。範囲外は拒否する]
      フィールド: [song_start: 区間(文脈込み)の曲内開始sample, length: 区間の長さ(sample)]
    }
    """

    song_start: int
    length: int

    @classmethod
    def of(cls, window: RepairWindow) -> WindowMap:
        """
        {
          責務: [of: 再解析区間から文脈込みの写像を作る]
          処理: [1: 核の前後に文脈を足した範囲を求める]
          引数: [window: 再解析区間]
          戻り値: [WindowMap]
        }
        """
        start = window.start_sample - window.context_before
        return cls(start, window.end_sample + window.context_after - start)

    @property
    def song_end(self) -> int:
        """
        {
          責務: [song_end: 区間の曲内終端(半開)を返す]
          処理: [1: 開始に長さを足す]
          引数: []
          戻り値: [song sample]
        }
        """
        return self.song_start + self.length

    def to_song(self, local: int) -> int:
        """
        {
          責務: [to_song: local sampleを曲全体のsample indexへ写す]
          処理: [1: 範囲検査, 2: 開始位置を足す]
          引数: [local: 0..length]
          戻り値: [song sample]
          エラー: [QualityReportError: 区間外]
        }
        """
        if type(local) is not int or not 0 <= local <= self.length:
            raise QualityReportError("local sample is outside the repair window")
        return self.song_start + local

    def to_local(self, song: int) -> int:
        """
        {
          責務: [to_local: 曲全体のsample indexを区間内のlocal sampleへ写す]
          処理: [1: 範囲検査, 2: 開始位置を引く]
          引数: [song: 曲内sample]
          戻り値: [local sample]
          エラー: [QualityReportError: 区間外]
        }
        """
        if type(song) is not int or not self.song_start <= song <= self.song_end:
            raise QualityReportError("song sample is outside the repair window")
        return song - self.song_start


@dataclass(frozen=True)
class WindowOutcome:
    """
    {
      責務: [WindowOutcome: 1区間の再解析の結末。黙って捨てずに理由を残す]
      フィールド: [
        window: 対象区間, status: resolved|unresolved|failed|rejected|timed_out,
        passes: その区間を実行した回数, remaining: 反映後に残るflag
      ]
      補足: [
        timed_out は時間上限で実行を打ち切った区間。
        元のflag(またはその時点で残るflag)を保持する
      ]
    }
    """

    window: RepairWindow
    status: str
    passes: int
    remaining: tuple[QualityFlag, ...]


@dataclass(frozen=True)
class RepairResult:
    """
    {
      責務: [RepairResult: 計画の実行結果。反映後のflagと出典(attempt)を持つ]
      フィールド: [
        attempt: 実行した場合のrepair出典(未実行ならNone),
        outcomes: 区間ごとの結末, flags: 反映後の全flag
      ]
    }
    """

    attempt: Attempt | None
    outcomes: tuple[WindowOutcome, ...]
    flags: tuple[QualityFlag, ...]


def _inside(flag: QualityFlag, stage: str, mapping: WindowMap) -> bool:
    """
    {
      責務: [_inside: flagが区間の同じ段・範囲内にあるか]
      処理: [1: 段の一致, 2: 区間内に収まるか]
      引数: [flag: 対象, stage: 区間の段, mapping: 区間の写像]
      戻り値: [区間内ならTrue]
    }
    """
    return (
        flag.stage == stage
        and mapping.song_start <= flag.start_sample
        and flag.end_sample <= mapping.song_end
    )


def _deadline(max_seconds: float | None, clock: Callable[[], float]) -> float | None:
    """
    {
      責務: [_deadline: 時間上限から打ち切り時刻を求める(上限なしならNone)]
      処理: [
        1: 上限なしならNoneを返す(clockを読まない),
        2: 正の有限の実数か検査(boolと文字列は拒否),
        3: 現在時刻に上限を足す
      ]
      引数: [max_seconds: 時間上限(秒)、clock: 単調増加する時計(注入)]
      戻り値: [打ち切り時刻(clockの単位)、または None]
      エラー: [QualityReportError: 上限が正の有限の数でない]
    }
    """
    if max_seconds is None:
        return None
    if type(max_seconds) not in (int, float) or not math.isfinite(max_seconds) or max_seconds <= 0:
        raise QualityReportError("time budget must be a positive finite number of seconds")
    return clock() + max_seconds


def execute_plan(
    report: QualityReport,
    plan: RepairPlan,
    run_window: WindowRunner,
    cancelled: Callable[[], bool] = lambda: False,
    max_seconds: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> RepairResult:
    """
    {
      責務: [execute_plan: 計画の区間を上限内で再解析し、結果を元レポートのflagへ反映する]
      処理: [
        1: 計画が空なら何も呼ばず元flagを返す,
        2: 試行ごとに未解決の区間だけをrun_windowへ委譲(実行前に毎回キャンセル確認),
        3: 区間の実行前に時間上限を確認し、超えていれば残りをtimed_outにして打ち切る,
        4: 区間の失敗・不正な結果は元flagを保持し、他の区間を止めない,
        5: 解消した区間の元flagを除き、未解消は再評価flagで置き換える,
        6: 1区間も実行しなかった試行は回数に数えず、
           実行した場合のみ親hash付きのrepair出典を付けて返す
      ]
      引数: [
        report: 元レポート, plan: 計画, run_window: 区間実行(注入),
        cancelled: 中止判定, max_seconds: 時間上限(秒、Noneなら無制限),
        clock: 単調時計(注入、既定はtime.monotonic)
      ]
      戻り値: [RepairResult]
      副作用: [run_windowが持つもの以外なし(clockは時間上限指定時のみ読む)]
      エラー: [
        AnalysisCancelled: 中止された場合(部分結果は返さない),
        QualityReportError: 計画が別のレポート用に作られた場合、または時間上限が不正な場合
      ]
      補足: [
        attemptの親は計画の入力指紋(元レポートhash)。精度の改善は主張しない。
        時間上限は実行時だけの制約で計画には含めない(計画の指紋は変えない)。
        区間の実行中は打ち切らない(runner側の責務)。そのため結果は時間に依存しうる
      ]
    }
    """
    if plan.input_fingerprint != report.sha256():
        raise QualityReportError("repair plan was made for a different report")
    deadline = _deadline(max_seconds, clock)
    if not plan.actionable:
        return RepairResult(None, (), report.flags)
    state = {
        window: WindowOutcome(
            window,
            "unresolved",
            0,
            tuple(f for f in report.flags if _inside(f, window.stage, WindowMap.of(window))),
        )
        for window in plan.windows
    }
    passes_used = 0
    for _ in range(plan.budget.max_attempts):
        pending = [w for w, o in state.items() if o.status == "unresolved"]
        if not pending:
            break
        ran = False
        for window in pending:
            if cancelled():
                raise AnalysisCancelled
            if deadline is not None and clock() >= deadline:
                state[window] = replace(state[window], status="timed_out")
                continue
            state[window] = _run_one(state[window], window, run_window)
            ran = True
        if ran:
            passes_used += 1
        else:
            break
    kept = [
        f
        for f in report.flags
        if not any(_inside(f, w.stage, WindowMap.of(w)) for w in plan.windows)
    ]
    for outcome in state.values():
        kept.extend(outcome.remaining)
    attempt = Attempt(passes_used, "repair", plan.input_fingerprint)
    return RepairResult(
        attempt,
        tuple(state.values()),
        tuple(sorted(kept, key=QualityFlag.sort_key)),
    )


def _run_one(
    outcome: WindowOutcome, window: RepairWindow, run_window: WindowRunner
) -> WindowOutcome:
    """
    {
      責務: [_run_one: 1区間を1回実行し、結果を検証して結末を更新する]
      処理: [1: run_windowを呼ぶ, 2: 例外・不正なflagは元を保持, 3: 空なら解消]
      引数: [outcome: 現在の結末, window: 区間, run_window: 実行関数]
      戻り値: [更新後のWindowOutcome]
    }
    """
    mapping = WindowMap.of(window)
    passes = outcome.passes + 1
    try:
        found = run_window(window, mapping)
    except (ServiceError, QualityReportError):
        return WindowOutcome(window, "failed", passes, outcome.remaining)
    if not isinstance(found, tuple) or any(
        not isinstance(f, QualityFlag) or not _inside(f, window.stage, mapping) for f in found
    ):
        return WindowOutcome(window, "rejected", passes, outcome.remaining)
    return WindowOutcome(window, "unresolved" if found else "resolved", passes, found)


def finalize_report(report: QualityReport, result: RepairResult) -> QualityReport:
    """
    {
      責務: [finalize_report: 反映後のflagと出典から新しい品質レポートを組む]
      処理: [1: 未実行なら元レポートをそのまま返す, 2: 元の入力・段モデル・閾値を引き継ぐ]
      引数: [report: 元レポート, result: 実行結果]
      戻り値: [QualityReport(repair実行時はkind=repairで親hash付き)]
      エラー: [QualityReportError: 契約違反]
    }
    """
    if result.attempt is None:
        return report
    return build_quality_report(
        options=report.options,
        assessor_version=report.assessor.model_version,
        inputs=report.inputs,
        stage_models=dict(report.stage_models),
        flags=result.flags,
        attempt=result.attempt,
    )
