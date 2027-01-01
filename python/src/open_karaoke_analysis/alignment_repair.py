"""
#108.4b-1 歌詞区間の共同再整列(重なりの限定再解析)。

隣り合う区間のASR窓が重なると、区間ごとに独立して解いた整列は順序を保証しない。
重なる区間の文字を連結して1本のCTC経路で解けば、経路が単調なので順序・非重複が構成上保証される。
ここでは再整列と採用判定だけを行い、元を悪化させる結果は採用しない(整列が正しい保証ではない)。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any

from .alignment import (
    aggregate_units,
    align_with_tail_trim,
    extend_to_next_onset,
    needs_inference,
    read_segment_audio,
    segment_emissions,
    token_char,
)
from .alignment_text import RATE, normalized_chars
from .contracts import ServiceError
from .ctc_alignment import frame_samples
from .quality_report import QualityFlag, QualityReport
from .repair_executor import RepairResult, WindowMap, execute_plan
from .repair_planner import RepairPlan, RepairWindow

MAX_WINDOW_SAMPLES = 30 * RATE
MAX_CHARS = 512
MAX_LINES = 4  # 通常は重なる2区間。重なりが連鎖する場合の上限


@dataclass(frozen=True)
class RealignOutcome:
    """
    {
      責務: [RealignOutcome: 共同再整列の結末。採用しない場合も理由と比較値を残す]
      フィールド: [
        accepted: 採用したか, reason: 不採用の理由(採用ならNone),
        lines: 採用した新しい整列行(不採用なら空),
        original_mean/repaired_mean: 文字scoreの平均(比較できなければNone)
      ]
    }
    """

    accepted: bool
    reason: str | None
    lines: tuple[dict, ...]
    original_mean: float | None
    repaired_mean: float | None


def _reject(reason: str, original: float | None = None, repaired: float | None = None):
    """
    {
      責務: [_reject: 不採用の結末を作る]
      処理: [1: 理由と比較値だけを持つ不採用を返す]
      引数: [reason: 理由, original/repaired: 平均score(任意)]
      戻り値: [RealignOutcome]
    }
    """
    return RealignOutcome(False, reason, (), original, repaired)


def _original_mean(lines: Sequence[dict]) -> float | None:
    """
    {
      責務: [_original_mean: 元の整列の文字score平均。1文字でもscoreが無ければ比較不能としてNone]
      処理: [1: 全文字のscoreを集める, 2: 欠けがあればNone, 3: 平均]
      引数: [lines: 元の整列行]
      戻り値: [平均またはNone]
    }
    """
    scores = [c.get("score") for line in lines for c in line.get("characters", [])]
    if not scores or any(not isinstance(s, int | float) or isinstance(s, bool) for s in scores):
        return None
    return sum(scores) / len(scores)


def realign_adjacent(
    lines: Sequence[dict],
    audio: Any,
    backend: Any,
    options: dict,
    checkpoint: Callable[[], None],
    previous_end: int | None = None,
    next_start: int | None = None,
) -> RealignOutcome:
    """
    {
      責務: [realign_adjacent: 隣り合う区間を1本のCTC経路で共同再整列し、悪化しない時だけ採用する]
      処理: [
        1: 区間数・窓の長さ(30秒)・文字数(512)・語彙を検査(超過は理由付きで不採用),
        2: 元のASR窓の和集合を初回と同じ前処理(`read_segment_audio`)で読む,
        3: 連結した文字を共同CTCで解き(trim_silent_tail有効時は根拠の無い末尾を除く)、
           frameを和集合全体でsampleへ写す,
        4: 全文字整列済み・順序通り・窓内・窓外の隣接と非重複・平均scoreが元以上、の時だけ採用
      ]
      引数: [
        lines: 時刻順の元の整列行(alignment.jsonのlines),
        audio: 48 kHz float32のsoundfile.SoundFile, backend: 準備済みのCTC backend,
        options: 整列options(min_token_scoreとunit_kindなど), checkpoint: 中断確認,
        previous_end/next_start: 窓の外の隣接区間の確定時刻(無ければNone)
      ]
      戻り値: [RealignOutcome]
      副作用: [なし(音声読取とbackend推論のみ)]
      エラー: [ServiceError: 音声が不正・emission不正(整列側の契約違反)]
      補足: [採用は「悪化させない」ことの保証であり、整列が正しい保証ではない]
    }
    """
    if not 1 <= len(lines) <= MAX_LINES:
        return _reject("line_count")
    starts = [line["asr_start_sample"] for line in lines]
    if any(
        line["asr_start_sample"] >= line["asr_end_sample"] for line in lines
    ) or starts != sorted(starts):
        return _reject("unordered_lines")
    start = min(starts)
    end = max(line["asr_end_sample"] for line in lines)
    if not 0 <= start < end <= audio.frames:
        return _reject("window_outside_audio")
    if end - start > MAX_WINDOW_SAMPLES:
        return _reject("window_too_long")
    per_line = [normalized_chars(line["text"]) for line in lines]
    total = sum(len(chars) for chars in per_line)
    if not all(per_line):
        return _reject("no_alignable_text")
    if total > MAX_CHARS:
        return _reject("text_too_large")
    substitute = options.get("substitute_unsupported", False)
    if any(
        token_char(c["char"], backend.vocabulary, substitute) is None for ch in per_line for c in ch
    ):
        return _reject("out_of_vocabulary")
    original = _original_mean(lines)
    mono, audio_flags, non_silent = read_segment_audio(audio, start, end)
    if not needs_inference(mono, non_silent, "".join(line["text"] for line in lines)):
        return _reject("digital_silence_or_too_short", original)
    checkpoint()
    emissions = segment_emissions(backend, mono)
    checkpoint()
    resolved = [
        token_char(c["char"], backend.vocabulary, substitute) for ch in per_line for c in ch
    ]
    tokens = [backend.vocabulary[r[0]] for r in resolved]
    spans, trimmed = align_with_tail_trim(emissions, tokens, backend.blank_id, options, checkpoint)
    if spans is None:
        return _reject("no_ctc_path", original)
    minimum = options["min_token_score"]
    onset = options.get("onset_timing", False)
    if not onset and any(span.score < minimum for span in spans):
        mean = sum(span.score for span in spans) / len(spans)
        return _reject("low_acoustic_score", original, mean)
    placed = iter(spans)
    result: list[dict] = []
    for line, chars in zip(lines, per_line, strict=True):
        rows = []
        for char in chars:
            span = next(placed)
            changed = token_char(char["char"], backend.vocabulary, substitute)
            first, last = frame_samples(
                span.start_frame, span.end_frame, len(emissions), start, end
            )
            if last <= first:
                return _reject("zero_length_character", original)
            rows.append(
                {
                    **char,
                    **({"substituted_as": changed[0]} if changed and changed[1] else {}),
                    "start_sample": first,
                    "end_sample": last,
                    "status": "aligned",
                    "score": span.score,
                    "observed_span": {"start_sample": first, "end_sample": last},
                }
            )
        if onset:
            extend_to_next_onset(rows)
        # 末尾を除いた印は、末尾を含む最後の行だけに付ける。
        tail_flags = ["silent_tail_trimmed"] if trimmed and line is lines[-1] else []
        result.append(
            {
                "id": line["id"],
                "text": line["text"],
                "characters": rows,
                "asr_start_sample": line["asr_start_sample"],
                "asr_end_sample": line["asr_end_sample"],
                "start_sample": rows[0]["start_sample"],
                "end_sample": rows[-1]["end_sample"],
                "status": "aligned",
                "timing_confidence": None,
                # 窓の重なりは再整列後も残るため、そのレビュー印だけ引き継ぐ。
                "flags": [
                    *audio_flags,
                    *(
                        f
                        for f in line.get("flags", [])
                        if f
                        in ("overlapping_asr_windows_review", "unsupported_characters_substituted")
                    ),
                    "joint_realigned",
                    *tail_flags,
                ],
                "words": aggregate_units(line["text"], rows, options["unit_kind"], line["id"]),
                "frame_count": len(emissions),
            }
        )
    repaired = sum(r["score"] for line in result for r in line["characters"]) / total
    for before, after in zip(result, result[1:], strict=False):
        if before["end_sample"] > after["start_sample"]:
            return _reject("still_overlapping", original, repaired)
    if previous_end is not None and previous_end > result[0]["start_sample"]:
        return _reject("neighbour_overlap", original, repaired)
    if next_start is not None and next_start < result[-1]["end_sample"]:
        return _reject("neighbour_overlap", original, repaired)
    if any(not start <= line["start_sample"] < line["end_sample"] <= end for line in result):
        return _reject("outside_window", original, repaired)
    # 一部の行だけscoreがある時も、score済みの行は悪化させない(未整列の行は比較対象が無い)。
    baseline = [
        (sum(c["score"] for c in before["characters"]), len(before["characters"]))
        for before in lines
        if _original_mean([before]) is not None
    ]
    if baseline:
        scored = {before["id"] for before in lines if _original_mean([before]) is not None}
        now = [r for line in result if line["id"] in scored for r in line["characters"]]
        if sum(r["score"] for r in now) / len(now) < sum(b[0] for b in baseline) / sum(
            b[1] for b in baseline
        ):
            return _reject("score_regressed", original, repaired)
    return RealignOutcome(True, None, tuple(result), original, repaired)


def _interval(line: dict) -> tuple[int, int]:
    """
    {
      責務: [_interval: 行が曲の中で占める区間。整列済みなら整列時刻、でなければASR窓]
      処理: [1: 整列済みか判定, 2: 区間を返す]
      引数: [line: 整列行]
      戻り値: [(開始sample, 終了sample)]
    }
    """
    if line.get("status") == "aligned":
        return line["start_sample"], line["end_sample"]
    return line["asr_start_sample"], line["asr_end_sample"]


def repair_overlaps(
    lines: Sequence[dict],
    audio: Any,
    backend: Any,
    options: dict,
    checkpoint: Callable[[], None],
) -> tuple[list[dict], list[dict]]:
    """
    {
      責務: [repair_overlaps: 重なる隣接行の連なりごとに共同再整列を試し、採用した行だけ差し替える]
      処理: [
        1: 行を区間の開始順に並べ、重なる行を連なり(グループ)にまとめる,
        2: 2行以上のグループごとに`realign_adjacent`を呼ぶ(窓の外の隣接の確定時刻を渡す),
        3: 採用した行だけ元の位置へ戻し、採否と理由をすべて記録する
      ]
      引数: [lines: 元の整列行, audio/backend/options/checkpoint: `realign_adjacent`と同じ]
      戻り値: [(差し替え後の行(元と同じ順), 記録のリスト)]
      副作用: [なし(入力のlinesは変更しない)]
      エラー: [ServiceError: 音声が不正(整列側の契約違反)]
      補足: [記録のbeforeは再整列前の区間。採用しなかったグループも理由付きで残す]
    }
    """
    order = sorted(range(len(lines)), key=lambda i: _interval(lines[i]))
    groups: list[list[int]] = []
    reach = None
    for index in order:
        start, end = _interval(lines[index])
        if groups and reach is not None and start < reach:
            groups[-1].append(index)
            reach = max(reach, end)
        else:
            groups.append([index])
            reach = end
    result = list(lines)
    records: list[dict] = []
    position = {i: n for n, i in enumerate(order)}
    for group in groups:
        if len(group) < 2:
            continue
        checkpoint()
        members = sorted(group, key=lambda i: lines[i]["asr_start_sample"])
        first, last = min(position[i] for i in group), max(position[i] for i in group)
        # 手前の連なり全体の到達点(開始順の最後の行の終端とは限らない)を使う。
        previous_end = max((_interval(result[i])[1] for i in order[:first]), default=None)
        next_start = _interval(lines[order[last + 1]])[0] if last + 1 < len(order) else None
        outcome = realign_adjacent(
            [lines[i] for i in members], audio, backend, options, checkpoint,
            previous_end, next_start,
        )  # fmt: skip
        if outcome.accepted:
            for i, repaired in zip(members, outcome.lines, strict=True):
                result[i] = repaired
        records.append(
            {
                "line_ids": [lines[i]["id"] for i in members],
                "accepted": outcome.accepted,
                "reason": outcome.reason,
                "original_mean": outcome.original_mean,
                "repaired_mean": outcome.repaired_mean,
                "before": [
                    {
                        "id": lines[i]["id"],
                        "start_sample": _interval(lines[i])[0],
                        "end_sample": _interval(lines[i])[1],
                    }
                    for i in members
                ],
            }
        )
    return result, records


def run_planned_realignment(
    report: QualityReport,
    plan: RepairPlan,
    lines: Sequence[dict],
    audio: Any,
    backend: Any,
    options: dict,
    checkpoint: Callable[[], None],
    realign: Callable[..., RealignOutcome] = realign_adjacent,
) -> tuple[list[dict], RepairResult]:
    """
    {
      責務: [run_planned_realignment: 再解析計画のalignment区間だけを共同再整列へ渡す],
      処理: [
        1: 計画をalignment段の区間だけに絞る(他の段は実行せず元flagを残す),
        2: execute_planの区間ごとに、核へ重なる行(開始順で挟まれる行を含む)だけをrealignへ渡す,
        3: 採用した行だけ差し替え、核に収まるflagを解消扱いにする(文脈だけのflagは残す),
        4: 不採用・対象2行未満は区間をfailedにして元を保ち、同じ区間は再実行しない
      ],
      引数: [
        report: 元レポート, plan: reportから作った計画, lines: 整列行,
        audio/backend/options/checkpoint: `realign_adjacent`と同じ,
        realign: 再整列の実行関数(注入。既定はrealign_adjacent)
      ],
      戻り値: [(差し替え後の行(元と同じ順), RepairResult)],
      副作用: [realignが行う音声読取と推論のみ(linesは変更しない)],
      エラー: [
        AnalysisCancelled: checkpointが中止を示した場合,
        QualityReportError: 計画が別のレポート用の場合
      ]
    }
    """
    current = list(lines)
    done: dict[RepairWindow, tuple[QualityFlag, ...]] = {}

    def run_window(window: RepairWindow, mapping: WindowMap) -> tuple[QualityFlag, ...]:
        """
        {
          責務: [run_window: 1区間の対象行を再整列し、残るflagを返す],
          処理: [1: 実行済みなら前回の結果, 2: 対象行と窓外の隣接を求める, 3: 採用行を反映],
          引数: [window: 再解析区間, mapping: 文脈込みの写像],
          戻り値: [区間内に残るalignmentのflag],
          エラー: [ServiceError: 対象が2行未満、または再整列が不採用]
        }
        """
        checkpoint()
        if window in done:
            return done[window]
        order = sorted(range(len(current)), key=lambda i: _interval(current[i]))
        hits = [
            n
            for n, i in enumerate(order)
            if _interval(current[i])[0] < window.end_sample
            and _interval(current[i])[1] > window.start_sample
        ]
        if len(hits) < 2:
            raise ServiceError("repair_target_missing", "No adjacent lines in the repair window")
        first, last = hits[0], hits[-1]
        members = sorted(order[first : last + 1], key=lambda i: current[i]["asr_start_sample"])
        outcome = realign(
            [current[i] for i in members], audio, backend, options, checkpoint,
            max((_interval(current[i])[1] for i in order[:first]), default=None),
            _interval(current[order[last + 1]])[0] if last + 1 < len(order) else None,
        )  # fmt: skip
        if not outcome.accepted:
            raise ServiceError("repair_rejected", "Joint realignment was not accepted")
        for i, line in zip(members, outcome.lines, strict=True):
            current[i] = line
        done[window] = tuple(
            flag
            for flag in report.flags
            if flag.stage == window.stage
            and mapping.song_start <= flag.start_sample
            and flag.end_sample <= mapping.song_end
            and not (
                window.start_sample <= flag.start_sample and flag.end_sample <= window.end_sample
            )
        )
        return done[window]

    targets = replace(plan, windows=tuple(w for w in plan.windows if w.stage == "alignment"))
    result = execute_plan(report, targets, run_window)
    return current, result
