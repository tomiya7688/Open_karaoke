"""Non-destructive lyric alignment and imported-reference timelines (Issue #8)."""

import hashlib
import math
import re
import tempfile
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .adapters import AnalysisContext, resolve_artifact, validate_adapter_options
from .alignment_backend import REVISION, JapaneseCtcBackend
from .alignment_text import (
    MAX_DURATION,
    RATE,
    map_reference,
    normalized_chars,
    read_lyrics,
    read_reference,
    reference_timeline,
)
from .contracts import ModelInfo, Role, ServiceError
from .ctc_alignment import TokenSpan, align_tokens, frame_samples
from .device import resolve_device


class AlignmentOptions(BaseModel):
    """
    {
      責務: [AlignmentOptions: 歌詞整列の設定を保持し検証する],
      フィールド: [
        line_end_extension_ms: 行末の終了を延ばす量(ミリ秒)。0(既定)は無効,
        trim_silent_tail: 根拠の無い末尾フレームを除いて経路を解くか。既定は無効
      ]
    }
    """

    model_config = ConfigDict(extra="forbid", strict=True)
    lyrics_artifact: str = Field(min_length=1, max_length=1024)
    reference_lyrics_artifact: str | None = Field(default=None, min_length=1, max_length=1024)
    language: Literal["ja"] = "ja"
    device: Literal["auto", "cpu", "cuda"] = Field(default="auto", validate_default=True)
    allow_model_download: bool = True
    unit_kind: Literal["character", "whitespace_word"] = "character"
    min_token_score: float = Field(default=0.05, ge=0, le=1)
    analysis_version: int = Field(default=1, ge=1, le=4_294_967_295)
    joint_realign: bool = False
    substitute_unsupported: bool = False
    onset_timing: bool = False
    trim_silent_tail: bool = False
    line_end_extension_ms: int = Field(default=0, ge=0, le=5_000)

    @field_validator("device")
    @classmethod
    def resolve_auto_device(cls, value: str) -> str:
        """
        {
          責務: [resolve_auto_device: autoを実デバイス(cuda利用可ならcuda、不可ならcpu)へ解決する]
          処理: [1: resolve_deviceを呼ぶ]
          引数: [cls: モデル型, value: 検証済みのdevice指定]
          戻り値: [cpu または cuda。明示指定はそのまま]
        }
        """
        return resolve_device(value)


# 語彙に無い仮名の、発音が同じとみなせる代替(現代仮名遣いで同音)。書記だけが違う。
HOMOPHONES = {
    "ぢ": "じ", "づ": "ず", "ゐ": "い", "ゑ": "え", "ゎ": "わ",
    "ヂ": "ジ", "ヅ": "ズ", "ヰ": "イ", "ヱ": "エ", "ヮ": "ワ", "ヲ": "オ",
}  # fmt: skip


def token_char(char: str, vocabulary: dict, substitute: bool) -> tuple[str, bool] | None:
    """
    {
      責務: [token_char: CTCの語彙で引く文字を決める。語彙外は同じ音の別表記だけに置き換える]
      処理: [
        1: 語彙内ならそのまま,
        2: 置換が無効なら解決不能,
        3: かな種の入替→同音表の順に語彙内の候補を探す
      ]
      引数: [char: 正規化後の1文字, vocabulary: 語彙, substitute: 置換を許すか]
      戻り値: [(語彙で引く文字, 置換したか)。解決できなければNone]
      補足: [
        音が違う文字(例: ぷ→ぶ)には置き換えない。
        置換は表記上の同一性だけで、整列の正しさは保証しない
      ]
    }
    """
    if char in vocabulary:
        return char, False
    if not substitute:
        return None
    code = ord(char)
    swapped = None
    if 0x3041 <= code <= 0x3096:
        swapped = chr(code + 0x60)
    elif 0x30A1 <= code <= 0x30F6:
        swapped = chr(code - 0x60)
    for candidate in (swapped, HOMOPHONES.get(char)):
        if candidate is not None and candidate in vocabulary:
            return candidate, True
    return None


# onset_timing: 次の出だしまでの隙間がこれ以下なら、終了を次の出だしまで延ばす(48 kHz sample)。
HOLD_MAX_SAMPLES = 3 * RATE // 2

# onset_timing: 末尾の文字に発声の根拠があるとみなす確率の下限(文字かblank)。
TAIL_TRIM_MIN_PROBABILITY = 0.05


