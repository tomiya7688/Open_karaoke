"""
#42 PJSコーパスの音素ラベル(.lab)と楽譜(.musicxml)から、音節単位の時刻参照を作る。

歌声データ自体は扱わない(リポジトリへ含めない)。ここは「仮名の音節 ↔ 音素区間」の対応だけを決める。
対応が一意に取れない曲は黙って近似せず、理由付きで拒否する(参照が誤っていると評価が無意味になるため)。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree

RATE = 48_000
SMALL_KANA = "ゃゅょぁぃぅぇぉ"
LONG_MARKS = "ーｰ－"
VOWELS = "aiueo"

# 仮名1文字 → (子音の音素列, 母音)。拗音・外来音は`_split_syllable`が合成する。
_PLAIN = {
    **{c: ("", v) for c, v in zip("あいうえお", VOWELS, strict=True)},
    **{c: ("k", v) for c, v in zip("かきくけこ", VOWELS, strict=True)},
    **{c: ("g", v) for c, v in zip("がぎぐげご", VOWELS, strict=True)},
    **{c: ("s", v) for c, v in zip("さすせそ", "aueo", strict=True)},
    **{c: ("z", v) for c, v in zip("ざずぜぞ", "aueo", strict=True)},
    **{c: ("t", v) for c, v in zip("たてと", "aeo", strict=True)},
    **{c: ("d", v) for c, v in zip("だでど", "aeo", strict=True)},
    **{c: ("n", v) for c, v in zip("なにぬねの", VOWELS, strict=True)},
    **{c: ("h", v) for c, v in zip("はひへほ", "aieo", strict=True)},
    **{c: ("b", v) for c, v in zip("ばびぶべぼ", VOWELS, strict=True)},
    **{c: ("p", v) for c, v in zip("ぱぴぷぺぽ", VOWELS, strict=True)},
    **{c: ("m", v) for c, v in zip("まみむめも", VOWELS, strict=True)},
    **{c: ("y", v) for c, v in zip("やゆよ", "auo", strict=True)},
    **{c: ("r", v) for c, v in zip("らりるれろ", VOWELS, strict=True)},
    "わ": ("w", "a"),
    "を": ("", "o"),
    "し": ("sh", "i"),
    "ち": ("ch", "i"),
    "つ": ("ts", "u"),
    "ふ": ("f", "u"),
    "じ": ("j", "i"),
    "ぢ": ("j", "i"),
    "づ": ("z", "u"),
}
# 拗音(小書き仮名)の子音。きゃ→ky、しゃ→sh、ちゃ→ch、じゃ→j、にゃ→ny …
_PALATAL = {
    "き": "ky", "ぎ": "gy", "し": "sh", "じ": "j", "ち": "ch", "に": "ny",
    "ひ": "hy", "び": "by", "ぴ": "py", "み": "my", "り": "ry",
}  # fmt: skip
_SMALL_VOWEL = {c: v for c, v in zip("ゃゅょ", "auo", strict=True)}
_SMALL_VOWEL.update({c: v for c, v in zip("ぁぃぅぇぉ", VOWELS, strict=True)})
# 外来音の子音(ふぁ→f、てぃ→t、でぃ→d、うぃ→w、しぇ→sh …)は、直前の仮名の子音を引き継ぐ。


class PjsReferenceError(ValueError):
    """
    {
      責務: [PjsReferenceError: 楽譜とラベルの対応が一意に取れない曲。理由を文言に持つ]
      フィールド: [なし(文言のみ)]
    }
    """


@dataclass(frozen=True)
class Syllable:
    """
    {
      責務: [Syllable: 楽譜の1音節の期待音素。子音列・母音・長音の数・促音の有無]
      フィールド: [
        text: 楽譜の仮名, consonants: 子音の音素列, vowel: 母音(aiueo・N),
        extra_vowels: 長音記号の数, geminate: 末尾の促音
      ]
    }
    """

    text: str
    consonants: tuple[str, ...]
    vowel: str
    extra_vowels: int
    geminate: bool


@dataclass(frozen=True)
class Unit:
    """
    {
      責務: [Unit: 音節とその48 kHz sample区間]
      フィールド: [text: 仮名, start_sample/end_sample: 半開区間]
    }
    """

    text: str
    start_sample: int
    end_sample: int


def split_syllable(text: str) -> Syllable:
    """
    {
      責務: [split_syllable: 楽譜の音節(仮名・拗音・促音・長音)を期待音素へ分解する]
      処理: [1: 末尾の促音と長音記号を外す, 2: 基底の仮名と小書き仮名から子音・母音を決める]
      引数: [text: 楽譜の音節]
      戻り値: [Syllable]
      エラー: [PjsReferenceError: 未対応の仮名]
    }
    """
    body, extra = text, 0
    geminate = False
    while body and body[-1] in LONG_MARKS + "っ":
        if body[-1] == "っ":
            geminate = True
        else:
            extra += 1
        body = body[:-1]
    if body == "ん":
        return Syllable(text, (), "N", extra, geminate)
    if not body or body[0] not in _PLAIN:
        raise PjsReferenceError(f"unsupported syllable: {text}")
    consonant, vowel = _PLAIN[body[0]]
    if len(body) == 2 and body[1] in SMALL_KANA:
        small = _SMALL_VOWEL[body[1]]
        if body[1] in "ゃゅょ" or (body[1] == "ぇ" and body[0] in _PALATAL):
            consonant = _PALATAL.get(body[0]) or consonant
        elif body[0] == "う":
            consonant = "w"
        elif body[0] == "て":
            consonant = "t"
        elif body[0] == "で":
            consonant = "d"
        elif body[0] in "しちじ":
            consonant = _PLAIN[body[0]][0]
        vowel = small
    elif len(body) != 1:
        raise PjsReferenceError(f"unsupported syllable: {text}")
    return Syllable(text, (consonant,) if consonant else (), vowel, extra, geminate)


def parse_syllables(musicxml: str) -> list[str]:
    """
    {
      責務: [parse_syllables: musicxmlの歌詞(lyric/text)を出現順に取り出す]
      処理: [1: lyricのtext要素を順に集める]
      引数: [musicxml: musicxmlの本文]
      戻り値: [音節のlist]
    }
    """
    try:
        root = ElementTree.fromstring(musicxml.encode("utf-8"))
    except ElementTree.ParseError as error:
        raise PjsReferenceError("musicxml is not well-formed") from error
    # 歌詞要素(lyric)のtextだけを出現順に集める。text無し(延長のみ)のlyricは音節にしない。
    return [
        (node.text or "").strip() for lyric in root.iter("lyric") for node in lyric.findall("text")
    ]


def parse_lab(text: str) -> list[tuple[int, int, str]]:
    """
    {
      責務: [parse_lab: 音素ラベル(100 ns単位)を48 kHz sampleの区間へ変換する]
      処理: [1: 各行を読む, 2: 100 nsを48000で換算して四捨五入]
      引数: [text: .labの本文]
      戻り値: [(開始sample, 終了sample, 音素)のlist]
      エラー: [PjsReferenceError: 行の形・時刻の並びが不正]
    }
    """
    rows, previous = [], 0
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = line.split()
        if len(parts) != 3 or not (parts[0].isdigit() and parts[1].isdigit()):
            raise PjsReferenceError("malformed label line")
        start = round(int(parts[0]) * RATE / 10_000_000)
        end = round(int(parts[1]) * RATE / 10_000_000)
        if end <= start or start < previous:
            raise PjsReferenceError("label times must be increasing")
        rows.append((start, end, parts[2]))
        previous = end
    return rows


def align_units(syllables: list[str], labels: list[tuple[int, int, str]]) -> list[Unit]:
    """
    {
      責務: [align_units: 音節列と音素列を、全音素を過不足なく使う一意な対応にする]
      処理: [
        1: 無音(pau)を境界として除く,
        2: 音節ごとに「子音列→母音(長音は同じ母音の連続を許す)→促音」を消費する,
        3: 長音の取り方が複数ある時は後戻りして全体が一致するものを探す
      ]
      引数: [syllables: 楽譜の音節, labels: 音素ラベル]
      戻り値: [Unit(音節と区間)のlist]
      エラー: [PjsReferenceError: 一致する対応が無い、または複数あり曖昧]
    }
    """
    phones = [(s, e, p) for s, e, p in labels if p != "pau"]
    expected: list[Syllable] = []
    for text in syllables:
        if text and all(c in LONG_MARKS for c in text):
            # 単独の長音記号は、直前の音節の母音をもう一度延ばす音節として扱う。
            if not expected or expected[-1].vowel == "N":
                raise PjsReferenceError("a lone long mark needs a preceding vowel")
            expected.append(Syllable(text, (), expected[-1].vowel, len(text) - 1, False))
        else:
            expected.append(split_syllable(text))
    solutions: list[list[tuple[int, int]]] = []

    def walk(i: int, j: int, spans: list[tuple[int, int]]) -> None:
        """
        {
          責務: [walk: i番目の音節を音素j以降へ当てはめ、全音節が全音素を使い切る対応を集める]
          処理: [
            1: 子音列・母音・促音を順に照合,
            2: 長音の取り方を後戻りしながら試す,
            3: 末尾まで一致したら解に加える
          ]
          引数: [i: 音節の位置, j: 音素の位置, spans: ここまでの音節ごとの音素範囲]
          戻り値: []
          副作用: [外側のsolutionsへ解を追加する(2件見つかった時点で打ち切る)]
        }
        """
        if len(solutions) > 1:
            return
        if i == len(expected):
            if j == len(phones):
                solutions.append(spans)
            return
        syl = expected[i]
        k = j
        for consonant in syl.consonants:
            if k >= len(phones) or phones[k][2] != consonant:
                return
            k += 1
        if k >= len(phones) or phones[k][2] != syl.vowel:
            return
        k += 1
        run = 0
        while run <= syl.extra_vowels:
            end = k
            if syl.geminate:
                if end >= len(phones) or phones[end][2] != "cl":
                    run += 1
                    if k < len(phones) and phones[k][2] == syl.vowel:
                        k += 1
                        continue
                    return
                end += 1
            walk(i + 1, end, [*spans, (j, end)])
            if k < len(phones) and phones[k][2] == syl.vowel and run < syl.extra_vowels:
                k += 1
                run += 1
                continue
            break

    walk(0, 0, [])
    if not solutions:
        raise PjsReferenceError("syllables do not match the phoneme labels")
    if len(solutions) > 1:
        raise PjsReferenceError("ambiguous syllable-to-phoneme correspondence")
    return [
        Unit(text, phones[a][0], phones[b - 1][1])
        for text, (a, b) in zip(syllables, solutions[0], strict=True)
    ]


def convert_corpus(root: Path) -> tuple[dict, dict[str, str]]:
    """
    {
      責務: [convert_corpus: 展開済みPJSの各曲を音節参照へ変換し、取れない曲は理由付きで除外する]
      処理: [
        1: 曲ごとにmusicxmlと.labを読む,
        2: 一意に対応が取れた曲だけ区間を出す,
        3: 取れない曲は理由を記録
      ]
      引数: [root: PJSの展開先(pjsNNN/を含む)]
      戻り値: [(曲ID→{text: 仮名の歌詞, units: 音節の区間のlist}, 曲ID→除外理由)]
      副作用: [ファイル読取のみ]
      補足: [歌詞は楽譜の仮名(読み)で、漢字かな交じりの原文ではない]
    }
    """
    accepted: dict = {}
    rejected: dict[str, str] = {}
    for folder in sorted(p for p in root.glob("pjs*") if p.is_dir()):
        name = folder.name
        try:
            syllables = parse_syllables((folder / f"{name}.musicxml").read_text(encoding="utf-8"))
            labels = parse_lab((folder / f"{name}.lab").read_text(encoding="utf-8"))
            units = align_units(syllables, labels)
        except (PjsReferenceError, OSError, UnicodeError) as error:
            rejected[name] = str(error)
            continue
        accepted[name] = {
            "text": "".join(syllables),
            "units": [
                {"text": u.text, "start_sample": u.start_sample, "end_sample": u.end_sample}
                for u in units
            ],
        }
    return accepted, rejected


def main(argv: list[str] | None = None) -> int:
    """
    {
      責務: [main: 展開済みPJSから音節参照のJSONを書き、除外した曲を表示する]
      処理: [1: 引数を読む, 2: 変換する, 3: 参照JSONを書く, 4: 件数と除外理由だけ表示する]
      引数: [argv: コマンド引数(省略時はsys.argv)。入力ディレクトリと出力JSON]
      戻り値: [終了コード(変換できた曲が0件なら1。一部の除外は異常ではなく表示で知らせる)]
      副作用: [出力JSONの書込み(Git管理外のdatasets/へ置くこと)]
    }
    """
    import argparse
    import json
    import sys

    parser = argparse.ArgumentParser(description="PJSの音節参照を作る")
    parser.add_argument("corpus", type=Path)
    parser.add_argument("output", type=Path)
    arguments = parser.parse_args(argv)
    accepted, rejected = convert_corpus(arguments.corpus)
    if not accepted:
        print("変換できた曲がありません。入力ディレクトリを確認してください", file=sys.stderr)
        return 1
    arguments.output.parent.mkdir(parents=True, exist_ok=True)
    arguments.output.write_text(
        json.dumps({"version": 1, "songs": accepted}, ensure_ascii=False, indent=1),
        encoding="utf-8",
    )
    print(f"converted={len(accepted)} rejected={len(rejected)}")
    for name, reason in rejected.items():
        print(f"rejected {name}: {reason}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
