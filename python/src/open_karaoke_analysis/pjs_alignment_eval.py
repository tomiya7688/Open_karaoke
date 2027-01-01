"""
#42 PJS参照で、実モデルの歌詞整列(`AlignmentAdapter`)の時刻誤差を測る手動ツール。

CIでは実行しない(モデル取得と実コーパスが要る)。歌声はGit管理外のdatasets/に置く。
各曲の仮名の歌詞を1行として整列し、音節ごとの開始・終了の差(ms)を集計する。精度の保証ではなく、条件つきの測定値。
"""

from __future__ import annotations

import argparse
import json
import statistics
import tempfile
from pathlib import Path
from threading import Event


def _quantile(values: list[float], p: float) -> float:
    """
    {
      責務: [_quantile: 昇順に並べた値のp分位(最近傍)を返す]
      処理: [1: 位置を丸めて取り出す]
      引数: [values: 昇順の値, p: 0〜1]
      戻り値: [分位値]
    }
    """
    return values[int((len(values) - 1) * p)]


def _position(units: list[dict], index: int) -> str:
    """
    {
      責務: [_position: 文字の終了の位置を、行末・休符の前・次へ続くの3つに分ける]
      処理: [1: 最後の文字なら行末, 2: 次との間が0より大きければ休符の前, 3: それ以外は続く]
      引数: [units: 参照の音節列, index: 対象の音節の位置]
      戻り値: ["line_end" / "before_rest" / "linked"]
      副作用: [なし]
      エラー: [なし（範囲外の値は行末として扱う）]
    }
    """
    if index + 1 >= len(units):
        return "line_end"
    gap = units[index + 1]["start_sample"] - units[index]["end_sample"]
    return "before_rest" if gap > 0 else "linked"


def _summary(errors: list[float]) -> dict:
    """
    {
      責務: [_summary: 絶対誤差(ms)の件数・中央値・平均・p90・p95・閾値内割合を集計する]
      処理: [1: 絶対値を昇順に並べる, 2: 統計を求める]
      引数: [errors: 符号つき誤差(ms)]
      戻り値: [集計dict。空なら件数0のみ]
    }
    """
    values = sorted(abs(x) for x in errors)
    if not values:
        return {"n": 0}
    return {
        "n": len(values),
        "median_ms": round(statistics.median(values)),
        "mean_ms": round(statistics.fmean(values)),
        "p90_ms": round(_quantile(values, 0.9)),
        "p95_ms": round(_quantile(values, 0.95)),
        "within_100ms": round(sum(x <= 100 for x in values) / len(values), 3),
        "within_300ms": round(sum(x <= 300 for x in values) / len(values), 3),
    }


SCORE_BINS = ((0.0, 0.01), (0.01, 0.05), (0.05, 0.2), (0.2, 0.5), (0.5, 1.0000001))


def _by_score(rows: list[tuple[float, float]]) -> list[dict]:
    """
    {
      責務: [_by_score: 音節の最小文字scoreごとに、開始誤差100 ms/300 ms以内の割合を集計する]
      処理: [1: scoreの区間ごとに該当音節を集める, 2: 件数と割合・中央値を求める]
      引数: [rows: (音節の最小文字score, 開始誤差ms)のlist]
      戻り値: [区間ごとの集計のlist(件数0の区間も残す)]
    }
    """
    table = []
    for low, high in SCORE_BINS:
        errors = [abs(e) for score, e in rows if low <= score < high]
        entry = {"score_from": low, "score_to": min(high, 1.0), "n": len(errors)}
        if errors:
            entry.update(
                median_ms=round(statistics.median(errors)),
                within_100ms=round(sum(x <= 100 for x in errors) / len(errors), 3),
                within_300ms=round(sum(x <= 300 for x in errors) / len(errors), 3),
            )
        table.append(entry)
    return table


