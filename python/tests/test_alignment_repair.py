"""#108.4b-1 共同再整列の契約テスト(scripted emissionのみ。実歌唱での精度は主張しない)。"""

import json
from threading import Event
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf

from open_karaoke_analysis.adapters import AnalysisCancelled, AnalysisContext
from open_karaoke_analysis.alignment import AlignmentAdapter
from open_karaoke_analysis.alignment_repair import realign_adjacent
from open_karaoke_analysis.contracts import ServiceError

RATE = 48_000
OPTIONS = {"min_token_score": 0.05, "unit_kind": "character"}


def emission(path, classes=4):
    values = np.full((len(path), classes), 0.01 / (classes - 1))
    values[np.arange(len(path)), path] = 0.99
    return np.log(values)


class ScriptedBackend:
    vocabulary = {"あ": 1, "い": 2}
    blank_id = 0

    def __init__(self, path):
        self.path = path

    def prepare(self, context, options):
        context.checkpoint()

    def emissions(self, samples):
        return emission(self.path)

    def identity(self):
        return {"id": "scripted-ctc-fixture", "revision": "1", "synthetic": True}

    def close(self):
        pass


# あ い い あ: 同じ文字の間にblankを置く(CTCの規則)。
JOINT = [0, 1, 1, 0, 2, 2, 0, 2, 2, 0, 1, 1, 0]


def line(identifier, text, start, end, score):
    """元の整列行(alignment.jsonのlines相当)を手で作る。"""
    chars = [
        {"char": c, "char_start": i, "char_end": i + 1, "score": score, "status": "aligned"}
        for i, c in enumerate(text)
    ]
    return {
        "id": identifier,
        "text": text,
        "asr_start_sample": start,
        "asr_end_sample": end,
        "characters": chars,
    }


@pytest.fixture
def audio(tmp_path):
    wave = 0.1 * np.sin(2 * np.pi * 220 * np.arange(2 * RATE) / RATE)
    sf.write(tmp_path / "vocals.wav", wave, RATE, subtype="FLOAT")
    with sf.SoundFile(tmp_path / "vocals.wav") as handle:
        yield handle


def pair(score=0.5):
    return [line("a", "あい", 0, 60_000, score), line("b", "いあ", 40_000, 96_000, score)]


def test_overlapping_pair_is_realigned_without_overlap(audio):
    outcome = realign_adjacent(pair(), audio, ScriptedBackend(JOINT), OPTIONS, lambda: None)
    assert outcome.accepted and outcome.reason is None
    first, second = outcome.lines
    assert first["end_sample"] <= second["start_sample"]
    assert all(
        0 <= row["start_sample"] < row["end_sample"] <= 96_000 for row in first["characters"]
    )
    assert [row["char"] for row in first["characters"] + second["characters"]] == list("あいいあ")
    assert "joint_realigned" in first["flags"] and first["status"] == "aligned"
    assert outcome.original_mean == pytest.approx(0.5) and outcome.repaired_mean > 0.9


def test_a_result_that_lowers_the_score_is_rejected_and_nothing_is_returned(audio):
    outcome = realign_adjacent(pair(0.999), audio, ScriptedBackend(JOINT), OPTIONS, lambda: None)
    assert not outcome.accepted and outcome.reason == "score_regressed"
    assert outcome.lines == ()
    assert outcome.original_mean == pytest.approx(0.999) and outcome.repaired_mean < 0.999


def test_unscored_original_is_replaced_when_everything_aligns(audio):
    lines = pair()
    for item in lines:
        for char in item["characters"]:
            char["score"] = None
    outcome = realign_adjacent(lines, audio, ScriptedBackend(JOINT), OPTIONS, lambda: None)
    assert outcome.accepted and outcome.original_mean is None


def test_neighbours_outside_the_window_must_not_overlap(audio):
    backend = ScriptedBackend(JOINT)
    late = realign_adjacent(pair(), audio, backend, OPTIONS, lambda: None, previous_end=90_000)
    early = realign_adjacent(pair(), audio, backend, OPTIONS, lambda: None, next_start=1)
    assert late.reason == "neighbour_overlap" and early.reason == "neighbour_overlap"
    ok = realign_adjacent(
        pair(), audio, backend, OPTIONS, lambda: None, previous_end=0, next_start=96_000
    )
    assert ok.accepted


