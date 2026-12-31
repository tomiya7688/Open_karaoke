"""alignment段の契約を、実モデル無し(偽のCTCバックエンド)で検査する。

実モデル(wav2vec2)は使わず、決定的な確率列を返す偽のバックエンドで
AlignmentAdapter.analyze を実行する。成果物の形と、モデル取得が起きないことを確認する。
"""

import json
from threading import Event

import numpy as np
import pytest
import soundfile as sf

import open_karaoke_analysis.alignment_backend as backend_module
from open_karaoke_analysis.adapters import AnalysisContext
from open_karaoke_analysis.alignment import AlignmentAdapter
from open_karaoke_analysis.contracts import ServiceError

OUTPUT_PREFIX = "jobs/alignment/contract-fake"
EXPECTED_OUTPUTS = ["lyrics.json", "alignment.json", "alignment_evidence.json"]
# 16 kHzへ落とした後の1フレーム(20 ms)あたりのsample数。
FRAME_SAMPLES_16K = 320


class FakeCtcBackend:
    """
    {
      責務: [FakeCtcBackend: 実モデルの代わりに決定的なCTC確率列を返す偽のバックエンド]
      処理: [
        1: 語彙と空白(blank)の番号を固定する,
        2: emissionsは入力長に比例したフレーム数で、先頭三分の一を空白、中三分の一を「あ」、
           残りを「い」の最有力とする確率列を返す,
        3: prepareで受け取った設定と、closeの呼出回数を記録する
      ]
      フィールド: [
        vocabulary: 文字から語彙番号への対応(あ=1, い=2),
        blank_id: 空白の番号(0),
        prepare_calls: prepareに渡された設定の一覧,
        close_calls: close呼出回数,
        emission_calls: emissionsに渡された入力長の一覧
      ]
      副作用: [なし(記録用の属性を更新するのみ)]
      補足: [CTCのlog確率は、最有力0.9、他の2クラスは0.05の固定値。実音声には依存しない]
    }
    """

    vocabulary = {"あ": 1, "い": 2}
    blank_id = 0

    def __init__(self):
        self.prepare_calls: list[dict] = []
        self.close_calls = 0
        self.emission_calls: list[int] = []

    def prepare(self, context, options):
        """
        {
          責務: [prepare: 準備呼出しを記録する。モデル取得は行わない]
          処理: [1: 中断確認, 2: 渡された設定を記録する]
          引数: [context: 実行文脈, options: 検証済みの整列設定]
          戻り値: [なし]
          副作用: [prepare_callsへ設定を追加する]
        }
        """
        context.checkpoint()
        self.prepare_calls.append(dict(options))

    def emissions(self, samples):
        """
        {
          責務: [emissions: 入力長から決まる決定的なCTC log確率(frames x classes)を返す]
          処理: [
            1: 入力長から、20 ms刻みのフレーム数を求める,
            2: 三分割した区間ごとに最有力クラス(空白、あ、い)を置く,
            3: 最有力0.9、他0.05としてlogを取る
          ]
          引数: [samples: 16 kHz monoのfloat32配列]
          戻り値: [frames x 3 のlog確率(numpy配列)]
          副作用: [emission_callsへ入力長を追加する]
        }
        """
        self.emission_calls.append(len(samples))
        frames = max(3, len(samples) // FRAME_SAMPLES_16K)
        third = frames // 3
        labels = [0] * third + [1] * third + [2] * third + [0] * (frames - 3 * third)
        values = np.full((frames, 3), 0.05)
        values[np.arange(frames), labels] = 0.9
        return np.log(values)

    def identity(self):
        """
        {
          責務: [identity: 偽バックエンドの識別情報を返す]
          処理: [1: 固定の識別子と版を返す]
          引数: [なし]
          戻り値: [識別情報の辞書]
        }
        """
        return {"id": "contract-fake-ctc", "revision": "fake-1", "synthetic": True}

    def close(self):
        """
        {
          責務: [close: 終了呼出しを記録する]
          処理: [1: close_callsを1増やす]
          引数: [なし]
          戻り値: [なし]
          副作用: [close_callsを更新する]
        }
        """
        self.close_calls += 1


def write_case(root, text="あい", samples=None):
    """
    {
      責務: [write_case: 歌詞と48 kHz float32の入力WAVを作り、解析の文脈を返す]
      処理: [
        1: 音声(指定が無ければ0.1の正弦波、1秒)をvocals.wavへ書く,
        2: 1区間の歌詞をinput.jsonへ書く,
        3: 出力先と入力を指す文脈を組む
      ]
      引数: [root: 作業ディレクトリ, text: 歌詞の本文, samples: 音声の配列(省略可)]
      戻り値: [(AnalysisContext, 歌詞の辞書)]
      副作用: [root配下にvocals.wavとinput.jsonを書く]
    }
    """
    if samples is None:
        samples = 0.1 * np.sin(2 * np.pi * 220 * np.arange(48000) / 48000)
    sf.write(root / "vocals.wav", samples, 48000, subtype="FLOAT")
    lyrics = {
        "format_version": 1,
        "analysis_version": 1,
        "segments": [
            {
                "id": "line-1",
                "text": text,
                "start_sample": 0,
                "end_sample": 48000,
                "text_confidence": None,
                "timing_confidence": None,
                "source": "asr-fake",
            }
        ],
    }
    (root / "input.json").write_text(json.dumps(lyrics), encoding="utf-8")
    context = AnalysisContext(root, OUTPUT_PREFIX, root / "vocals.wav", Event(), lambda *_: None)
    return context, lyrics


def load(root, name):
    """
    {
      責務: [load: 出力成果物のJSONを読む]
      処理: [1: OUTPUT_PREFIX配下のnameを読み、JSONとして返す]
      引数: [root: 作業ディレクトリ, name: 成果物のファイル名]
      戻り値: [JSONの辞書]
    }
    """
    return json.loads((root / OUTPUT_PREFIX / name).read_text(encoding="utf-8"))


def test_fake_backend_writes_contract_artifacts(tmp_path):
    """
    {
      責務: [偽のバックエンドで3成果物が契約どおり出ることを検査する]
      処理: [
        1: 解析を1回実行し、返り値が3成果物の相対パスであることを確認する,
        2: lyrics.jsonで整列済みの区間時刻が入ることを確認する,
        3: alignment.jsonとalignment_evidence.jsonで整列の要約と根拠の型を確認する
      ]
      引数: [tmp_path: pytestの一時ディレクトリ]
      戻り値: [なし]
      エラー: [assertion失敗で不合格]
    }
    """
    context, _ = write_case(tmp_path)
    backend = FakeCtcBackend()
    adapter = AlignmentAdapter(lambda: backend)
    options = adapter.validate_options({"lyrics_artifact": "input.json"})

    paths = adapter.analyze(context, options)

    assert paths == [f"{OUTPUT_PREFIX}/{name}" for name in EXPECTED_OUTPUTS]
    for path in paths:
        assert (tmp_path / path).is_file()

    lyrics = load(tmp_path, "lyrics.json")
    assert lyrics["format_version"] == 1
    assert len(lyrics["segments"]) == 1
    segment = lyrics["segments"][0]
    assert segment["id"] == "line-1"
    assert segment["source"] == adapter.info.id
    assert 0 <= segment["start_sample"] < segment["end_sample"] <= 48000

    details = load(tmp_path, "alignment.json")
    assert details["inference_performed"] is True
    assert details["candidate_only"] is True
    assert details["singing_accuracy_verified"] is False
    assert details["confidence_calibrated"] is False
    assert details["model"]["id"] == "contract-fake-ctc"
    assert details["aligned_units"] == 2
    assert details["total_units"] == 2
    line = details["lines"][0]
    assert line["status"] == "aligned"
    assert [c["status"] for c in line["characters"]] == ["aligned", "aligned"]

    evidence = load(tmp_path, "alignment_evidence.json")
    assert evidence["items"][0]["target_id"] == "lyrics"
    item = evidence["items"][1]
    assert item["target_id"] == "line-1"
    assert item["evidence"]["timing_kind"] == "ctc_forced"
    assert item["evidence"]["confidence_calibrated"] is False


def test_fake_backend_lifecycle_and_options(tmp_path):
    """
    {
      責務: [偽のバックエンドの準備・終了が1回ずつ呼ばれることを検査する]
      処理: [
        1: 解析を実行する,
        2: prepareが1回、渡された設定がallow_model_download=Falseを含むことを確認する,
        3: emissionsが16 kHzの入力で呼ばれ、closeが1回だけ呼ばれることを確認する
      ]
      引数: [tmp_path: pytestの一時ディレクトリ]
      戻り値: [なし]
      エラー: [assertion失敗で不合格]
    }
    """
    context, _ = write_case(tmp_path)
    backend = FakeCtcBackend()
    adapter = AlignmentAdapter(lambda: backend)
    options = adapter.validate_options(
        {"lyrics_artifact": "input.json", "allow_model_download": False}
    )

    adapter.analyze(context, options)

    assert len(backend.prepare_calls) == 1
    assert backend.prepare_calls[0]["allow_model_download"] is False
    assert len(backend.emission_calls) == 1
    # 48 kHzの1秒を1:3で落とすと16000 sample。
    assert backend.emission_calls[0] == 16000
    assert backend.close_calls == 1


def test_silent_segment_skips_backend_and_writes_fallback(tmp_path):
    """
    {
      責務: [無音の区間では推論せず、粗いASR時刻で成果物を書くことを検査する]
      処理: [
        1: 無音の入力で解析を実行する,
        2: prepareとemissionsが呼ばれないことを確認する,
        3: 区間が未整列で、理由がdigital_silence_or_too_shortであることを確認する
      ]
      引数: [tmp_path: pytestの一時ディレクトリ]
      戻り値: [なし]
      エラー: [assertion失敗で不合格]
    }
    """
    context, _ = write_case(tmp_path, samples=np.zeros(48000))
    backend = FakeCtcBackend()
    adapter = AlignmentAdapter(lambda: backend)
    options = adapter.validate_options({"lyrics_artifact": "input.json"})

    adapter.analyze(context, options)

    assert backend.prepare_calls == []
    assert backend.emission_calls == []
    details = load(tmp_path, "alignment.json")
    assert details["inference_performed"] is False
    assert details["lines"][0]["status"] == "unaligned"
    assert "digital_silence_or_too_short" in details["lines"][0]["flags"]
    lyrics = load(tmp_path, "lyrics.json")
    assert lyrics["segments"][0]["source"] == "asr-fake"


def test_validate_options_keeps_allow_model_download_false(tmp_path):
    """
    {
      責務: [モデル取得の無効指定が設定から消えないことを検査する]
      処理: [1: Falseで検証する, 2: Falseのまま残り既定はTrueであることを確認する]
      引数: [tmp_path: pytestの一時ディレクトリ(未使用)]
      戻り値: [なし]
      エラー: [assertion失敗で不合格]
    }
    """
    adapter = AlignmentAdapter(FakeCtcBackend)
    disabled = adapter.validate_options(
        {"lyrics_artifact": "input.json", "allow_model_download": False}
    )
    default = adapter.validate_options({"lyrics_artifact": "input.json"})
    assert disabled["allow_model_download"] is False
    assert default["allow_model_download"] is True


def test_disabled_download_never_touches_network(tmp_path, monkeypatch):
    """
    {
      責務: [モデル取得が無効なら、未導入でも通信・取得が起きないことを検査する]
      処理: [
        1: 通信と個別ファイル取得を失敗する関数に差し替える,
        2: 空の保存先でallow_download=Falseのmodel_snapshotを呼ぶ,
        3: model_not_installedのエラーになり、通信関数が一度も呼ばれないことを確認する
      ]
      引数: [tmp_path: pytestの一時ディレクトリ, monkeypatch: pytestの差替え機構]
      戻り値: [なし]
      副作用: [差替えはテスト終了時に戻る]
      エラー: [assertion失敗で不合格]
    }
    """
    calls = []

    def forbidden(*args, **kwargs):
        """
        {
          責務: [forbidden: 呼ばれたら記録して失敗させる]
          処理: [1: 呼出しを記録する, 2: AssertionErrorを送出する]
          引数: [任意(未使用)]
          戻り値: [なし(送出のみ)]
          エラー: [AssertionError]
        }
        """
        calls.append(args)
        raise AssertionError("network or download must not be used")

    monkeypatch.setattr(backend_module, "download_file", forbidden)
    monkeypatch.setattr(backend_module.HttpsTransport, "__call__", forbidden)
    context = AnalysisContext(tmp_path, OUTPUT_PREFIX, None, Event(), lambda *_: None)

    with pytest.raises(ServiceError) as error:
        backend_module.model_snapshot(context, allow_download=False)

    assert error.value.detail.code == "model_not_installed"
    assert calls == []
    assert not (tmp_path / "models").exists()