def _signed(errors: list[float]) -> dict:
    """
    {
      責務: [_signed: 符号つき誤差(ms)の偏りを示す。正は参照より遅い、負は早い]
      処理: [1: 中央値と平均, 2: 負(早い)の割合, 3: 分位点を求める]
      引数: [errors: 符号つき誤差(ms)]
      戻り値: [集計dict。空なら件数0のみ]
    }
    """
    if not errors:
        return {"n": 0}
    values = sorted(errors)
    return {
        "n": len(values),
        "median_ms": round(statistics.median(values)),
        "mean_ms": round(statistics.fmean(values)),
        "p10_ms": round(_quantile(values, 0.1)),
        "p90_ms": round(_quantile(values, 0.9)),
        "share_early": round(sum(x < 0 for x in values) / len(values), 3),
    }


def evaluate(
    corpus: Path,
    reference: dict,
    work: Path,
    substitute: dict[str, str] | None = None,
    product_substitution: bool = False,
    onset_timing: bool = False,
    accompaniment_db: float | None = None,
    segment_tail_ms: float | None = None,
    trim_silent_tail: bool = False,
) -> dict:
    """
    {
      責務: [evaluate: 各曲を実モデルで整列し、参照との開始・終了の差を集計する]
      処理: [
        1: 曲の歌声をfloat32 WAVへ書き、仮名の歌詞を1区間として整列する,
        2: 整列の観測区間(低scoreの文字も含む)を音節へ集め、参照区間との差を測る,
        3: 失敗した曲は理由を残し、全体を集計する
      ]
      引数: [
        corpus: PJS展開先, reference: pjs_referenceの出力のsongs, work: モデル置き場兼作業場所,
        substitute: 語彙外の仮名を1文字ずつ置き換える対応(測定用。省略時は置換しない),
        product_substitution: 製品の`substitute_unsupported`(同音の別表記への置換)を有効にするか,
        onset_timing: 製品の`onset_timing`を有効にし、公開された文字の時刻(start/end)で測るか,
        accompaniment_db: 指定すると、自作の伴奏を歌声対伴奏の比(dB)で混ぜて整列する(分離なし),
        segment_tail_ms: 区間の終わりを参照の最後の音節の後ろ何msにするか(省略時は曲全体),
        trim_silent_tail: 製品の`trim_silent_tail`(根拠の無い末尾フレームの除外)を有効にするか
      ]
      戻り値: [曲ごとの結果と全体の集計]
      副作用: [workへ一時ファイルを書く。モデルが無ければ取得を試みる]
      エラー: [なし(曲ごとの失敗は結果へ記録)]
    }
    """
    import soundfile as sf

    from .adapters import AnalysisContext
    from .alignment import AlignmentAdapter
    from .contracts import ServiceError

    adapter = AlignmentAdapter()
    songs, starts, ends, scored_rows, end_rows = {}, [], [], [], []
    next_start_errors: list[float] = []
    # 終了誤差を文字の位置（行末・休符の前・続く）で分けて集める。
    end_by_position: dict[str, list[float]] = {"line_end": [], "before_rest": [], "linked": []}
    for name in sorted(reference):
        audio, rate = sf.read(corpus / name / f"{name}_song.wav", dtype="float32")
        if accompaniment_db is not None:
            from .pjs_accompaniment import mix, synthesize

            accompaniment = synthesize(corpus / name / f"{name}.mid", len(audio), rate)
            audio = mix(audio, accompaniment, accompaniment_db)
        sf.write(work / "vocals.wav", audio, rate, subtype="FLOAT")
        units, text = reference[name]["units"], reference[name]["text"]
        # 置換は1文字対1文字なので、音節の文字位置は変わらない。
        text = "".join((substitute or {}).get(c, c) for c in text)
        segment = {
            "id": "line-1", "text": text, "start_sample": 0,
            # 既定は曲全体。指定時は最後の音節の終わりから指定ms後で区切る（行末の測定用）。
            "end_sample": (
                len(audio) if segment_tail_ms is None
                else min(len(audio), units[-1]["end_sample"] + int(segment_tail_ms * 48))
            ),
            "text_confidence": None, "timing_confidence": None, "source": "pjs",
        }  # fmt: skip
        document = {"format_version": 1, "analysis_version": 1, "segments": [segment]}
        (work / "lyrics.json").write_text(
            json.dumps(document, ensure_ascii=False), encoding="utf-8"
        )
        context = AnalysisContext(
            work, f"out/{name}", work / "vocals.wav", Event(), lambda *_: None
        )
        try:
            written = adapter.analyze(
                context,
                adapter.validate_options(
                    {
                        "lyrics_artifact": "lyrics.json",
                        **({"substitute_unsupported": True} if product_substitution else {}),
                        **({"onset_timing": True} if onset_timing else {}),
                        **({"trim_silent_tail": True} if trim_silent_tail else {}),
                    }
                ),
            )
        except ServiceError as error:
            songs[name] = {"error": error.detail.code}
            continue
        line = json.loads((work / written[1]).read_text(encoding="utf-8"))["lines"][0]
        offsets = [sum(len(u["text"]) for u in units[:i]) for i in range(len(units))]
        spans: dict[int, tuple[int, int]] = {}
        scores: dict[int, float] = {}
        for char in line["characters"]:
            span = char.get("observed_span")
            if onset_timing and char.get("start_sample") is not None:
                # 公開された(採用された)時刻で測る。終了は次の出だしまで延びている。
                span = {"start_sample": char["start_sample"], "end_sample": char["end_sample"]}
            if span is None:
                continue
            index = max(i for i, o in enumerate(offsets) if char["char_start"] >= o)
            a, b = spans.get(index, (span["start_sample"], span["end_sample"]))
            spans[index] = (min(a, span["start_sample"]), max(b, span["end_sample"]))
            if char.get("score") is not None:
                scores[index] = min(scores.get(index, 1.0), char["score"])
        for index, (_, _b) in spans.items():
            # 参照上で直後の音節と隙間なく続く音節は、「終了=次の音節の開始」で比べる。
            following = spans.get(index + 1)
            gap = (
                units[index + 1]["start_sample"] - units[index]["end_sample"]
                if index + 1 < len(units)
                else None
            )
            if following is not None and gap is not None and 0 <= gap <= 960:
                next_start_errors.append((following[0] - units[index]["end_sample"]) / 48)
        # 曲ごとの診断用: 行末の終了誤差(ms)の一覧と、最後の音節から曲末までの長さ(ms)。
        song_line_end_ms: list[float] = []
        for index, (a, b) in spans.items():
            starts.append((a - units[index]["start_sample"]) / 48)
            ends.append((b - units[index]["end_sample"]) / 48)
            end_by_position[_position(units, index)].append(ends[-1])
            if _position(units, index) == "line_end":
                song_line_end_ms.append(round(ends[-1], 1))
            if index in scores:
                scored_rows.append((scores[index], starts[-1]))
                end_rows.append((scores[index], ends[-1]))
        song_starts = [(a - units[i]["start_sample"]) / 48 for i, (a, _b) in spans.items()]
        song_scores = [c["score"] for c in line["characters"] if c.get("score") is not None]
        songs[name] = {
            # 品質レポートの信号になりうる値(曲ごとのずれと、文字の点数の平均・閾値以上の割合)。
            "start_median_abs_ms": (
                statistics.median(abs(v) for v in song_starts) if song_starts else None
            ),
            "mean_score": statistics.fmean(song_scores) if song_scores else None,
            "share_score_ge_0_05": (
                sum(v >= 0.05 for v in song_scores) / len(song_scores) if song_scores else None
            ),
            "status": line["status"],
            "flags": line["flags"],
            "chars": len(line["characters"]),
            "aligned_chars": sum(c["status"] == "aligned" for c in line["characters"]),
            # 行末の終了誤差(ms)と、最後の音節から曲末までの長さ(ms)。
            # 行末誤差の原因を曲ごとに調べる用。
            "line_end_end_ms": song_line_end_ms,
            "tail_ms": round((len(audio) - units[-1]["end_sample"]) / 48, 1),
        }
    scored = [s for s in songs.values() if "chars" in s]
    return {
        "songs": songs,
        "summary": {
            "songs": len(songs),
            "failed": sum("error" in s for s in songs.values()),
            "lines_aligned": sum(s["status"] == "aligned" for s in scored),
            "aligned_chars": sum(s["aligned_chars"] for s in scored),
            "total_chars": sum(s["chars"] for s in scored),
            "start": _summary(starts),
            "start_signed": _signed(starts),
            "end_signed": _signed(ends),
            "end_by_position": {k: _summary(v) for k, v in end_by_position.items()},
            "end_as_next_start": _summary(next_start_errors),
            "end_as_next_start_signed": _signed(next_start_errors),
            "end": _summary(ends),
            "start_error_by_min_char_score": _by_score(scored_rows),
            "end_error_by_min_char_score": _by_score(end_rows),
        },
    }