@pytest.mark.parametrize(
    "lines,reason",
    [
        ([], "line_count"),
        ([line("a", "あ" * 513, 0, 1000, 0.5)], "text_too_large"),
        ([line("a", " 、 ", 0, 1000, 0.5)], "no_alignable_text"),
        ([line("a", "う", 0, 5000, 0.5)], "out_of_vocabulary"),
        ([line("a", "あ", 0, 3 * RATE, 0.5)], "window_outside_audio"),
        ([line("a", "あい", 0, 5000, 0.5), line("b", "、", 4000, 9000, 0.5)], "no_alignable_text"),
        ([line("b", "あ", 4000, 9000, 0.5), line("a", "い", 0, 5000, 0.5)], "unordered_lines"),
        ([line("a", "あ", 5000, 5000, 0.5)], "unordered_lines"),
    ],
)
def test_unsafe_windows_are_skipped_with_a_reason(audio, lines, reason):
    outcome = realign_adjacent(lines, audio, ScriptedBackend(JOINT), OPTIONS, lambda: None)
    assert not outcome.accepted and outcome.reason == reason and outcome.lines == ()


def test_silence_too_few_frames_and_low_scores_keep_the_original(tmp_path):
    sf.write(tmp_path / "silent.wav", np.zeros(2 * RATE), RATE, subtype="FLOAT")
    with sf.SoundFile(tmp_path / "silent.wav") as silent:
        outcome = realign_adjacent(pair(), silent, ScriptedBackend(JOINT), OPTIONS, lambda: None)
        assert outcome.reason == "digital_silence_or_too_short"
    sf.write(tmp_path / "tone.wav", 0.1 * np.ones(2 * RATE), RATE, subtype="FLOAT")
    with sf.SoundFile(tmp_path / "tone.wav") as tone:
        short = realign_adjacent(pair(), tone, ScriptedBackend([0, 1, 0]), OPTIONS, lambda: None)
        assert short.reason == "no_ctc_path"
        strict = {**OPTIONS, "min_token_score": 1.0}
        low = realign_adjacent(pair(), tone, ScriptedBackend(JOINT), strict, lambda: None)
        assert low.reason == "low_acoustic_score" and low.repaired_mean > 0.9


def test_cancellation_is_not_swallowed(audio):
    def cancel():
        raise AnalysisCancelled

    with pytest.raises(AnalysisCancelled):
        realign_adjacent(pair(), audio, ScriptedBackend(JOINT), OPTIONS, cancel)


def test_single_line_matches_the_initial_alignment_exactly(tmp_path):
    """前処理の共有を固定する: 1区間の再整列は初回の整列と同じ文字・時刻・scoreになる。"""
    wave = 0.1 * np.sin(2 * np.pi * 220 * np.arange(RATE) / RATE)
    sf.write(tmp_path / "vocals.wav", wave, RATE, subtype="FLOAT")
    segment = {
        "id": "line-1",
        "text": "あい",
        "start_sample": 0,
        "end_sample": RATE,
        "text_confidence": None,
        "timing_confidence": None,
        "source": "asr-fixture",
    }
    lyrics = {"format_version": 1, "analysis_version": 1, "segments": [segment]}
    (tmp_path / "input.json").write_text(json.dumps(lyrics), encoding="utf-8")
    context = AnalysisContext(
        tmp_path, "jobs/alignment/fixture", tmp_path / "vocals.wav", Event(), lambda *_: None
    )
    path = [0, 1, 1, 0, 2, 2, 0]
    adapter = AlignmentAdapter(lambda: ScriptedBackend(path))
    options = adapter.validate_options({"lyrics_artifact": "input.json"})
    written = adapter.analyze(context, options)
    details = json.loads((tmp_path / written[1]).read_text(encoding="utf-8"))
    initial = details["lines"][0]
    with sf.SoundFile(tmp_path / "vocals.wav") as handle:
        outcome = realign_adjacent(
            [initial], handle, ScriptedBackend(path), options, context.checkpoint
        )
    assert outcome.accepted
    repaired = dict(outcome.lines[0])
    assert repaired.pop("flags") == ["joint_realigned"]
    expected = dict(initial)
    expected.pop("flags")
    assert repaired == expected


