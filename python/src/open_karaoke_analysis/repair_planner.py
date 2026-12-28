"""
#108.3 限定再解析の計画(RepairPlanner)。

品質レポートの診断flagから、再解析すべき段・区間・予算・下流無効化を決める純関数。
I/O・モデル推論・時計・乱数は持たない。計画を作るだけで実行はしない(108.4で実行する)。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

from .quality_report import (
    INTEGRITY_CODE,
    STAGES,
    QualityFlag,
    QualityReport,
    QualityReportError,
)

PLAN_VERSION = 1
MAX_SAMPLES = 30 * 60 * 48_000
MAX_CONTEXT_SAMPLES = 10 * 48_000

# 診断コードから再解析の起点段へ対応付ける。ここに無いコードは再解析しない。
REPAIRABLE_CODES = {
    "whisper_repeat": "lyrics",
    "whisper_hallucination": "lyrics",
    "alignment_low_coverage": "alignment",
    "boundary_inconsistent": "alignment",
}

# 起点段が変わったとき無効化すべき下流段。成果物の依存DAGに従う(設計書の表と対応)。
DOWNSTREAM = {
    "stems": ("lyrics", "alignment", "pitch", "events", "notes"),
    "lyrics": ("alignment", "events", "notes"),
    "alignment": ("events", "notes"),
    "pitch": ("events", "notes"),
    "events": ("notes",),
    "notes": (),
}


def _fail(message: str) -> QualityReportError:
    """
    {
      責務: [_fail: 計画の契約違反を表す例外を作る]
      処理: [1: 説明からQualityReportErrorを生成]
      引数: [message: 説明]
      戻り値: [QualityReportError]
    }
    """
    return QualityReportError(message)


@dataclass(frozen=True)
class RepairBudget:
    """
    {
      責務: [RepairBudget: 再解析の上限。無制限の再実行を防ぐ版付きの設定]
      フィールド: [
        max_attempts: 計画全体の再試行回数(1..3),
        max_windows: 再解析する区間の上限(1..16),
        max_window_samples: 文脈込みの1区間の上限(48 kHz sample数),
        context_samples: 前後に足す文脈(48 kHz sample数, 0..10秒)
      ]
    }
    """

    max_attempts: int = 1
    max_windows: int = 4
    max_window_samples: int = 30 * 48_000
    context_samples: int = 2 * 48_000

    def __post_init__(self) -> None:
        """
        {
          責務: [__post_init__: 予算の範囲を検証する]
          処理: [1: 試行回数, 2: 区間数, 3: 区間長, 4: 文脈長]
          引数: []
          戻り値: []
          エラー: [QualityReportError: 範囲外・整数でない]
        }
        """
        for name, value, low, high in (
            ("max_attempts", self.max_attempts, 1, 3),
            ("max_windows", self.max_windows, 1, 16),
            ("max_window_samples", self.max_window_samples, 1, MAX_SAMPLES),
            ("context_samples", self.context_samples, 0, MAX_CONTEXT_SAMPLES),
        ):
            if type(value) is not int or not low <= value <= high:
                raise _fail(f"{name} must be an integer in {low}..{high}")


@dataclass(frozen=True)
class RepairWindow:
    """
    {
      責務: [RepairWindow: 再解析する1区間。核(指摘の併合区間)と前後の文脈を分けて持つ]
      フィールド: [
        stage: 起点段, start_sample/end_sample: 核の半開区間(48 kHz),
        context_before/context_after: 前後の文脈sample数
      ]
    }
    """

    stage: str
    start_sample: int
    end_sample: int
    context_before: int
    context_after: int

    def to_dict(self) -> dict:
        """
        {
          責務: [to_dict: 決定的な辞書にする]
          処理: [1: 全フィールドを固定順で列挙]
          引数: []
          戻り値: [辞書]
        }
        """
        return {
            "stage": self.stage,
            "start_sample": self.start_sample,
            "end_sample": self.end_sample,
            "context_before": self.context_before,
            "context_after": self.context_after,
        }


@dataclass(frozen=True)
class SkippedRepair:
    """
    {
      責務: [SkippedRepair: 再解析しなかった指摘と理由。黙って捨てない]
      フィールド: [
        code: 指摘コード, stage: 対象段, start_sample/end_sample: 範囲,
        reason: 理由コード
      ]
    }
    """

    code: str
    stage: str
    start_sample: int
    end_sample: int
    reason: str

    def to_dict(self) -> dict:
        """
        {
          責務: [to_dict: 決定的な辞書にする]
          処理: [1: 全フィールドを固定順で列挙]
          引数: []
          戻り値: [辞書]
        }
        """
        return {
            "code": self.code,
            "stage": self.stage,
            "start_sample": self.start_sample,
            "end_sample": self.end_sample,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class RepairPlan:
    """
    {
      責務: [RepairPlan: 限定再解析の計画。同じ入力・予算からは同じ計画と指紋になる]
      フィールド: [
        plan_version: 計画の版, input_fingerprint: 元レポートのsha256,
        budget: 予算, selected_stages: 再解析する起点段(段順),
        windows: 区間(段順・時刻順), invalidated_stages: 無効化する下流段(段順),
        skipped: 見送った指摘, plan_sha256: 計画本体の指紋
      ]
    }
    """

    input_fingerprint: str
    budget: RepairBudget
    selected_stages: tuple[str, ...]
    windows: tuple[RepairWindow, ...]
    invalidated_stages: tuple[str, ...]
    skipped: tuple[SkippedRepair, ...] = field(default_factory=tuple)

    @property
    def actionable(self) -> bool:
        """
        {
          責務: [actionable: 実際に再解析する区間があるか]
          処理: [1: 区間の有無を判定]
          引数: []
          戻り値: [区間が1つ以上あればTrue]
        }
        """
        return bool(self.windows)

    def body(self) -> dict:
        """
        {
          責務: [body: 指紋の対象になる計画本体を決定的な辞書で返す]
          処理: [1: 予算・段・区間・無効化・見送りを固定順で列挙]
          引数: []
          戻り値: [plan_sha256を含まない辞書]
        }
        """
        return {
            "plan_version": PLAN_VERSION,
            "input_fingerprint": self.input_fingerprint,
            "budget": {
                "max_attempts": self.budget.max_attempts,
                "max_windows": self.budget.max_windows,
                "max_window_samples": self.budget.max_window_samples,
                "context_samples": self.budget.context_samples,
            },
            "selected_stages": list(self.selected_stages),
            "windows": [window.to_dict() for window in self.windows],
            "invalidated_stages": list(self.invalidated_stages),
            "skipped": [item.to_dict() for item in self.skipped],
        }

    def to_json(self) -> str:
        """
        {
          責務: [to_json: 指紋付きの決定的なJSON文字列にする]
          処理: [1: body+plan_sha256を、キー順固定・非ASCII可で直列化]
          引数: []
          戻り値: [JSON文字列]
          エラー: [ValueError: NaN等が混入した場合]
        }
        """
        document = self.body()
        document["plan_sha256"] = self.plan_sha256()
        return json.dumps(document, sort_keys=True, ensure_ascii=False, allow_nan=False)

    def plan_sha256(self) -> str:
        """
        {
          責務: [plan_sha256: 計画本体の指紋を返す]
          処理: [1: bodyを正規JSONにしてsha256]
          引数: []
          戻り値: [64桁の小文字16進数]
        }
        """
        canonical = json.dumps(self.body(), sort_keys=True, ensure_ascii=False, allow_nan=False)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _closure(stages: set[str]) -> tuple[str, ...]:
    """
    {
      責務: [_closure: 起点段から下流段の到達閉包を段順で返す]
      処理: [1: DOWNSTREAMを反復で辿る, 2: 段順に並べ直す]
      引数: [stages: 起点段の集合]
      戻り値: [起点を含まない下流段のタプル(段順)]
    }
    """
    reached: set[str] = set()
    frontier = list(stages)
    while frontier:
        current = frontier.pop()
        for nxt in DOWNSTREAM[current]:
            if nxt not in reached:
                reached.add(nxt)
                frontier.append(nxt)
    return tuple(stage for stage in STAGES if stage in reached and stage not in stages)


def _merge(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """
    {
      責務: [_merge: 重なる半開区間を併合する]
      処理: [1: 開始順に並べる, 2: 重なり・接触を1つにまとめる]
      引数: [spans: (start, end)の一覧]
      戻り値: [併合後の(start, end)一覧(昇順)]
    }
    """
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _unchanged_flags(
    report: QualityReport, previous: QualityReport | None
) -> frozenset[QualityFlag]:
    """
    {
      責務: [_unchanged_flags: 前回レポートから変化していない指摘を返す]
      処理: [
        1: 前回が無い、または評価器・入力・段モデルが違えば空にする(迷う時は再実行側),
        2: 前回と全項目が一致する指摘を集める
      ]
      引数: [report: 今回のレポート, previous: 前回のレポート]
      戻り値: [変化していない指摘の集合]
    }
    """
    if previous is None or (previous.assessor, previous.inputs, previous.stage_models) != (
        report.assessor,
        report.inputs,
        report.stage_models,
    ):
        return frozenset()
    return frozenset(report.flags) & frozenset(previous.flags)


def plan_repairs(
    report: QualityReport,
    budget: RepairBudget,
    duration_samples: int,
    previous: QualityReport | None = None,
) -> RepairPlan:
    """
    {
      責務: [plan_repairs: 品質レポートから限定再解析の計画を作る純関数]
      処理: [
        1: 前回から変化した再解析可能な診断だけを段ごとに区間化し、文脈を足して曲長に切り詰める,
        2: 同段の重なる区間を併合する,
        3: 予算超過・区間長超過の指摘は理由付きで見送る,
        4: 起点段の下流閉包を無効化対象にする,
        5: 指紋付きの計画を返す
      ]
      引数: [
        report: 品質レポート, budget: 予算, duration_samples: 曲長(48 kHz sample数),
        previous: 再解析を試し終えた前回のレポート(省略時は全指摘が対象)
      ]
      戻り値: [RepairPlan。再解析対象が無ければactionableはFalse]
      エラー: [QualityReportError: 曲長が不正]
      補足: [integrity_violationは再解析で直らないため見送る。精度の改善は主張しない]
    }
    """
    if type(duration_samples) is not int or not 1 <= duration_samples <= MAX_SAMPLES:
        raise _fail("duration_samples must be a positive integer within the song limit")
    fingerprint = report.sha256()
    skipped: list[SkippedRepair] = []
    spans: dict[str, list[tuple[int, int]]] = {}
    unchanged = _unchanged_flags(report, previous)
    for flag in report.flags:
        if flag.code == INTEGRITY_CODE:
            skipped.append(_skip(flag, "not_repairable"))
            continue
        if flag.code not in REPAIRABLE_CODES:
            skipped.append(_skip(flag, "unknown_code"))
            continue
        if flag in unchanged:
            skipped.append(_skip(flag, "unchanged"))
            continue
        spans.setdefault(REPAIRABLE_CODES[flag.code], []).append(
            (flag.start_sample, flag.end_sample)
        )
    candidates: list[RepairWindow] = []
    for stage in STAGES:
        for start, end in _merge(spans.get(stage, [])):
            before = min(budget.context_samples, start)
            after = min(budget.context_samples, duration_samples - end)
            if end - start + before + after > budget.max_window_samples:
                skipped.append(_skip_span(stage, start, end, "window_too_long"))
                continue
            candidates.append(RepairWindow(stage, start, end, before, after))
    kept = candidates[: budget.max_windows]
    for overflow in candidates[budget.max_windows :]:
        skipped.append(
            _skip_span(overflow.stage, overflow.start_sample, overflow.end_sample, "over_budget")
        )
    selected = tuple(stage for stage in STAGES if any(w.stage == stage for w in kept))
    return RepairPlan(
        input_fingerprint=fingerprint,
        budget=budget,
        selected_stages=selected,
        windows=tuple(kept),
        invalidated_stages=_closure(set(selected)),
        skipped=tuple(skipped),
    )


def _skip(flag: QualityFlag, reason: str) -> SkippedRepair:
    """
    {
      責務: [_skip: 指摘を見送り記録にする]
      処理: [1: 指摘の範囲と理由をSkippedRepairへ写す]
      引数: [flag: 対象指摘, reason: 理由コード]
      戻り値: [SkippedRepair]
    }
    """
    return SkippedRepair(flag.code, flag.stage, flag.start_sample, flag.end_sample, reason)


def _skip_span(stage: str, start: int, end: int, reason: str) -> SkippedRepair:
    """
    {
      責務: [_skip_span: 併合後の区間を見送り記録にする]
      処理: [1: 区間と理由をSkippedRepairへ写す]
      引数: [stage: 段, start/end: 核の区間, reason: 理由コード]
      戻り値: [SkippedRepair(code は区間に対応する段の代表コード)]
    }
    """
    return SkippedRepair("merged_span", stage, start, end, reason)