def has_emission_evidence(emissions, token_id: int, blank_id: int, span, threshold: float) -> bool:
    """
    {
      責務: [has_emission_evidence: 文字のCTC区間に、発声の根拠があるかを判定する]
      処理: [
        1: 区間の各フレームで、文字とblankのlog確率をexpで確率に戻す,
        2: どちらかが閾値以上のフレームが1つでもあればTrueを返す
      ]
      引数: [
        emissions: フレーム×クラスのCTC log確率,
        token_id: 文字のクラス番号,
        blank_id: blankのクラス番号,
        span: 文字のCTC区間(start_frame/end_frame、end_frameは含まない),
        threshold: 確率の下限
      ]
      戻り値: [区間内に根拠があればTrue、無ければFalse]
      副作用: [なし]
      補足: [
        CTCの経路が取れても、区間の全フレームで文字もblankも低確率なら、
        その時刻は音からの裏付けが無い推定とみなす
      ]
    }
    """
    for frame in range(span.start_frame, span.end_frame):
        if math.exp(emissions[frame, token_id]) >= threshold:
            return True
        if math.exp(emissions[frame, blank_id]) >= threshold:
            return True
    return False


def align_with_tail_trim(
    emissions, tokens: list[int], blank_id: int, options: dict, checkpoint
) -> tuple[list[TokenSpan] | None, bool]:
    """
    {
      責務: [align_with_tail_trim: 設定が有効なら、根拠の無い末尾フレームを除いてCTC経路を解く],
      処理: [
        1: 無効ならそのまま全フレームで解く,
        2: 最後の文字もblankも確率が下限未満のフレームを、末尾から連続する分だけ数えて除く,
        3: 除いた結果に経路が無い(全フレームを除く場合を含む)なら、全フレームで解き直す
      ],
      引数: [
        emissions: フレーム×クラスのCTC log確率,
        tokens: 文字のクラス番号列,
        blank_id: blankのクラス番号,
        options: 整列の設定(trim_silent_tail),
        checkpoint: 中断確認
      ],
      戻り値: [(文字ごとの区間またはNone, 末尾を除いた経路を使ったか)],
      エラー: [ServiceError: emissionが不正、または格子が上限超過],
      補足: [
        末尾の「|」(単語区切り)が確率約1のフレームでは、文字とblankの微小な確率の比だけで
        最後の文字が末尾へ移ることがある(#228)。区間の番号は元のemissionと共通なので、
        時刻への写像には元のフレーム数を使う
      ]
    }
    """
    if options.get("trim_silent_tail") and tokens:
        frames = len(emissions)
        while frames and not has_emission_evidence(
            emissions,
            tokens[-1],
            blank_id,
            TokenSpan(frames - 1, frames, 0.0),
            TAIL_TRIM_MIN_PROBABILITY,
        ):
            frames -= 1
        if 0 < frames < len(emissions):
            spans = align_tokens(emissions[:frames], tokens, blank_id, checkpoint)
            if spans is not None:
                return spans, True
    return align_tokens(emissions, tokens, blank_id, checkpoint), False


def extend_to_next_onset(rows: list[dict]) -> None:
    """
    {
      責務: [extend_to_next_onset: 文字の終了を、続く文字の出だしまで延ばす]
      処理: [
        1: 隣り合う文字の隙間を測る,
        2: 隙間が上限以下なら終了を次の出だしにする,
        3: 上限を超える隙間(休符・息継ぎ)は延ばさない
      ]
      引数: [rows: 時刻順の文字(start_sample/end_sampleを持つ)。その場で更新する]
      戻り値: []
      副作用: [rowsのend_sampleを更新する]
      補足: [
        CTCは文字を出だし付近の短い区間に置くので、終了が実際より早く出るための補正。
        休符の前の最後の文字は延ばさない。延ばした値は推定で、実際の発声の終わりとは限らない
        時刻を出さない(未整列の)文字は隙間を測らず、延ばさない
      ]
    }
    """
    for row, following in zip(rows, rows[1:], strict=False):
        # 時刻を出さない文字(未整列)は隙間を測れないので、延ばさずに次へ進む。
        if row["end_sample"] is None or following["start_sample"] is None:
            continue
        gap = following["start_sample"] - row["end_sample"]
        if 0 < gap <= HOLD_MAX_SAMPLES:
            row["end_sample"] = following["start_sample"]