def test_a_window_over_thirty_seconds_is_skipped_before_any_audio_is_read():
    long_audio = SimpleNamespace(frames=40 * RATE)  # 読めば属性エラーになる: 読む前に拒否する
    outcome = realign_adjacent(
        [line("a", "あ", 0, 31 * RATE, 0.5)],
        long_audio,
        ScriptedBackend(JOINT),
        OPTIONS,
        lambda: None,
    )
    assert outcome.reason == "window_too_long"


def test_non_finite_audio_is_an_error_not_silence(tmp_path):
    wave = np.full(2 * RATE, 0.1, dtype=np.float32)
    wave[10] = np.nan
    sf.write(tmp_path / "bad.wav", wave, RATE, subtype="FLOAT")
    with sf.SoundFile(tmp_path / "bad.wav") as bad:
        with pytest.raises(ServiceError):
            realign_adjacent(pair(), bad, ScriptedBackend(JOINT), OPTIONS, lambda: None)


def overlap_context(tmp_path):
    """ASR窓が重なる2区間の歌詞を置き、整列段のcontextを返す。"""
    wave = 0.1 * np.sin(2 * np.pi * 220 * np.arange(2 * RATE) / RATE)
    sf.write(tmp_path / "vocals.wav", wave, RATE, subtype="FLOAT")
    rows = [("a", "あい", 0, 60_000), ("b", "いあ", 40_000, 96_000)]
    segments = [
        {
            "id": i,
            "text": t,
            "start_sample": s,
            "end_sample": e,
            "text_confidence": None,
            "timing_confidence": None,
            "source": "asr-fixture",
        }
        for i, t, s, e in rows
    ]
    lyrics = {"format_version": 1, "analysis_version": 1, "segments": segments}
    (tmp_path / "input.json").write_text(json.dumps(lyrics), encoding="utf-8")
    return AnalysisContext(
        tmp_path, "jobs/alignment/fixture", tmp_path / "vocals.wav", Event(), lambda *_: None
    )


class PerSegmentBackend(ScriptedBackend):
    """窓の長さで経路を変える: 窓ごとの独立整列は重なり、和集合の共同整列は重ならない。"""

    def emissions(self, samples):
        return emission(self.path if len(samples) > 20_000 else [0, 1, 1, 0, 2, 2, 0, 0])


def load_alignment(tmp_path, written):
    return [json.loads((tmp_path / name).read_text(encoding="utf-8")) for name in written]


def test_joint_realign_is_opt_in_and_off_output_has_no_repair_artifact(tmp_path):
    context = overlap_context(tmp_path)
    adapter = AlignmentAdapter(lambda: PerSegmentBackend(JOINT))
    options = adapter.validate_options({"lyrics_artifact": "input.json"})
    assert "joint_realign" not in options  # 既定では指紋・成果物が従来と同一
    written = adapter.analyze(context, options)
    assert [name.rsplit("/", 1)[1] for name in written] == [
        "lyrics.json",
        "alignment.json",
        "alignment_evidence.json",
    ]


def test_joint_realign_publishes_a_repair_record_and_never_overlaps(tmp_path):
    context = overlap_context(tmp_path)
    adapter = AlignmentAdapter(lambda: PerSegmentBackend(JOINT))
    options = adapter.validate_options({"lyrics_artifact": "input.json", "joint_realign": True})
    written = adapter.analyze(context, options)
    assert written[-1].endswith("/alignment_repair.json")
    lyrics, _, _, repair = load_alignment(tmp_path, written)
    (group,) = repair["groups"]
    assert group["line_ids"] == ["a", "b"] and {r["id"] for r in group["before"]} == {"a", "b"}
    assert group["accepted"] and group["reason"] is None
    spans = sorted((s["start_sample"], s["end_sample"]) for s in lyrics["segments"])
    assert all(a[1] <= b[0] for a, b in zip(spans, spans[1:], strict=False))
    # 再整列前は重なっていた(記録のbeforeから分かる)
    before = sorted((r["start_sample"], r["end_sample"]) for r in group["before"])
    assert before[0][1] > before[1][0]


