"""モデルを使わない通し試験。偽アダプタのため、歌唱の解析精度は検証しない。"""

import hashlib
import json
import socket
from pathlib import Path
from threading import Event
from uuid import uuid4

import numpy as np
import soundfile as sf
from pydantic import BaseModel

from open_karaoke_analysis.adapters import (
    AdapterRegistry,
    AnalysisContext,
    validate_adapter_options,
)
from open_karaoke_analysis.alignment import AlignmentOptions
from open_karaoke_analysis.contracts import ModelInfo, Role
from open_karaoke_analysis.lyrics import LyricOptions
from open_karaoke_analysis.notes import NotesOptions
from open_karaoke_analysis.pitch import PitchOptions
from open_karaoke_analysis.song import OUTPUTS, STAGES, SongAdapter
from open_karaoke_analysis.stems import StemOptions
from open_karaoke_analysis.vocal_events import VocalEventOptions

RATE = 48_000
FRAMES = 3 * RATE


class FakeAdapter:
    """
    {
      責務: [FakeAdapter: 偽アダプタ共通の識別情報・設定検証・入力の要約を提供する],
      フィールド: [info: モデル情報, schema: 実アダプタの設定スキーマ, calls: 実行順の記録]
    }
    """

    schema: type[BaseModel]
    stage: str

    def __init__(self, calls: list[str]):
        """
        {
          責務: [__init__: 段のモデル情報と実行順の記録先を設定する],
          処理: [1: 偽モデルIDを持つinfoを作る, 2: 記録先を保持する],
          引数: [calls: 実行した段名を追記するlist],
          戻り値: [なし]
        }
        """
        self.info = ModelInfo(id=f"fake-{self.stage}", version="test-only", role=Role(self.stage))
        self.calls = calls

    def validate_options(self, options: dict) -> dict:
        """
        {
          責務: [validate_options: 実アダプタと同じスキーマで設定を検証する],
          処理: [1: 共通の検証関数へ委譲する],
          引数: [options: パイプラインが組んだ段の設定],
          戻り値: [検証済みの設定dict]
        }
        """
        return validate_adapter_options(self.schema, options, "Invalid fake options")

    def metadata(self, context: AnalysisContext, options: dict) -> dict:
        """
        {
          責務: [metadata: 段の成果物に共通する版と入力の識別情報を作る],
          処理: [1: 実行順を記録, 2: 入力音声の長さとSHA-256を求める],
          引数: [context: 解析の文脈, options: 検証済みの設定],
          戻り値: [format_version等を持つdict]
        }
        """
        self.calls.append(self.stage)
        return {
            "format_version": 1,
            "analysis_version": options.get("analysis_version", 1),
            "sample_rate": RATE,
            "duration_samples": sf.info(context.input_path).frames,
            "input_sha256": hashlib.sha256(context.input_path.read_bytes()).hexdigest(),
        }


def lyric_segment(duration: int) -> dict:
    """
    {
      責務: [lyric_segment: 曲全体を覆う決定的な歌詞区間を作る],
      処理: [1: 固定の文字と区間を組む],
      引数: [duration: 曲の長さ(サンプル)],
      戻り値: [歌詞区間のdict]
    }
    """
    return {
        "id": "line-1",
        "text": "あ",
        "start_sample": 0,
        "end_sample": duration,
        "text_confidence": None,
        "timing_confidence": None,
        "source": "fake",
    }


class FakeStems(FakeAdapter):
    """
    {
      責務: [FakeStems: 入力を固定比率で分けてUMXの代わりにする],
      フィールド: [stage: 段名, schema: 実アダプタの設定スキーマ]
    }
    """

    stage, schema = "stems", StemOptions

    def analyze(self, context: AnalysisContext, options: dict) -> list[str]:
        """
        {
          責務: [analyze: ボーカルと伴奏の合成WAVを書き出す],
          処理: [1: 入力を読む, 2: 6割をボーカル、残りを伴奏にする, 3: stems.jsonを書く],
          引数: [context: 解析の文脈, options: 検証済みの設定],
          戻り値: [成果物の相対パス一覧]
        }
        """
        metadata = self.metadata(context, options)
        audio, rate = sf.read(context.input_path, dtype="float32", always_2d=True)
        root = context.root / context.output_prefix
        root.mkdir(parents=True, exist_ok=True)
        vocals = audio * np.float32(0.6)
        for name, data in (("vocals.wav", vocals), ("accompaniment.wav", audio - vocals)):
            sf.write(root / name, data, rate, subtype="FLOAT")
        return [
            f"{context.output_prefix}/vocals.wav",
            f"{context.output_prefix}/accompaniment.wav",
            context.write_json("stems.json", metadata),
        ]


