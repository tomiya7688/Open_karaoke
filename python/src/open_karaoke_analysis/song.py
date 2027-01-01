"""One cancellable offline Job composing existing adapters; never writes SongStore."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .adapters import AdapterRegistry, AnalysisContext, resolve_artifact, validate_adapter_options
from .artifact_io import hash_file, read_json_object
from .contracts import ModelInfo, Role, ServiceError
from .midi_import import MidiImportOptions
from .quality_report import (
    Attempt,
    BoundarySignal,
    InputRef,
    ModelRef,
    QualityOptions,
    assess_signals,
    build_quality_report,
    report_to_json,
)
from .score_import import (
    MAX_IMPORT_BYTES,
    ImportedScore,
    default_registry,
    score_candidate_document,
)

RATE = 48_000
MAX_SAMPLES = 30 * 60 * RATE
MAX_AUDIO_BYTES = MAX_SAMPLES * 8 + 1_048_576
STAGES = ("stems", "lyrics", "alignment", "pitch", "events", "notes")
Stage = Literal["stems", "lyrics", "alignment", "pitch", "events", "notes"]
OUTPUTS = {
    "stems": ("vocals.wav", "accompaniment.wav", "stems.json"),
    "lyrics": ("lyrics.json", "asr_raw.json"),
    "alignment": ("lyrics.json", "alignment.json", "alignment_evidence.json"),
    "pitch": ("pitch.json",),
    "events": ("vocal_events.json",),
    "notes": ("notes.json", "note_evidence.json"),
}


# 参考譜面の取込設定のうち利用者が指定できる項目。長さ・版・ID接頭辞はパイプラインが決める。
REFERENCE_SCORE_OPTIONS = frozenset(
    {
        "track",
        "channel",
        "include_drum_channel",
        "sustain",
        "overlap",
        "offset_samples",
        "transpose_semitones",
        "text_encoding",
    }
)


# {
#   "責務": "SongOptions: 全曲解析の利用者設定を厳密に検証する",
#   "フィールド": ["title/artist/analysis_version: 曲の情報", "reference_lyrics_artifact: 参考歌詞",
#     "reference_score_artifact/reference_score_options: 参考譜面(SMF)と取込設定",
#     "models/stage_options: 段ごとのモデルと設定"]
# }
class SongOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    title: str = Field(min_length=1, max_length=1024)
    artist: str | None = Field(default=None, max_length=1024)
    analysis_version: int = Field(default=1, ge=1, le=2_147_483_647)
    reference_lyrics_artifact: str | None = Field(default=None, min_length=1, max_length=1024)
    reference_score_artifact: str | None = Field(default=None, min_length=1, max_length=1024)
    reference_score_options: dict[str, Any] = Field(default_factory=dict)
    models: dict[Stage, str] = Field(default_factory=dict)
    stage_options: dict[Stage, dict[str, Any]] = Field(default_factory=dict)


STAGE_METADATA = {
    "stems": "stems.json",
    "lyrics": "asr_raw.json",
    "alignment": "alignment.json",
    "pitch": "pitch.json",
    "events": "vocal_events.json",
    "notes": "note_evidence.json",
}
_SHA256 = re.compile(r"[0-9a-f]{64}")
MAX_RUNTIME_ENTRIES = 32
MAX_RUNTIME_TEXT = 64


def runtime_record(metadata: dict) -> dict[str, Any]:
    """
    {
      責務: [runtime_record: 段の成果物メタデータから、実際に使った重みのdigestと実行環境を取り出す]
      処理: [
        1: metadata.modelのweights_sha256が64桁の小文字16進数のときだけ採用する,
        2: runtime_versionsは短い文字列だけの小さなdictのときだけ採用する,
        3: deviceは短い文字列のときだけ採用する,
        4: 公開しないAdapter(重みを持たない決定的な段を含む)はnullのまま記録し、推測で埋めない
      ]
      引数: [metadata: 段の成果物JSON(Adapterが書いた未信頼の値)]
      戻り値: [{weights_sha256, runtime_versions, device}。取れない値はnull]
    }
    """
    model = metadata.get("model")
    model = model if isinstance(model, dict) else {}
    digest = model.get("weights_sha256")
    versions = model.get("runtime_versions")
    device = model.get("device")

    def short(value: object) -> bool:
        return isinstance(value, str) and 0 < len(value) <= MAX_RUNTIME_TEXT and value.isprintable()

    if not (isinstance(digest, str) and _SHA256.fullmatch(digest)):
        digest = None
    if not (
        isinstance(versions, dict)
        and 0 < len(versions) <= MAX_RUNTIME_ENTRIES
        and all(short(k) and (v is None or short(v)) for k, v in versions.items())
    ):
        versions = None
    return {
        "weights_sha256": digest,
        "runtime_versions": dict(sorted(versions.items())) if versions else None,
        "device": device if short(device) else None,
    }


def _json(context: AnalysisContext, relative: str, limit: int = 256 * 1024 * 1024) -> dict:
    message = "Invalid or oversized stage JSON"
    return read_json_object(
        context.root,
        relative,
        max_bytes=limit,
        error_code="invalid_song_artifact",
        size_message=message,
        invalid_message=message,
        root_message=message,
    )


def _digest(path: Path, context: AnalysisContext, limit: int = MAX_AUDIO_BYTES) -> tuple[str, int]:
    return hash_file(
        path,
        checkpoint=context.checkpoint,
        max_bytes=limit,
        oversize_error=lambda: ServiceError(
            "song_size_limit", "Song artifact exceeds its size limit"
        ),
    )


def _reference_score(context: AnalysisContext, options: dict, duration: int) -> ImportedScore:
    """
    {
      責務: [_reference_score: 利用者の参考譜面を一度だけ読み、推論前に取り込んで検証する],
      処理: [1: 上限+1バイトまで読む, 2: 曲の長さと解析版を固定してImporterへ渡す],
      引数: [context: 解析文脈, options: 検証済みの全曲設定, duration: 曲の長さ(sample)],
      戻り値: [ImportedScore。壊れた譜面・曲より長い譜面はServiceError]
    }
    """
    path = resolve_artifact(context.root, options["reference_score_artifact"], must_exist=True)
    with path.open("rb") as stream:
        # 上限超過はregistry側が拒否するため、1バイトだけ余分に読む。
        data = stream.read(MAX_IMPORT_BYTES + 1)
    return default_registry().import_score(
        data,
        {
            **options["reference_score_options"],
            "duration_samples": duration,
            "analysis_version": options["analysis_version"],
            "note_id_prefix": "reference",
        },
    )


def _snapshot(context: AnalysisContext, source: Path, name: str, limit: int) -> str:
    relative = f"{context.output_prefix}/source/{name}"
    target = resolve_artifact(context.root, relative)
    target.parent.mkdir(parents=True, exist_ok=True)
    size = 0
    with source.open("rb") as reader, target.open("xb") as writer:
        while block := reader.read(1024 * 1024):
            context.checkpoint()
            size += len(block)
            if size > limit:
                raise ServiceError("song_size_limit", "Song input exceeds its size limit")
            writer.write(block)
    context.checkpoint()
    return relative


def _audio(context: AnalysisContext, relative: str, expected_frames: int | None = None) -> int:
    try:
        import numpy as np
        import soundfile as sf
    except ImportError as error:
        raise ServiceError(
            "dependency_missing", "Install the song/pitch analysis dependencies", 503
        ) from error
    path = resolve_artifact(context.root, relative, must_exist=True)
    try:
        with sf.SoundFile(path) as audio:
            if (
                audio.format not in {"WAV", "WAVEX"}
                or audio.subtype != "FLOAT"
                or audio.samplerate != RATE
                or audio.channels != 2
                or not 0 < audio.frames <= MAX_SAMPLES
                or (expected_frames is not None and audio.frames != expected_frames)
            ):
                raise ServiceError(
                    "invalid_audio", "Song audio must be matching 48 kHz stereo float WAV, <=30 min"
                )
            for block in audio.blocks(blocksize=65_536, dtype="float32", always_2d=True):
                context.checkpoint()
                if not np.isfinite(block).all():
                    raise ServiceError("invalid_audio", "Song audio contains NaN or infinity")
            return audio.frames
    except (RuntimeError, OSError) as error:
        raise ServiceError("invalid_audio", "Song input is not a readable WAV") from error


def _canonical(document: dict, key: str, duration: int, version: int) -> list[dict]:
    if document.get("format_version") != 1 or document.get("analysis_version") != version:
        raise ServiceError("song_version_mismatch", "Canonical output version differs from song")
    rows = document.get(key)
    if not isinstance(rows, list):
        raise ServiceError("invalid_song_artifact", "Canonical output is missing its rows")
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"].strip():
            raise ServiceError("invalid_song_artifact", "Canonical rows need stable IDs")
        start, end = row.get("start_sample"), row.get("end_sample")
        if type(start) is not int or type(end) is not int or not 0 <= start < end <= duration:
            raise ServiceError("song_timeline_mismatch", "Canonical span is outside song timeline")
        if row["id"] in seen:
            raise ServiceError("invalid_song_artifact", "Duplicate canonical ID")
        seen.add(row["id"])
        for name in ("text_confidence", "timing_confidence", "pitch_confidence"):
            probability = row.get(name)
            if probability is not None and (
                type(probability) not in {int, float} or not 0 <= probability <= 1
            ):
                raise ServiceError("invalid_song_artifact", "Invalid canonical confidence")
        if key == "segments" and not isinstance(row.get("text"), str):
            raise ServiceError("invalid_song_artifact", "Lyric text is required")
        if key == "notes" and (
            type(row.get("midi_note")) is not int or not 0 <= row["midi_note"] <= 127
        ):
            raise ServiceError("invalid_song_artifact", "Invalid canonical MIDI note")
    return rows


def _repair_groups(document: dict) -> list[dict]:
    """
    {
      責務: [_repair_groups: 整列段が出した共同再整列の記録を検証し、グループ一覧を返す]
      処理: [1: groupsが配列か, 2: 各グループの採否・理由・再整列前の区間の型を確認]
      引数: [document: alignment_repair.jsonの内容]
      戻り値: [検証済みのグループのlist]
      エラー: [ServiceError: invalid_song_artifact。形が契約に合わない]
    }
    """
    groups = document.get("groups")
    ok = isinstance(groups, list)
    for group in groups if ok else []:
        ok = ok and isinstance(group, dict) and isinstance(group.get("accepted"), bool)
        before = group.get("before") if isinstance(group, dict) else None
        ok = ok and isinstance(before, list) and bool(before)
        for row in before if ok else []:
            ok = ok and isinstance(row, dict) and isinstance(row.get("id"), str)
            ok = ok and all(type(row.get(k)) is int for k in ("start_sample", "end_sample"))
    if not ok:
        raise ServiceError("invalid_song_artifact", "Invalid alignment repair record")
    return groups


def _quality_report(
    segments: list[dict],
    stages: list[dict],
    observed: dict[str, tuple[str, int]],
    prefix: dict[str, str],
    repairs: list[dict] | None = None,
) -> dict:
    """
    {
      責務: [_quality_report: 完了した解析から版付き品質レポート(診断のみ)を組む]
      処理: [
        1: 歌詞区間の重なりをBoundarySignalにして閾値判定,
        2: 歌詞・音符artifactをInputRefに、各段のモデルをModelRefにする,
        3: 共同再整列を採用した行があれば、再整列前の区間で初回レポートを組み、
           その親hashを持つkind=repairのレポートを返す(無ければ初回レポートを返す),
        4: レポートを正規JSONから辞書へ戻して返す
      ]
      引数: [
        segments: 検証済み歌詞区間, stages: 段記録,
        observed: artifact→(sha256,bytes), prefix: 段→出力接頭辞,
        repairs: 整列段の共同再整列の記録(alignment_repair.jsonのgroups。無ければNone)
      ]
      戻り値: [quality_report辞書]
      副作用: [なし]
      エラー: [QualityReportError: 契約違反]
      補足: [Whisper反復・整列被覆率は上流が公開するまで評価しない(推測しない)。精度は主張しない]
    }
    """
    options = QualityOptions()

    def overlaps(rows: list[dict]) -> tuple[BoundarySignal, ...]:
        """
        {
          責務: [overlaps: 歌詞区間を開始順に並べ、隣り合う区間の重なりを境界信号にする]
          処理: [1: 開始順に整列, 2: 隣接で前の終端が後の開始を超えるものを信号化]
          引数: [rows: 歌詞区間]
          戻り値: [BoundarySignalのtuple]
        }
        """
        ordered = sorted(rows, key=lambda row: (row["start_sample"], row["end_sample"]))
        return tuple(
            BoundarySignal(
                "alignment", after["start_sample"], min(before["end_sample"], after["end_sample"]),
                min(before["end_sample"], after["end_sample"]) - after["start_sample"],
            )
            for before, after in zip(ordered, ordered[1:], strict=False)
            if before["end_sample"] > after["start_sample"]
        )  # fmt: skip

    edges = overlaps(segments)
    inputs = tuple(
        InputRef(name, 1, observed[f"{prefix[stage]}/{name}.json"][0])
        for stage, name in (("alignment", "lyrics"), ("notes", "notes"))
    )
    models = {}
    for stage in stages:
        info = stage["model"]
        weights = (stage["runtime"] or {}).get("weights_sha256")
        models[stage["role"]] = ModelRef(
            str(info["id"]),
            str(info["version"]),
            weights if isinstance(weights, str) else None,
            # *_artifactはjob固有のパスを含むため除き、同じ曲・設定で出力を決定的にする。
            hashlib.sha256(
                json.dumps(
                    {k: v for k, v in stage["options"].items() if not k.endswith("_artifact")},
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode()
            ).hexdigest(),
        )
    accepted = {
        row["id"]: row for group in (repairs or []) if group["accepted"] for row in group["before"]
    }
    initial_edges = overlaps(
        [
            {**row, **{k: accepted[row["id"]][k] for k in ("start_sample", "end_sample")}}
            if row["id"] in accepted
            else row
            for row in segments
        ]
    )
    report = build_quality_report(
        options=options,
        assessor_version="1",
        inputs=inputs,
        stage_models=models,
        flags=assess_signals(options, boundaries=initial_edges if accepted else edges),
    )
    if accepted:
        # 採用した再整列は新しいレポートとして出し、再整列前のレポートのhashを親にする。
        report = build_quality_report(
            options=options,
            assessor_version="1",
            inputs=inputs,
            stage_models=models,
            flags=assess_signals(options, boundaries=edges),
            attempt=Attempt(1, "repair", report.sha256()),
        )
    return json.loads(report_to_json(report))


class SongAdapter:
    """Compose adapters in the same inference worker, not nested queued HTTP Jobs."""

    info = ModelInfo(
        id="song-pipeline-v1",
        version="1.0.0",
        role=Role.SONG,
        capabilities=["orchestration", "48khz", "song-bundle", "stage-provenance"],
    )

    def __init__(self, registry: AdapterRegistry):
        self.registry = registry

    def validate_options(self, options: dict[str, Any]) -> dict[str, Any]:
        """
        {
          責務: [validate_options: 全曲解析の設定を検証する]
          処理: [
            1: スキーマ検証を共通関数 validate_adapter_options へ委譲する,
            2: 空のタイトル・不正なモデルID・パイプラインが所有する設定の上書きを拒否する
          ]
          引数: [options: 利用者が指定した設定]
          戻り値: [検証済みの設定dict]
          エラー: [ServiceError: invalid_options。設定が契約を満たさない]
        }
        """
        message = "Invalid full-song options"
        parsed = validate_adapter_options(SongOptions, options, message)
        reason = None
        if not parsed["title"].strip():
            reason = "Empty title"
        elif any(not model or len(model) > 128 for model in parsed["models"].values()):
            reason = "Invalid model ID"
        elif any(
            name.endswith("_artifact") or name == "analysis_version"
            for values in parsed["stage_options"].values()
            for name in values
        ):
            reason = "Pipeline-owned wiring cannot be overridden"
        elif parsed["reference_score_options"] and parsed["reference_score_artifact"] is None:
            reason = "Reference score options need a reference score"
        elif not set(parsed["reference_score_options"]) <= REFERENCE_SCORE_OPTIONS:
            reason = "Unsupported reference score option"
        else:
            try:
                MidiImportOptions.model_validate(parsed["reference_score_options"])
            except ValueError:
                reason = "Invalid reference score option value"
        if reason is not None:
            # 利用者向けの文言は役割共通のまま、原因は例外連鎖に残す(変更前と同じ扱い)。
            raise ServiceError("invalid_options", message) from ValueError(reason)
        return parsed

    def analyze(self, context: AnalysisContext, options: dict[str, Any]) -> list[str]:
        options = self.validate_options(options)
        context.checkpoint()
        if context.input_path is None:
            raise ServiceError("input_required", "A normalized source WAV is required")
        # Select every stage before inference; never fall back to mock when a model is absent.
        selected = {
            stage: self.registry.select(Role(stage), options["models"].get(stage))
            for stage in STAGES
        }
        original = _snapshot(context, context.input_path, "original_48k.wav", MAX_AUDIO_BYTES)
        duration = _audio(context, original)
        original_path = resolve_artifact(context.root, original, must_exist=True)
        source_hash, _ = _digest(original_path, context)
        reference = None
        if options["reference_lyrics_artifact"] is not None:
            source = resolve_artifact(
                context.root, options["reference_lyrics_artifact"], must_exist=True
            )
            reference = _snapshot(context, source, "reference.txt", 65_536)
            try:
                resolve_artifact(context.root, reference).read_text(encoding="utf-8-sig")
            except UnicodeError as error:
                raise ServiceError("invalid_reference", "Reference lyrics must be UTF-8") from error
        # 壊れた参考譜面はモデル推論を始める前に拒否する。
        score = (
            _reference_score(context, options, duration)
            if options["reference_score_artifact"] is not None
            else None
        )
        prefix = {stage: f"{context.output_prefix}/stages/{stage}" for stage in STAGES}
        # 参考譜面の候補文書はパイプライン所有のnotes段の領域へ置く。
        score_candidates = f"{prefix['notes']}/reference_score.json" if score is not None else None
        vocals = f"{prefix['stems']}/vocals.wav"
        wiring = {
            "stems": {},
            "lyrics": {"reference_lyrics_artifact": reference},
            "alignment": {
                "lyrics_artifact": f"{prefix['lyrics']}/lyrics.json",
                "reference_lyrics_artifact": reference,
            },
            "pitch": {},
            "events": {
                "pitch_artifact": f"{prefix['pitch']}/pitch.json",
                "alignment_artifact": f"{prefix['alignment']}/alignment.json",
            },
            "notes": {
                "pitch_artifact": f"{prefix['pitch']}/pitch.json",
                "vocal_event_artifact": f"{prefix['events']}/vocal_events.json",
                "alignment_artifact": f"{prefix['alignment']}/alignment.json",
            },
        }
        if score_candidates is not None:
            wiring["notes"]["candidate_artifact"] = score_candidates
        prepared = {}
        for stage in STAGES:
            values = {**options["stage_options"].get(stage, {}), **wiring[stage]}
            if stage != "stems":
                values["analysis_version"] = options["analysis_version"]
            prepared[stage] = selected[stage].validate_options(values)
        plan = context.model_plan or {}
        runtime_report: dict[str, dict[str, Any]] = {}
        artifacts, stages, vocal_hash = [original], [], None
        observed = {original: _digest(original_path, context)}
        if reference is not None:
            artifacts.append(reference)
            observed[reference] = _digest(resolve_artifact(context.root, reference), context)
        for index, stage in enumerate(STAGES):
            context.checkpoint()
            context.report(index / 7, f"song.{stage}")
            child = AnalysisContext(
                context.root,
                prefix[stage],
                original_path
                if stage == "stems"
                else resolve_artifact(context.root, vocals, must_exist=True),
                context.cancelled,
                lambda progress, name, i=index, s=stage: context.report(
                    (i + min(1.0, max(0.0, progress))) / 7, f"song.{s}.{name}"
                ),
            )
            if stage == "notes" and score is not None:
                # 候補の音声同一性はstems段の後に確定するボーカルのhashへ結ぶ。
                child.write_json(
                    "reference_score.json",
                    score_candidate_document(
                        score, duration_samples=duration, input_sha256=vocal_hash
                    ),
                )
                artifacts.append(score_candidates)
                observed[score_candidates] = _digest(
                    resolve_artifact(context.root, score_candidates), context
                )
            try:
                produced = selected[stage].analyze(child, prepared[stage])
            except ServiceError as error:
                raise ServiceError(
                    error.detail.code,
                    f"song.{stage}: {error.detail.message}",
                    error.status,
                    error.detail.retryable,
                ) from error
            context.checkpoint()
            if (
                not isinstance(produced, list)
                or not 1 <= len(produced) <= 32
                or any(not isinstance(item, str) for item in produced)
                or len(set(produced)) != len(produced)
            ):
                raise ServiceError("invalid_song_artifact", "Invalid stage artifact list")
            names = set()
            for relative in produced:
                if not relative.startswith(prefix[stage] + "/"):
                    raise ServiceError("invalid_song_artifact", "Stage returned unowned artifact")
                name = relative[len(prefix[stage]) + 1 :]
                if not re.fullmatch(r"[A-Za-z0-9_-]+\.(json|wav)", name):
                    raise ServiceError("invalid_song_artifact", "Unexpected artifact filename")
                path = resolve_artifact(context.root, relative, must_exist=True)
                observed[relative] = _digest(path, context)
                names.add(name)
            if not set(OUTPUTS[stage]) <= names:
                raise ServiceError("invalid_song_artifact", "Stage is missing required outputs")
            if stage == "stems":
                _audio(context, vocals, duration)
                _audio(context, f"{prefix[stage]}/accompaniment.wav", duration)
                vocal_hash, _ = _digest(resolve_artifact(context.root, vocals), context)
                stems_meta = _json(context, f"{prefix[stage]}/stems.json")
                if stems_meta.get("input_sha256") != source_hash:
                    raise ServiceError("song_input_mismatch", "Stems used a different snapshot")
                runtime = runtime_record(stems_meta)
            if stage in {"lyrics", "alignment", "pitch", "events", "notes"}:
                metadata = _json(context, f"{prefix[stage]}/{STAGE_METADATA[stage]}")
                runtime = runtime_record(metadata)
                if (
                    metadata.get("input_sha256") != vocal_hash
                    or metadata.get("sample_rate") != RATE
                    or metadata.get("duration_samples") != duration
                ):
                    raise ServiceError("song_input_mismatch", "Stage audio identity differs")
            artifacts.extend(produced)
            runtime_report[stage] = runtime
            stages.append(
                {
                    "role": stage,
                    "model": selected[stage].info.model_dump(mode="json"),
                    "options": prepared[stage],
                    "runtime": runtime,
                    "selection": plan.get(stage)
                    or {
                        "source": "request" if stage in options["models"] else "default",
                        "selected_model_id": None,
                        "fallback_reason": None,
                    },
                    "artifacts": [
                        "provenance/" + name[len(context.output_prefix) + 1 :] for name in produced
                    ],
                    "worker_artifacts": produced,
                }
            )
        lyrics = _json(context, f"{prefix['alignment']}/lyrics.json")
        notes = _json(context, f"{prefix['notes']}/notes.json")
        segments = _canonical(lyrics, "segments", duration, options["analysis_version"])
        rows = _canonical(notes, "notes", duration, options["analysis_version"])
        ids = {segment["id"] for segment in segments}
        if any(
            row.get("lyric_segment_id") is not None and row["lyric_segment_id"] not in ids
            for row in rows
        ):
            raise ServiceError("song_reference_mismatch", "Note refers to a missing lyric segment")
        assets = []
        for relative in artifacts:
            path = resolve_artifact(context.root, relative, must_exist=True)
            digest, size = _digest(path, context)
            if (digest, size) != observed[relative]:
                raise ServiceError("song_input_changed", "An earlier stage artifact changed")
            destination = "provenance/" + relative[len(context.output_prefix) + 1 :]
            assets.append(
                {"source": relative, "destination": destination, "sha256": digest, "bytes": size}
            )
        for source, destination in (
            (original, "audio/original_48k.wav"),
            (vocals, "audio/vocals.wav"),
            (f"{prefix['stems']}/accompaniment.wav", "audio/accompaniment.wav"),
        ):
            descriptor = next(asset for asset in assets if asset["source"] == source)
            assets.append({**descriptor, "destination": destination})
        identity = {
            "pipeline_version": 1,
            "source_sha256": source_hash,
            "reference_sha256": next(
                (a["sha256"] for a in assets if a["source"] == reference), None
            ),
            "stages": [
                {
                    "model": stage["model"],
                    "options": {
                        key: value
                        for key, value in stage["options"].items()
                        if not key.endswith("_artifact")
                    },
                }
                for stage in stages
            ],
        }
        if score is not None:
            # 参考譜面が無い解析のfingerprintは変えないため、指定時だけ追加する。
            identity["reference_score"] = {
                "sha256": score.evidence_document["source_sha256"],
                "importer": score.importer_id,
                "options": options["reference_score_options"],
                "role": "reference_hint",
            }
        fingerprint = hashlib.sha256(
            json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        provenance = {
            **identity,
            "analysis_fingerprint": fingerprint,
            "vocals_sha256": vocal_hash,
            "model_plan_resolved_at": plan.get("resolved_at"),
            "stages": stages,
            "singing_accuracy_verified": False,
        }
        version = {"format_version": 1, "analysis_version": options["analysis_version"]}
        dependencies = {
            "original": [],
            "vocals": ["original"],
            "accompaniment": ["original"],
            "lyrics": ["vocals"],
            "notes": ["vocals", "lyrics"],
            "evidence": ["lyrics", "notes"],
        }
        bundle = {
            "song": {
                **version,
                "song_id": context.output_prefix.rsplit("/", 1)[-1],
                "title": options["title"],
                "artist": options["artist"],
                "sample_rate": RATE,
                "duration_samples": duration,
                "files": {
                    "original": "audio/original_48k.wav",
                    "vocals": "audio/vocals.wav",
                    "accompaniment": "audio/accompaniment.wav",
                    "lyrics": "analysis/lyrics.json",
                    "notes": "analysis/notes.json",
                    "evidence": "analysis/evidence.json",
                },
                "artifacts": {
                    kind: {
                        "generation": 1,
                        "valid": True,
                        "depends_on": required,
                        "analysis_version": options["analysis_version"],
                    }
                    for kind, required in dependencies.items()
                },
            },
            "lyrics": lyrics,
            "notes": notes,
            "evidence": {**version, "items": [{"target_id": "song", "evidence": provenance}]},
        }
        # 完了後にJobのmodel_planへ載せる。受付時に確定したプラン自体は変更しない。
        context.runtime_report.update(runtime_report)
        repairs = None
        if f"{prefix['alignment']}/alignment_repair.json" in observed:
            repairs = _repair_groups(_json(context, f"{prefix['alignment']}/alignment_repair.json"))
        context.report(0.98, "song.publishing")
        quality = context.write_json(
            "quality_report.json", _quality_report(segments, stages, observed, prefix, repairs)
        )
        # 品質レポートも公開artifactなので、Core側の検査に合わせてprovenance資産へ含める。
        quality_digest, quality_size = _digest(resolve_artifact(context.root, quality), context)
        assets.append(
            {
                "source": quality,
                "destination": "provenance/quality_report.json",
                "sha256": quality_digest,
                "bytes": quality_size,
            }
        )
        result = context.write_json(
            "song-result.json", {"format_version": 1, "bundle": bundle, "assets": assets}
        )
        return [*artifacts, quality, result]