def test_scored_lines_are_not_worsened_even_when_a_neighbour_is_unscored(audio):
    scored = line("a", "あい", 0, 60_000, 0.999)
    unscored = line("b", "いあ", 40_000, 96_000, 0.5)
    for char in unscored["characters"]:
        del char["score"]
    outcome = realign_adjacent(
        [scored, unscored], audio, ScriptedBackend(JOINT), OPTIONS, lambda: None
    )
    assert not outcome.accepted and outcome.reason == "score_regressed"


class KatakanaBackend(ScriptedBackend):
    """ひらがなの「ぃ」が語彙に無く、カタカナの「ィ」だけがある語彙のbackend。"""

    vocabulary = {"あ": 1, "ィ": 2}


def test_substitution_is_opt_in_same_sound_only_and_recorded(tmp_path):
    from open_karaoke_analysis.alignment import token_char

    vocab = {"ィ": 1, "プ": 2, "ぞ": 3, "じ": 4}
    assert token_char("ぃ", vocab, False) is None
    assert token_char("ぃ", vocab, True) == ("ィ", True)
    assert token_char("ぷ", vocab, True) == ("プ", True)
    assert token_char("ゾ", vocab, True) == ("ぞ", True)
    assert token_char("ぢ", vocab, True) == ("じ", True)
    assert token_char("ぶ", vocab, True) is None  # 別の音(ぷ→ぶ型)には置き換えない
    assert token_char("ぞ", vocab, True) == ("ぞ", False)


def test_substituted_characters_keep_their_text_and_are_flagged(tmp_path):
    wave = 0.1 * np.sin(2 * np.pi * 220 * np.arange(RATE) / RATE)
    sf.write(tmp_path / "vocals.wav", wave, RATE, subtype="FLOAT")
    segment = {
        "id": "line-1", "text": "あぃ", "start_sample": 0, "end_sample": RATE,
        "text_confidence": None, "timing_confidence": None, "source": "asr-fixture",
    }  # fmt: skip
    lyrics = {"format_version": 1, "analysis_version": 1, "segments": [segment]}
    (tmp_path / "input.json").write_text(json.dumps(lyrics), encoding="utf-8")
    adapter = AlignmentAdapter(lambda: KatakanaBackend([0, 1, 1, 0, 2, 2, 0]))
    context = AnalysisContext(
        tmp_path, "jobs/a/b", tmp_path / "vocals.wav", Event(), lambda *_: None
    )

    def line_for(extra):
        options = adapter.validate_options({"lyrics_artifact": "input.json", **extra})
        written = adapter.analyze(context, options)
        return options, json.loads((tmp_path / written[1]).read_text(encoding="utf-8"))["lines"][0]

    off_options, off = line_for({})
    assert "substitute_unsupported" not in off_options and "out_of_vocabulary" in off["flags"]
    on_options, on = line_for({"substitute_unsupported": True})
    assert "out_of_vocabulary" not in on["flags"]
    assert "unsupported_characters_substituted" in on["flags"]
    assert [c["char"] for c in on["characters"]] == ["あ", "ぃ"]  # 元の文字は保つ
    assert [c.get("substituted_as") for c in on["characters"]] == [None, "ィ"]
    with sf.SoundFile(tmp_path / "vocals.wav") as handle:
        repaired = realign_adjacent(
            [on], handle, KatakanaBackend([0, 1, 1, 0, 2, 2, 0]), on_options, context.checkpoint
        )
    assert repaired.accepted  # 初回と共同再整列で同じ置換が使われる
    assert repaired.lines[0]["characters"][1]["substituted_as"] == "ィ"
    assert "unsupported_characters_substituted" in repaired.lines[0]["flags"]


def test_onset_timing_extends_ends_to_the_next_onset_but_not_across_a_rest():
    from open_karaoke_analysis.alignment import HOLD_MAX_SAMPLES, extend_to_next_onset

    rows = [
        {"start_sample": 0, "end_sample": 100},
        {"start_sample": 4_800, "end_sample": 4_900},
        {"start_sample": 4_900 + HOLD_MAX_SAMPLES + 1, "end_sample": 99_999},
    ]
    extend_to_next_onset(rows)
    assert rows[0]["end_sample"] == 4_800  # 隙間なく続くので次の出だしまで延ばす
    assert rows[1]["end_sample"] == 4_900  # 休符を挟むので延ばさない
    assert rows[2]["end_sample"] == 99_999  # 最後の文字はそのまま
    touching = [{"start_sample": 0, "end_sample": 50}, {"start_sample": 50, "end_sample": 90}]
    extend_to_next_onset(touching)
    assert touching[0]["end_sample"] == 50