def extend_line_ends(lines: list[dict], extension_ms: int, duration: int, unit_kind: str) -> None:
    """
    {
      責務: [extend_line_ends: 整列済みの行の最後の文字の終了を、指定量まで延ばす],
      処理: [
        1: 後続行の公開開始(未整列の行はASR区間の開始)と音声の長さから上限を決める,
        2: 上限を超えない範囲で最後の文字と行の終了を延ばし、単位を作り直す
      ],
      引数: [
        lines: 区間の順の整列結果。その場で更新する,
        extension_ms: 延長量(ミリ秒)。0は何もしない,
        duration: 音声の長さ(48 kHz sample),
        unit_kind: 単位の区切り方
      ],
      戻り値: [],
      副作用: [linesのend_sample・characters・words・flagsを更新する],
      補足: [
        未整列の行は延ばさない。次の行と既に重なる行も延ばさず、縮めもしない。
        延ばした値は推定で、観測区間(observed_span)は変えない
      ]
    }
    """
    extension = extension_ms * RATE // 1000
    if not extension:
        return
    limit = duration
    # 後ろから走査し、後続行の開始の最小値を上限として持ち回る。
    for line in reversed(lines):
        if line["status"] == "aligned":
            end = min(line["end_sample"] + extension, limit)
            if end > line["end_sample"]:
                line["characters"][-1]["end_sample"] = line["end_sample"] = end
                line["words"] = aggregate_units(
                    line["text"], line["characters"], unit_kind, line["id"]
                )
                line["flags"].append("line_end_extended")
            limit = min(limit, line["start_sample"])
        else:
            limit = min(limit, line["asr_start_sample"])


def aggregate_units(text: str, characters: list[dict], kind: str, segment_id: str) -> list[dict]:
    if kind == "whitespace_word":
        ranges = [match.span() for match in re.finditer(r"\S+", text)]
    else:
        ranges = list(dict.fromkeys((char["char_start"], char["char_end"]) for char in characters))
    units = []
    for index, (start, end) in enumerate(ranges):
        chars = [c for c in characters if start <= c["char_start"] and c["char_end"] <= end]
        timed = bool(chars) and all(c["status"] == "aligned" for c in chars)
        units.append(
            {
                "id": f"{segment_id}:unit-{index + 1:04d}",
                "text": text[start:end],
                "char_start": start,
                "char_end": end,
                "unit_kind": kind,
                "start_sample": min(c["start_sample"] for c in chars) if timed else None,
                "end_sample": max(c["end_sample"] for c in chars) if timed else None,
                "status": "aligned" if timed else "unaligned",
                "score": min(c["score"] for c in chars) if timed else None,
                "timing_confidence": None,
            }
        )
    return units


def read_segment_audio(audio, start: int, end: int) -> tuple[Any, list[str], bool]:
    """
    {
      責務: [read_segment_audio: 区間の音声を整列用のモノ信号にする。再整列と共有する唯一の読取]
      処理: [
        1: 48 kHzの整数sample範囲を読み、短い読取は拒否,
        2: ステレオを平均してモノ化,
        3: 平均で消える(逆位相)音は左チャンネルへ退避しflagを残す
      ]
      引数: [audio: soundfile.SoundFile(48 kHz float), start/end: 半開sample範囲]
      戻り値: [(mono信号, flag一覧, 無音でないか)]
      エラー: [ServiceError(invalid_audio): 範囲外・読取不足]
    }
    """
    import numpy as np

    if not 0 <= start < end <= audio.frames:
        raise ServiceError("invalid_audio", "Segment is outside the audio")
    audio.seek(start)
    samples = audio.read(end - start, dtype="float32", always_2d=True)
    if len(samples) != end - start:
        raise ServiceError("invalid_audio", "Truncated audio")
    if not np.isfinite(samples).all():
        raise ServiceError("invalid_audio", "Audio contains NaN or infinity")
    mono, flags = samples.mean(axis=1), []
    non_silent = float(np.max(np.abs(samples))) > 1e-8
    if non_silent and float(np.max(np.abs(mono))) <= 1e-8:
        mono = samples[:, 0].copy()
        flags.append("left_channel_phase_cancellation")
    return mono, flags, non_silent


def needs_inference(mono, non_silent: bool, text: str) -> bool:
    """
    {
      責務: [needs_inference: 推論が必要か(無音・短すぎ・整列できる文字無しでは行わない)]
      処理: [1: 無音でなく1200 sample以上で、整列できる文字があるか判定する]
      引数: [mono: モノ信号, non_silent: 無音でないか, text: 歌詞文字列]
      戻り値: [bool]
    }
    """
    return non_silent and len(mono) >= 1200 and bool(normalized_chars(text))


