"""Vocal Event 段の契約を合成入力だけで検査する（実データは使わない）。"""

import hashlib
import json
import math
from threading import Event

import numpy as np
import soundfile as sf

from open_karaoke_analysis.adapters import AnalysisContext
from open_karaoke_analysis.vocal_event_features import HOP_SAMPLES, RATE
from open_karaoke_analysis.vocal_events import VocalEventAdapter

# 合成入力の長さ（80 hop = 38400 samples、0.8秒）。
DURATION = 38400

# 合成入力の発声区間。4800〜16800 は 220Hz、16800〜28800 は 440Hz、それ以外は無声。
VOICED_START = 4800
STEP_SAMPLE = 16800
VOICED_END = 28800

# 境界位置の許容誤差（1 hop 分）。
TOLERANCE = HOP_SAMPLES


def _pitch_document(duration, digest, frequency_at):
    """
    {
      "責務": "F0 系列の合成 pitch artifact（JSON）を組み立てる",
      "処理": ["hop ごとの frame を作る", "f0 と voiced_probability を設定する", "document を返す"],
      "引数": {
        "duration": "入力の総サンプル数",
        "digest": "入力 WAV の sha256",
        "frequency_at": "開始サンプルから F0(Hz) または None を返す関数"
      },
      "戻り値": {"document": "pitch artifact の辞書"}
    }
    """
    frames = []
    for index, start in enumerate(range(0, duration, HOP_SAMPLES)):
        hz = frequency_at(start)
        end = min(start + 1920, duration)
        frames.append(
            {
                "index": index,
                "start_sample": start,
                "end_sample": end,
                "center_sample": (start + end) // 2,
                "f0_hz": hz,
                "midi": 69 + 12 * math.log2(hz / 440) if hz else None,
                "confidence": 0.9 if hz else 0.0,
                "voiced_probability": 0.95 if hz is not None else 0.02,
                "voiced": hz is not None,
            }
        )
    return {
        "format_version": 1,
        "analysis_version": 1,
        "model": {"id": "fixture-pitch", "version": "1"},
        "sample_rate": RATE,
        "window_samples": 1920,
        "hop_samples": HOP_SAMPLES,
        "duration_samples": duration,
        "input_sha256": digest,
        "mode": "ensemble",
        "detectors": [],
        "options": {},
        "confidence_calibrated": False,
        "voiced_probability_calibrated": False,
        "real_singing_accuracy_verified": False,
        "frames": frames,
    }


def _write_case(tmp_path, audio, frequency_at):
    """
    {
      "責務": "合成 WAV と pitch artifact を一時ディレクトリに書き出す",
      "処理": ["audio を FLOAT の WAV として書く", "WAV の sha256 を求める", "pitch.json を書く"],
      "引数": {
        "tmp_path": "書き出し先の一時ディレクトリ",
        "audio": "合成音声の float32 配列",
        "frequency_at": "開始サンプルから F0(Hz) または None を返す関数"
      },
      "戻り値": [],
      "副作用": {"vocals.wav, pitch.json": "tmp_path 直下に作成する"}
    }
    """
    sf.write(tmp_path / "vocals.wav", audio, RATE, subtype="FLOAT")
    digest = hashlib.sha256((tmp_path / "vocals.wav").read_bytes()).hexdigest()
    document = _pitch_document(len(audio), digest, frequency_at)
    (tmp_path / "pitch.json").write_text(json.dumps(document), encoding="utf-8")


def _voiced_step_audio():
    """
    {
      "責務": "220Hz から 440Hz へ変化する合成音声を作る（無声区間は無音）",
      "処理": ["サンプル番号の区間ごとに正弦波を置く", "float32 配列へ変換する"],
      "引数": {},
      "戻り値": {"audio": "長さ DURATION の float32 配列"},
      "補足": ["実音声ではなく、F0 変化の境界を確かめるための合成信号"]
    }
    """
    samples = np.arange(DURATION, dtype=np.float64)
    audio = np.zeros(DURATION, dtype=np.float64)
    first = (samples >= VOICED_START) & (samples < STEP_SAMPLE)
    second = (samples >= STEP_SAMPLE) & (samples < VOICED_END)
    audio[first] = 0.45 * np.sin(2 * np.pi * 220 * samples[first] / RATE)
    audio[second] = 0.45 * np.sin(2 * np.pi * 440 * samples[second] / RATE)
    return audio.astype(np.float32)


def _voiced_step_frequency(sample):
    """
    {
      "責務": "合成入力の開始サンプルに対応する F0 を返す",
      "処理": ["無声区間なら None を返す", "区間に応じて 220Hz または 440Hz を返す"],
      "引数": {"sample": "hop の開始サンプル"},
      "戻り値": {"hz": "F0(Hz)、無声なら None"}
    }
    """
    if sample < VOICED_START or sample >= VOICED_END:
        return None
    return 220.0 if sample < STEP_SAMPLE else 440.0


def _run_adapter(tmp_path, options):
    """
    {
      "責務": "VocalEventAdapter.analyze を実行し、出力 JSON を読み戻す",
      "処理": [
        "AnalysisContext を作る",
        "options を検証して analyze を呼ぶ",
        "出力を JSON として読む"
      ],
      "引数": {
        "tmp_path": "入力と出力を置く一時ディレクトリ",
        "options": "adapter に渡す未検証のオプション辞書"
      },
      "戻り値": {"timeline, evidence": "vocal_events.json と vocal_event_evidence.json の辞書の組"},
      "副作用": {"tmp_path": "vocal_events.json と vocal_event_evidence.json を書き出す"}
    }
    """
    context = AnalysisContext(
        tmp_path,
        "jobs/events/synthetic",
        tmp_path / "vocals.wav",
        Event(),
        lambda *_: None,
    )
    adapter = VocalEventAdapter()
    paths = adapter.analyze(context, adapter.validate_options(options))
    timeline, evidence = [
        json.loads((tmp_path / path).read_text(encoding="utf-8")) for path in paths
    ]
    return timeline, evidence


