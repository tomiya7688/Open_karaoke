"""参考譜面(SMF)を全曲解析の外部候補として渡す経路の試験。音高・採点の精度は主張しない。"""

import hashlib
import json

import pytest
from test_midi_import import off, on, smf, track
from test_song import FixtureStage, context, fixture_registry, result, source  # noqa: F401

from open_karaoke_analysis.adapters import AdapterRegistry
from open_karaoke_analysis.contracts import ServiceError
from open_karaoke_analysis.notes import NotesAdapter
from open_karaoke_analysis.pitch import PitchAdapter
from open_karaoke_analysis.song import SongAdapter
from open_karaoke_analysis.vocal_events import VocalEventAdapter

# 120 BPM・480 PPQで先頭から48 tick(2400 sample)のA4。曲長9600 sampleに収まる。
SHORT = track([(0, on(0, 69)), (48, off(0, 69))])
# 960 tick(48000 sample)の音符。曲長を超える。
LONG = track([(0, on(0, 69)), (960, off(0, 69))])


# {
#   "責務": "_write: 参考譜面をartifact rootへ置く",
#   "処理": ["1トラックのSMFを書き出す"],
#   "引数": ["root: artifact root", "events: トラックのbytes"],
#   "戻り値": ["書いたbytes"]
# }
def _write(root, events=SHORT):
    data = smf([events])
    (root / "score.mid").write_bytes(data)
    return data


# {
#   "責務": "_real_registry: pitch/events/notesを実Adapterにしたregistryを作る",
#   "処理": ["前段だけをfixtureにする"],
#   "引数": [],
#   "戻り値": ["AdapterRegistry"]
# }
def _real_registry():
    return AdapterRegistry(
        [FixtureStage(role, []) for role in ("stems", "lyrics", "alignment")]
        + [PitchAdapter(), VocalEventAdapter(), NotesAdapter()]
    )


# {
#   "責務": "参考譜面が候補として音符推定へ届き、hash・設定・役割が記録されることを確かめる",
#   "処理": ["実Adapterで全曲解析し、候補文書・evidence・assetsを照合する"],
#   "引数": ["tmp_path", "source: 440Hzの入力"],
#   "戻り値": []
# }
def test_reference_score_reaches_notes_stage_as_hint(tmp_path, source):  # noqa: F811
    data = _write(tmp_path)
    artifacts = SongAdapter(_real_registry()).analyze(
        context(tmp_path, source),
        {
            "title": "参考譜面",
            "analysis_version": 2,
            "reference_score_artifact": "score.mid",
            "reference_score_options": {"transpose_semitones": -2},
        },
    )
    document = next(a for a in artifacts if a.endswith("/stages/notes/reference_score.json"))
    candidates = json.loads((tmp_path / document).read_text(encoding="utf-8"))
    assert candidates["score_sha256"] == hashlib.sha256(data).hexdigest()
    assert candidates["role"] == "reference_hint"
    assert [
        (c["start_sample"], c["end_sample"], c["midi_note"]) for c in candidates["candidates"]
    ] == [(0, 2400, 67)]
    notes = next(a for a in artifacts if a.endswith("/stages/notes/note_evidence.json"))
    evidence = json.loads((tmp_path / notes).read_text(encoding="utf-8"))
    provider = evidence["source_models"]["external_candidates"]["id"]
    assert provider == "reference-score-smf-importer-v1"
    assert evidence["source_artifacts"]["external_candidates"] == document
    doc = result(tmp_path, artifacts)
    provenance = doc["bundle"]["evidence"]["items"][0]["evidence"]
    assert provenance["reference_score"] == {
        "sha256": hashlib.sha256(data).hexdigest(),
        "importer": "smf-importer-v1",
        "options": {"transpose_semitones": -2},
        "role": "reference_hint",
    }
    assert any(a["source"] == document for a in doc["assets"])


# {
#   "責務": "参考譜面の有無と内容がfingerprintを区別し、未指定時は項目が増えないことを確かめる",
#   "処理": ["指定なし・指定あり・移調ありの3回を比較する"],
#   "引数": ["tmp_path", "source"],
#   "戻り値": []
# }
def test_reference_score_changes_fingerprint_only_when_given(tmp_path, source):  # noqa: F811
    _write(tmp_path)
    adapter = SongAdapter(fixture_registry([]))
    seen = []
    for extra in (
        {},
        {"reference_score_artifact": "score.mid"},
        {
            "reference_score_artifact": "score.mid",
            "reference_score_options": {"transpose_semitones": 1},
        },
    ):
        artifacts = adapter.analyze(context(tmp_path, source), {"title": "t", **extra})
        bundle = result(tmp_path, artifacts)["bundle"]
        seen.append(bundle["evidence"]["items"][0]["evidence"])
    assert "reference_score" not in seen[0]
    assert len({item["analysis_fingerprint"] for item in seen}) == 3


# {
#   "責務": "壊れた譜面・曲より長い譜面はモデル推論の前に拒否することを確かめる",
#   "処理": ["段の呼出しが無いことと判別可能なcodeを確認する"],
#   "引数": ["tmp_path", "source", "data: 譜面bytes", "code: 期待するcode"],
#   "戻り値": []
# }
@pytest.mark.parametrize(
    "data,code",
    [
        (b"not a midi file", "score_import_unknown_format"),
        (smf([SHORT])[:-3], "midi_malformed"),
        (smf([LONG]), "midi_exceeds_song_duration"),
    ],
)
def test_bad_reference_score_is_rejected_before_inference(tmp_path, source, data, code):  # noqa: F811
    (tmp_path / "score.mid").write_bytes(data)
    calls = []
    with pytest.raises(ServiceError) as error:
        SongAdapter(fixture_registry(calls)).analyze(
            context(tmp_path, source), {"title": "t", "reference_score_artifact": "score.mid"}
        )
    assert error.value.detail.code == code
    assert calls == []


# {
#   "責務": "パイプライン所有の項目・不正値・譜面なしの設定を拒否することを確かめる",
#   "処理": ["validate_optionsがinvalid_optionsを返すことを確認する"],
#   "引数": ["extra: 追加する設定"],
#   "戻り値": []
# }
@pytest.mark.parametrize(
    "extra",
    [
        {"reference_score_options": {"track": 0}},
        {"reference_score_artifact": "s", "reference_score_options": {"duration_samples": 1}},
        {"reference_score_artifact": "s", "reference_score_options": {"channel": 16}},
        {
            "reference_score_artifact": "s",
            "stage_options": {"notes": {"candidate_artifact": "x.json"}},
        },
    ],
)
def test_invalid_reference_score_options(extra):
    with pytest.raises(ServiceError) as error:
        SongAdapter(fixture_registry([])).validate_options({"title": "t", **extra})
    assert error.value.detail.code == "invalid_options"