def segment_emissions(backend, mono):
    """
    {
      責務: [segment_emissions: モノ信号を16 kHzへ落としてCTC emissionを得る。初回と再整列で共通]
      処理: [1: 1:3でリサンプル, 2: backendのemissionsを呼ぶ]
      引数: [backend: 準備済みのCTC backend, mono: 48 kHzのモノ信号]
      戻り値: [emission(log確率)]
    }
    """
    try:
        import numpy as np
        from scipy.signal import resample_poly
    except ImportError as error:
        raise ServiceError(
            "dependency_missing", "Install the analysis alignment extra", 503
        ) from error

    return backend.emissions(resample_poly(mono, 1, 3).astype(np.float32))


def align_segment(
    segment: dict,
    emissions,
    vocabulary: dict,
    blank_id: int,
    options: dict,
    context: AnalysisContext,
) -> dict:
    chars = [
        {**char, "start_sample": None, "end_sample": None, "status": "unaligned", "score": None}
        for char in normalized_chars(segment["text"])
    ]
    line = {
        "id": segment["id"],
        "text": segment["text"],
        "characters": chars,
        "asr_start_sample": segment["start_sample"],
        "asr_end_sample": segment["end_sample"],
        "start_sample": None,
        "end_sample": None,
        "status": "unaligned",
        "timing_confidence": None,
        "flags": [],
    }
    reason = None
    if not chars:
        reason = "no_alignable_text"
    elif emissions is None:
        reason = "digital_silence_or_too_short"
    elif len(chars) > 512:
        reason = "text_window_too_large"
    elif any(
        token_char(c["char"], vocabulary, options.get("substitute_unsupported", False)) is None
        for c in chars
    ):
        # Do not silently discard unknown letters and force the remainder across their audio.
        reason = "out_of_vocabulary"
        line["unsupported_characters"] = sorted(
            {
                c["char"]
                for c in chars
                if token_char(c["char"], vocabulary, options.get("substitute_unsupported", False))
                is None
            }
        )
    else:
        tokens = []
        for char in chars:
            resolved, changed = token_char(
                char["char"], vocabulary, options.get("substitute_unsupported", False)
            )
            tokens.append(vocabulary[resolved])
            if changed:
                char["substituted_as"] = resolved
        if any("substituted_as" in c for c in chars):
            line["flags"].append("unsupported_characters_substituted")
        spans, trimmed = align_with_tail_trim(
            emissions, tokens, blank_id, options, context.checkpoint
        )
        if trimmed:
            line["flags"].append("silent_tail_trimmed")
        if spans is None:
            reason = "no_ctc_path"
        else:
            for index, (char, span) in enumerate(zip(chars, spans, strict=True)):
                # onset_timing: 末尾1フレームで根拠が無い文字は、時刻を出さず未整列にする。
                if (
                    options.get("onset_timing")
                    and index == len(chars) - 1
                    and span.end_frame - span.start_frame == 1
                    and span.end_frame == len(emissions)
                    and not has_emission_evidence(
                        emissions,
                        tokens[index],
                        blank_id,
                        span,
                        TAIL_TRIM_MIN_PROBABILITY,
                    )
                ):
                    continue
                start, end = frame_samples(
                    span.start_frame,
                    span.end_frame,
                    len(emissions),
                    segment["start_sample"],
                    segment["end_sample"],
                )
                char["score"] = span.score
                char["observed_span"] = {"start_sample": start, "end_sample": end}
                # onset_timing: 点数が低くても出だしは近いため、経路が取れた文字を採用する。
                if options.get("onset_timing") or span.score >= options["min_token_score"]:
                    char.update(start_sample=start, end_sample=end, status="aligned")
                else:
                    char["reason"] = "low_acoustic_score"
            if options.get("onset_timing"):
                extend_to_next_onset(chars)
                line["flags"].append("onset_timing")
            if all(char["status"] == "aligned" for char in chars):
                line.update(
                    status="aligned",
                    start_sample=chars[0]["start_sample"],
                    end_sample=chars[-1]["end_sample"],
                )
            else:
                reason = "low_acoustic_score"
            line["frame_count"] = len(emissions)
    if reason:
        line["flags"].append(reason)
    line["words"] = aggregate_units(segment["text"], chars, options["unit_kind"], segment["id"])
    return line