class FakeLyrics(FakeAdapter):
    """
    {
      責務: [FakeLyrics: 固定の歌詞を返してwhisperの代わりにする],
      フィールド: [stage: 段名, schema: 実アダプタの設定スキーマ]
    }
    """

    stage, schema = "lyrics", LyricOptions

    def analyze(self, context: AnalysisContext, options: dict) -> list[str]:
        """
        {
          責務: [analyze: 歌詞とASRの生出力を書き出す],
          処理: [1: ダウンロード禁止を確認, 2: lyrics.jsonとasr_raw.jsonを書く],
          引数: [context: 解析の文脈, options: 検証済みの設定],
          戻り値: [成果物の相対パス一覧]
        }
        """
        assert options["allow_model_download"] is False
        metadata = self.metadata(context, options)
        segment = lyric_segment(metadata["duration_samples"])
        return [
            context.write_json("lyrics.json", {**metadata, "segments": [segment]}),
            context.write_json("asr_raw.json", metadata),
        ]


class FakeAlignment(FakeAdapter):
    """
    {
      責務: [FakeAlignment: 前段の歌詞をそのまま整列結果にしてwav2vec2の代わりにする],
      フィールド: [stage: 段名, schema: 実アダプタの設定スキーマ]
    }
    """

    stage, schema = "alignment", AlignmentOptions

    def analyze(self, context: AnalysisContext, options: dict) -> list[str]:
        """
        {
          責務: [analyze: 整列後の歌詞と整列情報を書き出す],
          処理: [1: ダウンロード禁止を確認, 2: 前段の歌詞を読む, 3: 3つのJSONを書く],
          引数: [context: 解析の文脈, options: 検証済みの設定],
          戻り値: [成果物の相対パス一覧]
        }
        """
        assert options["allow_model_download"] is False
        metadata = self.metadata(context, options)
        source = context.root / options["lyrics_artifact"]
        segments = json.loads(source.read_text(encoding="utf-8"))["segments"]
        return [
            context.write_json("lyrics.json", {**metadata, "segments": segments}),
            context.write_json("alignment.json", {**metadata, "lines": segments}),
            context.write_json("alignment_evidence.json", {**metadata, "items": []}),
        ]


class FakePitch(FakeAdapter):
    """
    {
      責務: [FakePitch: 固定の音高情報を返す],
      フィールド: [stage: 段名, schema: 実アダプタの設定スキーマ]
    }
    """

    stage, schema = "pitch", PitchOptions

    def analyze(self, context: AnalysisContext, options: dict) -> list[str]:
        """
        {
          責務: [analyze: 音高の成果物を書き出す],
          処理: [1: 共通の識別情報をpitch.jsonとpitch_evidence.jsonへ書く],
          引数: [context: 解析の文脈, options: 検証済みの設定],
          戻り値: [成果物の相対パス一覧]
        }
        """
        metadata = self.metadata(context, options)
        return [
            context.write_json("pitch.json", metadata),
            context.write_json("pitch_evidence.json", metadata),
        ]


class FakeEvents(FakeAdapter):
    """
    {
      責務: [FakeEvents: 固定の歌唱イベント情報を返す],
      フィールド: [stage: 段名, schema: 実アダプタの設定スキーマ]
    }
    """

    stage, schema = "events", VocalEventOptions

    def analyze(self, context: AnalysisContext, options: dict) -> list[str]:
        """
        {
          責務: [analyze: 歌唱イベントの成果物を書き出す],
          処理: [1: 前段の成果物の存在を確認, 2: 2つのJSONを書く],
          引数: [context: 解析の文脈, options: 検証済みの設定],
          戻り値: [成果物の相対パス一覧]
        }
        """
        for key in ("pitch_artifact", "alignment_artifact"):
            assert (context.root / options[key]).is_file()
        metadata = self.metadata(context, options)
        return [
            context.write_json("vocal_events.json", metadata),
            context.write_json("vocal_event_evidence.json", metadata),
        ]


