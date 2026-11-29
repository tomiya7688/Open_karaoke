"""#42 PJS参照変換の契約テスト(合成の小さな入力のみ。コーパス本体は使わない)。"""

import pytest

from open_karaoke_analysis.pjs_reference import (
    PjsReferenceError,
    align_units,
    convert_corpus,
    parse_lab,
    parse_syllables,
    split_syllable,
)

XML = (
    "<score><lyric><text>ま</text></lyric><lyric><text>とー</text></lyric>"
    "<lyric><text>みょ</text></lyric><lyric><text> かっ\n</text></lyric></score>"
)
# 1フレームを0.1秒(1_000_000 = 100 ns単位)にする。
LAB = "\n".join(
    f"{i * 1_000_000} {(i + 1) * 1_000_000} {p}"
    for i, p in enumerate("pau m a t o my o k a cl pau".split())
)


def test_syllables_are_split_into_expected_phones():
    assert split_syllable("みょ").consonants == ("my",) and split_syllable("みょ").vowel == "o"
    assert split_syllable("とー").extra_vowels == 1
    assert split_syllable("かっ").geminate and split_syllable("ん").vowel == "N"
    assert split_syllable("ふぁ").consonants == ("f",) and split_syllable("てぃ").vowel == "i"
    with pytest.raises(PjsReferenceError):
        split_syllable("A")


def test_units_cover_every_phone_exactly_and_convert_to_48khz_samples():
    units = align_units(parse_syllables(XML), parse_lab(LAB))
    assert [u.text for u in units] == ["ま", "とー", "みょ", "かっ"]
    assert (units[0].start_sample, units[0].end_sample) == (4_800, 14_400)  # m a: 0.1-0.3 s
    assert units[3].end_sample == 10 * 4_800  # 促音 cl まで含める
    assert all(a.end_sample <= b.start_sample for a, b in zip(units, units[1:], strict=False))


def test_a_long_vowel_may_be_one_or_two_phones():
    two = parse_lab("0 1000000 t\n1000000 2000000 o\n2000000 3000000 o")
    assert align_units(["とー"], two)[0].end_sample == 3 * 4_800
    assert align_units(["と", "お"], two)[1].text == "お"


@pytest.mark.parametrize(
    "syllables, lab",
    [
        (["ま", "か"], "0 1000000 m\n1000000 2000000 a"),  # 音素が足りない
        (["ま"], "0 1000000 m\n1000000 2000000 a\n2000000 3000000 i"),  # 音素が余る
        (["ま"], "0 1000000 k\n1000000 2000000 a"),  # 子音が違う
    ],
)
def test_a_mismatch_is_rejected_not_approximated(syllables, lab):
    with pytest.raises(PjsReferenceError):
        align_units(syllables, parse_lab(lab))


def test_bad_label_lines_are_rejected():
    for bad in ("0 5 a", "x y a", "5 5 a", "0 10 a\n5 20 i"):
        with pytest.raises(PjsReferenceError):
            parse_lab(bad)


def test_convert_corpus_reports_rejected_songs_with_reasons(tmp_path):
    good, bad = tmp_path / "pjs001", tmp_path / "pjs002"
    for folder in (good, bad):
        folder.mkdir()
    (good / "pjs001.musicxml").write_text(XML, encoding="utf-8")
    (good / "pjs001.lab").write_text(LAB, encoding="utf-8")
    (bad / "pjs002.musicxml").write_text(
        "<score><lyric><text>ま</text></lyric></score>", encoding="utf-8"
    )
    (bad / "pjs002.lab").write_text("0 1000000 k\n1000000 2000000 a", encoding="utf-8")
    accepted, rejected = convert_corpus(tmp_path)
    assert list(accepted) == ["pjs001"] and accepted["pjs001"]["text"] == "まとーみょかっ"
    assert list(rejected) == ["pjs002"] and "match" in rejected["pjs002"]


def test_lyrics_without_text_and_other_lyric_tags_are_not_syllables():
    xml = (
        "<score><lyric-font/><note><lyric><text>ま</text></lyric></note>"
        "<note><lyric><extend/></lyric></note><note><lyric><text>か</text></lyric></note></score>"
    )
    assert parse_syllables(xml) == ["ま", "か"]
    with pytest.raises(PjsReferenceError):
        parse_syllables("<not xml")


def test_foreign_palatal_combinations_use_the_palatal_consonant():
    assert split_syllable("きぇ").consonants == ("ky",)
    assert split_syllable("しぇ").consonants == ("sh",)