class AlignmentAdapter:
    info = ModelInfo(
        id="wav2vec2-ja-alignment",
        version=f"ctc-v1@{REVISION}",
        role=Role.ALIGNMENT,
        capabilities=[
            "ja",
            "ctc_alignment",
            "line_timing",
            "character_timing",
            "whitespace_word_timing",
            "reference_mapping",
        ],
    )

    def __init__(self, backend_factory=None):
        self.backend_factory = backend_factory or JapaneseCtcBackend

    def validate_options(self, options: dict[str, Any]) -> dict[str, Any]:
        """
        {
          責務: [validate_options: 整列の設定を検証する。無効な既定の任意機能は設定から除く]
          処理: [1: スキーマ検証, 2: 無効ならキーを除き従来の設定・指紋と同一にする]
          引数: [options: 利用者が指定した設定]
          戻り値: [検証済みの設定dict]
          エラー: [ServiceError: invalid_options]
        }
        """
        parsed = validate_adapter_options(
            AlignmentOptions, options, "Invalid lyric alignment options"
        )
        for flag in (
            "joint_realign",
            "substitute_unsupported",
            "onset_timing",
            "trim_silent_tail",
            "line_end_extension_ms",
        ):
            if not parsed.get(flag):
                # 既定(無効)の時はキーごと除き、成果物・指紋を従来とバイト単位で同一に保つ。
                parsed.pop(flag, None)
        return parsed

    def analyze(self, context: AnalysisContext, options: dict[str, Any]) -> list[str]:
        """
        {
          責務: [analyze: 歌詞区間を行・文字単位に強制整列し、有効なら重なる行を共同再整列する]
          処理: [
            1: 検査, 2: 区間ごとにCTC整列, 3: 有効時のみ重なる行を共同再整列,
            4: 有効時のみ行末の終了を延ばす, 5: 成果物を書く
          ]
          引数: [context: 実行文脈, options: 検証済みの設定]
          戻り値: [書いたartifactの相対パス(有効時はalignment_repair.jsonを含む)]
          副作用: [artifact書込み]
          エラー: [ServiceError: 入力・音声・依存の不正]
        }
        """
        context.checkpoint()
        if context.input_path is None:
            raise ServiceError("input_required", "A normalized vocals WAV is required")
        try:
            import numpy as np
            import scipy.signal  # noqa: F401  依存の有無だけを確認する
            import soundfile as sf
        except ImportError as error:
            raise ServiceError(
                "dependency_missing", "Install the analysis alignment extra", 503
            ) from error
        backend = self.backend_factory()
        try:
            original, lyrics_hash = read_lyrics(context, options["lyrics_artifact"])
            reference = read_reference(context, options["reference_lyrics_artifact"])
            mapping = map_reference(original["segments"], reference, context.checkpoint)
            root = resolve_artifact(context.root, context.output_prefix)
            root.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix=".alignment-", dir=root) as temp:
                path = Path(temp) / "vocals.wav"
                digest = hashlib.sha256()
                with context.input_path.open("rb") as source, path.open("wb") as target:
                    while block := source.read(1024 * 1024):
                        context.checkpoint()
                        if target.tell() + len(block) > MAX_DURATION * 8 + 1_048_576:
                            raise ServiceError(
                                "invalid_audio", "Alignment input exceeds 1 h size limit"
                            )
                        digest.update(block)
                        target.write(block)
                try:
                    audio = sf.SoundFile(path)
                except (RuntimeError, OSError) as error:
                    raise ServiceError("invalid_audio", "Input is not a readable WAV") from error
                lines, prepared, inference_count = [], False, 0
                with audio:
                    if (
                        audio.format not in {"WAV", "WAVEX", "RF64"}
                        or audio.samplerate != RATE
                        or audio.subtype != "FLOAT"
                        or audio.channels not in {1, 2}
                        or not 0 < audio.frames <= MAX_DURATION
                    ):
                        raise ServiceError(
                            "invalid_audio", "Expected 48 kHz float32 mono/stereo WAV"
                        )
                    duration = audio.frames
                    if any(
                        s["end_sample"] > duration
                        or s["end_sample"] - s["start_sample"] > 30 * RATE
                        for s in original["segments"]
                    ):
                        raise ServiceError(
                            "invalid_lyrics", "ASR windows must fit audio and be <=30 s"
                        )
                    # Check the whole snapshot, including gaps outside the ASR spans.
                    for block in audio.blocks(blocksize=65_536, dtype="float32", always_2d=True):
                        context.checkpoint()
                        if not np.isfinite(block).all():
                            raise ServiceError("invalid_audio", "Audio contains NaN or infinity")
                    for index, segment in enumerate(original["segments"]):
                        context.checkpoint()
                        start, end = segment["start_sample"], segment["end_sample"]
                        mono, flags, non_silent = read_segment_audio(audio, start, end)
                        emissions = None
                        if needs_inference(mono, non_silent, segment["text"]):
                            if not prepared:
                                backend.prepare(context, options)
                                prepared = True
                            context.checkpoint()
                            emissions = segment_emissions(backend, mono)
                            context.checkpoint()
                            inference_count += 1
                        line = align_segment(
                            segment,
                            emissions,
                            backend.vocabulary,
                            backend.blank_id,
                            options,
                            context,
                        )
                        if index and start < original["segments"][index - 1]["end_sample"]:
                            flags.append("overlapping_asr_windows_review")
                        line["flags"].extend(flags)
                        lines.append(line)
                        context.report(
                            0.1 + 0.8 * (index + 1) / len(original["segments"]), "aligning_lyrics"
                        )
                    # 音声が開いている間に、時刻が重なる行だけ共同再整列する(無効なら何もしない)。
                    repairs: list[dict] = []
                    if options.get("joint_realign") and prepared:
                        # alignment_repairがこのモジュールを読むため、循環を避けて遅延importする。
                        from .alignment_repair import repair_overlaps

                        lines, repairs = repair_overlaps(
                            lines, audio, backend, options, context.checkpoint
                        )
                # 再整列で時刻が確定した後に延ばす(既定の0では何もしない)。
                extend_line_ends(
                    lines,
                    options.get("line_end_extension_ms", 0),
                    duration,
                    options["unit_kind"],
                )
                canonical, items = [], []
                for segment, line in zip(original["segments"], lines, strict=True):
                    timed = line["status"] == "aligned"
                    canonical.append(
                        {
                            "id": segment["id"],
                            "text": segment["text"],
                            "start_sample": line["start_sample"]
                            if timed
                            else segment["start_sample"],
                            "end_sample": line["end_sample"] if timed else segment["end_sample"],
                            "text_confidence": segment.get("text_confidence"),
                            "timing_confidence": None,
                            "source": self.info.id if timed else segment.get("source"),
                        }
                    )
                    items.append(
                        {
                            "target_id": segment["id"],
                            "evidence": {
                                "timing_kind": "ctc_forced" if timed else "coarse_asr_fallback",
                                "original_source": segment.get("source"),
                                "flags": line["flags"],
                                "confidence_calibrated": False,
                                "alignment": line,
                            },
                        }
                    )
                units = [unit for line in lines for unit in line["words"]]
                metadata = {
                    "model": backend.identity(),
                    "pipeline_version": 1,
                    "sample_rate": RATE,
                    "duration_samples": duration,
                    "input_sha256": digest.hexdigest(),
                    "lyrics_sha256": lyrics_hash,
                    "options": options,
                    "inference_performed": inference_count > 0,
                    "aligned_units": sum(u["status"] == "aligned" for u in units),
                    "total_units": len(units),
                    "candidate_only": True,
                    "singing_accuracy_verified": False,
                    "confidence_calibrated": False,
                }
                version = {"format_version": 1, "analysis_version": options["analysis_version"]}
                details = {
                    **version,
                    **metadata,
                    "asr_original": original,
                    "lines": lines,
                    "reference": reference,
                    "reference_mapping": mapping,
                    "reference_lines": reference_timeline(reference, mapping, lines)
                    if reference is not None
                    else [],
                }
                evidence = {
                    **version,
                    "items": [{"target_id": "lyrics", "evidence": metadata}, *items],
                }
                outputs = [
                    ("lyrics.json", {**version, "segments": canonical}),
                    ("alignment.json", details),
                    ("alignment_evidence.json", evidence),
                ]
                if options.get("joint_realign"):
                    outputs.append(
                        (
                            "alignment_repair.json",
                            {**version, "kind": "joint_realign", "groups": repairs},
                        )
                    )
                return [context.write_json(name, value) for name, value in outputs]
        except OSError as error:
            raise ServiceError(
                "artifact_io", "Could not read or write alignment artifacts", 500
            ) from error
        finally:
            backend.close()