def _assert_boundary_schema(boundaries, threshold):
    """
    {
      "責務": "境界リストが契約どおりの形と順序であることを検査する",
      "処理": [
        "各要素のキーと型を検査する",
        "確率が閾値以上で 0〜1 に収まることを検査する",
        "sample の昇順を検査する"
      ],
      "引数": {
        "boundaries": "pick_boundaries 相当の境界リスト",
        "threshold": "boundary_threshold の値"
      },
      "戻り値": [],
      "エラー": {"AssertionError": "契約違反を検出したとき"}
    }
    """
    samples = [item["sample"] for item in boundaries]
    assert samples == sorted(samples)
    for item in boundaries:
        assert set(item) == {"index", "sample", "probability"}
        assert isinstance(item["index"], int)
        assert isinstance(item["sample"], int)
        assert 0 <= item["index"] < DURATION // HOP_SAMPLES + 1
        assert threshold <= item["probability"] <= 1.0


def test_voiced_step_publishes_boundary_contract(tmp_path):
    """
    {
      "責務": "F0 が変化する合成入力で、境界成果物の形と位置を検査する",
      "処理": [
        "合成 WAV と pitch を書く",
        "ensemble で analyze する",
        "timeline と evidence の共通メタデータを検査する",
        "境界の形と順序を検査する",
        "期待位置の近くに境界があることを検査する"
      ],
      "引数": {"tmp_path": "pytest の一時ディレクトリ"},
      "戻り値": [],
      "エラー": {"AssertionError": "成果物の契約に違反したとき"}
    }
    """
    _write_case(tmp_path, _voiced_step_audio(), _voiced_step_frequency)
    timeline, evidence = _run_adapter(
        tmp_path,
        {"pitch_artifact": "pitch.json", "boundary_threshold": 0.45},
    )

    assert timeline["format_version"] == 1
    assert timeline["sample_rate"] == RATE
    assert timeline["hop_samples"] == HOP_SAMPLES
    assert timeline["duration_samples"] == DURATION
    assert timeline["boundary_probability_calibrated"] is False
    assert timeline["real_singing_accuracy_verified"] is False
    assert len(timeline["frames"]) == math.ceil(DURATION / HOP_SAMPLES)
    assert timeline["input_sha256"] == evidence["input_sha256"]
    assert len(evidence["frames"]) == len(timeline["frames"])

    for frame in timeline["frames"]:
        assert 0.0 <= frame["note_boundary_probability"] <= 1.0
        assert 0.0 <= frame["lyric_boundary_probability"] <= 1.0

    _assert_boundary_schema(timeline["note_boundaries"], 0.45)
    _assert_boundary_schema(timeline["lyric_boundaries"], 0.45)
    for expected in [VOICED_START, STEP_SAMPLE, VOICED_END]:
        nearest = min(timeline["note_boundaries"], key=lambda item: abs(item["sample"] - expected))
        assert abs(nearest["sample"] - expected) <= TOLERANCE


def test_boundaries_respect_minimum_distance(tmp_path):
    """
    {
      "責務": "連続する境界が min_boundary_distance_samples 以上に離れることを検査する",
      "処理": ["合成入力で analyze する", "note と lyric の境界の間隔を検査する"],
      "引数": {"tmp_path": "pytest の一時ディレクトリ"},
      "戻り値": [],
      "エラー": {"AssertionError": "最小間隔を下回る境界があるとき"}
    }
    """
    _write_case(tmp_path, _voiced_step_audio(), _voiced_step_frequency)
    timeline, _ = _run_adapter(
        tmp_path,
        {
            "pitch_artifact": "pitch.json",
            "boundary_threshold": 0.45,
            "min_boundary_distance_ms": 30,
        },
    )
    minimum = timeline["min_boundary_distance_samples"]
    assert minimum == round(30 * RATE / 1000)
    for key in ["note_boundaries", "lyric_boundaries"]:
        samples = [item["sample"] for item in timeline[key]]
        for left, right in zip(samples, samples[1:], strict=False):
            assert right - left >= minimum


def test_unvoiced_only_input_yields_no_voiced_boundaries(tmp_path):
    """
    {
      "責務": "無声だけの合成入力では発声境界が 0 件になることを検査する",
      "処理": [
        "無音の音声と全 frame 無声の pitch を書く",
        "ensemble で analyze する",
        "note と lyric の境界が空であることを検査する",
        "F0 遷移特徴が全 frame で 0 であることを検査する"
      ],
      "引数": {"tmp_path": "pytest の一時ディレクトリ"},
      "戻り値": [],
      "エラー": {"AssertionError": "無声入力で境界が出たとき"},
      "補足": ["無声でも成果物は全 frame 分の時系列として出る"]
    }
    """
    silent = np.zeros(DURATION, dtype=np.float32)
    _write_case(tmp_path, silent, lambda sample: None)
    timeline, evidence = _run_adapter(tmp_path, {"pitch_artifact": "pitch.json"})

    assert timeline["note_boundaries"] == []
    assert timeline["lyric_boundaries"] == []
    assert evidence["note_onset_events"] == []
    assert len(timeline["frames"]) == math.ceil(DURATION / HOP_SAMPLES)
    for frame in timeline["frames"]:
        assert frame["features"]["f0_transition"] == 0.0
        assert frame["features"]["voiced_transition"] == 0.0