class FakeNotes(FakeAdapter):
    """
    {
      責務: [FakeNotes: 歌詞区間に対応する固定の音符を返す],
      フィールド: [stage: 段名, schema: 実アダプタの設定スキーマ]
    }
    """

    stage, schema = "notes", NotesOptions

    def analyze(self, context: AnalysisContext, options: dict) -> list[str]:
        """
        {
          責務: [analyze: 音符の成果物を書き出す],
          処理: [1: 前段の成果物の存在を確認, 2: A4の音符1個と根拠を書く],
          引数: [context: 解析の文脈, options: 検証済みの設定],
          戻り値: [成果物の相対パス一覧]
        }
        """
        for key in ("pitch_artifact", "vocal_event_artifact", "alignment_artifact"):
            assert (context.root / options[key]).is_file()
        metadata = self.metadata(context, options)
        note = {
            "id": "note-1",
            "start_sample": 0,
            "end_sample": metadata["duration_samples"],
            "midi_note": 69,
            "pitch_confidence": None,
            "lyric_segment_id": "line-1",
        }
        return [
            context.write_json("notes.json", {**metadata, "notes": [note]}),
            context.write_json("note_candidates.json", metadata),
            context.write_json("note_evidence.json", metadata),
        ]


def test_offline_pipeline_completes_without_models(tmp_path: Path, monkeypatch):
    """
    {
      責務: [test_offline_pipeline_completes_without_models: 全段の完走と成果物を検査する],
      処理: [
        1: 通信を禁止する,
        2: 3秒の440Hz合成音声を作る,
        3: 偽アダプタでSongAdapterを実行する,
        4: 実行順・成果物・ダウンロード禁止を確認する
      ],
      引数: [tmp_path: 一時ディレクトリ, monkeypatch: 通信の差し替え],
      戻り値: [なし]
    }
    """

    def refuse(*args, **kwargs):
        """
        {
          責務: [refuse: 通し実行中の外部接続を失敗にする],
          処理: [1: AssertionErrorを送出する],
          引数: [args: 接続の位置引数, kwargs: 接続のキーワード引数],
          戻り値: [なし(常に例外)]
        }
        """
        raise AssertionError("network access during offline pipeline")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    source = tmp_path / "input.wav"
    mono = 0.2 * np.sin(2 * np.pi * 440 * np.arange(FRAMES) / RATE)
    sf.write(source, np.repeat(mono[:, None], 2, axis=1), RATE, subtype="FLOAT")

    calls: list[str] = []
    fakes = (FakeStems, FakeLyrics, FakeAlignment, FakePitch, FakeEvents, FakeNotes)
    adapter = SongAdapter(AdapterRegistry([fake(calls) for fake in fakes]))
    context = AnalysisContext(
        tmp_path, f"jobs/{uuid4()}/{uuid4()}", source, Event(), lambda progress, name: None
    )
    offline = {"allow_model_download": False, "device": "cpu"}
    artifacts = adapter.analyze(
        context,
        {"title": "offline", "stage_options": {"lyrics": offline, "alignment": offline}},
    )

    assert calls == list(STAGES)
    for stage in STAGES:
        for name in OUTPUTS[stage]:
            relative = f"{context.output_prefix}/stages/{stage}/{name}"
            assert relative in artifacts
            assert (tmp_path / relative).is_file()
    assert any(item.endswith("/quality_report.json") for item in artifacts)
    assert artifacts[-1].endswith("/song-result.json")
    result = json.loads((tmp_path / artifacts[-1]).read_text(encoding="utf-8"))
    for asset in result["assets"]:
        data = (tmp_path / asset["source"]).read_bytes()
        assert hashlib.sha256(data).hexdigest() == asset["sha256"]
    assert result["bundle"]["song"]["duration_samples"] == FRAMES
    assert result["bundle"]["notes"]["notes"][0]["midi_note"] == 69
    stages = result["bundle"]["evidence"]["items"][0]["evidence"]["stages"]
    downloads = {
        stage["role"]: stage["options"]["allow_model_download"]
        for stage in stages
        if "allow_model_download" in stage["options"]
    }
    assert downloads == {"lyrics": False, "alignment": False}