def _missing_dependencies(accompaniment: bool) -> list[str]:
    """
    {
      責務: [評価に必要な任意パッケージのうち、入っていないものの名前を返す]
      処理: [1: 整列用(torch, transformers)を確認, 2: 伴奏を使う時だけmidoを確認]
      引数: [accompaniment: 伴奏の合成と混合を使うかどうか]
      戻り値: [見つからなかったパッケージ名の一覧（空なら全部ある）]
      副作用: [なし]
      補足: [import はせず find_spec で確認するので、重いモデルは読み込まない]
    }
    """
    import importlib.util

    required = ["torch", "transformers"]
    if accompaniment:
        required.append("mido")
    return [name for name in required if importlib.util.find_spec(name) is None]


def main(argv: list[str] | None = None) -> int:
    """
    {
      責務: [main: PJS参照を実モデルで評価し、集計と曲ごとの結果をJSONへ書く]
      処理: [1: 引数を読む, 2: 参照を読む, 3: 評価する, 4: JSONを書き集計を表示する]
      引数: [
        argv: corpus(展開先), reference(pjs_referenceの出力), output,
        --work(作業場所), --substitute(語彙外の仮名の置換),
        --product-substitution(製品の同音置換を有効にする),
        --trim-silent-tail(根拠の無い末尾フレームを除く)
      ]
      戻り値: [終了コード(0)]
      副作用: [出力JSONとworkへの書込み、モデル取得]
    }
    """
    parser = argparse.ArgumentParser(description="PJS参照で歌詞整列の時刻誤差を測る")
    parser.add_argument("corpus", type=Path)
    parser.add_argument("reference", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--work", type=Path, default=None)
    parser.add_argument(
        "--onset-timing", action="store_true", help="製品の onset_timing を使い、公開時刻で測る"
    )
    parser.add_argument(
        "--accompaniment-db",
        type=float,
        default=None,
        help="自作の伴奏を歌声対伴奏の比(dB)で混ぜる",
    )
    parser.add_argument(
        "--product-substitution", action="store_true", help="製品の substitute_unsupported を使う"
    )
    parser.add_argument(
        "--substitute", default="", help="語彙外の仮名の置換。例: ぃ=い,ぇ=え,ぉ=お,ぷ=ぶ"
    )
    parser.add_argument(
        "--segment-tail-ms",
        type=float,
        default=None,
        help="区間の終わりを参照の最後の音節の後ろ何msにするか（省略時は曲全体）",
    )
    parser.add_argument(
        "--trim-silent-tail", action="store_true", help="製品の trim_silent_tail を使う"
    )
    arguments = parser.parse_args(argv)
    substitute: dict[str, str] = {}
    for item in filter(None, arguments.substitute.split(",")):
        source, _, target = item.partition("=")
        if len(source) != 1 or len(target) != 1:
            parser.error(f"--substitute は「1文字=1文字」をカンマ区切りで指定してください: {item}")
        substitute[source] = target
    missing = _missing_dependencies(accompaniment=arguments.accompaniment_db is not None)
    if missing:
        # 依存が無いまま全曲を回すと全曲が dependency_missing になるため、最初に止める。
        parser.error(
            "評価に必要なパッケージがありません: "
            + ", ".join(missing)
            + '。pip install -e "./python[dev,eval,alignment]" を実行してください'
        )
    reference = json.loads(arguments.reference.read_text(encoding="utf-8"))["songs"]
    work = arguments.work or Path(tempfile.mkdtemp(prefix="pjs-eval-"))
    work.mkdir(parents=True, exist_ok=True)
    result = evaluate(
        arguments.corpus,
        reference,
        work,
        substitute or None,
        arguments.product_substitution,
        arguments.onset_timing,
        arguments.accompaniment_db,
        arguments.segment_tail_ms,
        arguments.trim_silent_tail,
    )
    arguments.output.parent.mkdir(parents=True, exist_ok=True)
    arguments.output.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(result["summary"], ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