def test_onset_timing_is_opt_in_and_accepts_low_score_characters(tmp_path):
    wave = 0.1 * np.sin(2 * np.pi * 220 * np.arange(RATE) / RATE)
    sf.write(tmp_path / "vocals.wav", wave, RATE, subtype="FLOAT")
    segment = {
        "id": "line-1", "text": "あい", "start_sample": 0, "end_sample": RATE,
        "text_confidence": None, "timing_confidence": None, "source": "asr-fixture",
    }  # fmt: skip
    lyrics = {"format_version": 1, "analysis_version": 1, "segments": [segment]}
    (tmp_path / "input.json").write_text(json.dumps(lyrics), encoding="utf-8")
    # 「い」が弱い(低score)経路: 緩めないと行は整列済みにならない。
    weak = [0, 1, 1, 0, 2, 0, 0, 0, 0, 0]
    adapter = AlignmentAdapter(lambda: ScriptedBackend(weak))
    context = AnalysisContext(
        tmp_path, "jobs/o/n", tmp_path / "vocals.wav", Event(), lambda *_: None
    )

    def line_for(extra):
        options = adapter.validate_options(
            {"lyrics_artifact": "input.json", "min_token_score": 0.995, **extra}
        )
        written = adapter.analyze(context, options)
        return options, json.loads((tmp_path / written[1]).read_text(encoding="utf-8"))["lines"][0]

    off_options, off = line_for({})
    assert "onset_timing" not in off_options and off["status"] == "unaligned"
    _, on = line_for({"onset_timing": True})
    assert on["status"] == "aligned" and "onset_timing" in on["flags"]
    first, second = on["characters"]
    assert first["end_sample"] == second["start_sample"]  # 終了は次の出だしまで延びる


@pytest.mark.parametrize("trim", [False, True])
def test_joint_realign_applies_the_same_silent_tail_rule(audio, trim):
    """
    {
      責務: [共同再整列でも末尾の除外が同じ規則で働き、印は最後の行だけに付くことを確かめる],
      引数: [audio: 2秒の音声, trim: trim_silent_tailを有効にするか]
    }
    """

    class DelimiterTail(ScriptedBackend):
        vocabulary = {"あ": 1, "い": 2}

        def emissions(self, samples):
            """
            {
              責務: [emissions: 末尾が単語区切り(クラス3)だけのlog確率を返す],
              引数: [samples: 使わない],
              戻り値: [末尾で最後の文字の確率がblankより僅かに高いlog確率]
            }
            """
            values = np.full((len(self.path) + 1, 4), 1e-9)
            values[np.arange(len(self.path)), self.path] = 0.99
            # 最後の「あ」の本来の2フレームを弱くし(先頭側をやや強く)、末尾へ移りやすくする。
            values[len(self.path) - 3, [0, 1]] = [0.7, 0.3]
            values[len(self.path) - 2, [0, 1]] = [0.9, 0.1]
            values[-1, [1, 3]] = [1e-8, 1.0]
            return np.log(values / values.sum(axis=1, keepdims=True))

    options = {**OPTIONS, "min_token_score": 0.0, **({"trim_silent_tail": True} if trim else {})}
    lines = pair()
    for item in lines:
        for char in item["characters"]:
            char["score"] = None
    outcome = realign_adjacent(lines, audio, DelimiterTail(JOINT), options, lambda: None)
    assert outcome.accepted
    first, second = outcome.lines
    assert "silent_tail_trimmed" not in first["flags"]
    assert ("silent_tail_trimmed" in second["flags"]) is trim
    # 全14フレーム中、除外時は本来の位置(11フレーム目の終わり)、無効時は末尾で終わる。
    assert second["end_sample"] == (2 * (11 if trim else 14) * 96_000 + 14) // 28
