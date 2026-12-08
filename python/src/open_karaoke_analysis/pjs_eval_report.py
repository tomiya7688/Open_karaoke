"""
#42 PJS評価の結果JSON（pjs_alignment_evalの出力）を、報告用のMarkdown表にする。

測定はしない。既に出した結果JSONを読んで表にするだけなので、モデルや音源が無くても動く。
表の値は測定の要約（中央値・p95・100 ms以内の割合）であり、精度の保証ではない。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def _ms(value: dict) -> str:
    """
    {
      責務: [_ms: 誤差の要約を「中央値 / p95 / 100 ms以内」の文字列にする]
      処理: [1: 件数が0なら「なし」を返す, 2: 中央値・p95・100 ms以内の割合を整形する]
      引数: [value: pjs_alignment_evalの_summaryの出力（n, median_ms, p95_ms, within_100ms）]
      戻り値: [表示用の文字列]
      副作用: [なし]
      エラー: [キーが無い場合はKeyError]
    }
    """
    if not value.get("n"):
        return "なし"
    return f"{value['median_ms']} / {value['p95_ms']} ms / {value['within_100ms']:.1%}"


def summary_row(label: str, result: dict) -> str:
    """
    {
      責務: [summary_row: 1条件の結果を表の1行にする]
      処理: [1: 整列行数と曲数を読む, 2: 開始・終了の要約を整形する, 3: Markdownの行にする]
      引数: [label: 条件名, result: pjs_alignment_evalの出力]
      戻り値: [Markdownの表の1行]
      副作用: [なし]
      エラー: [summaryのキーが無い場合はKeyError]
    }
    """
    summary = result["summary"]
    scored = summary["songs"] - summary["failed"]
    return (
        f"| {label} | {summary['lines_aligned']}/{scored} "
        f"| {_ms(summary['start'])} | {_ms(summary['end'])} |"
    )


def build_table(results: list[tuple[str, dict]]) -> str:
    """
    {
      責務: [build_table: 条件ごとの結果を1つのMarkdown表にする]
      処理: [1: 見出し行を付ける, 2: 条件ごとに行を足す]
      引数: [results: (条件名, 結果JSONの辞書)の列]
      戻り値: [改行で区切ったMarkdownの表]
      副作用: [なし]
      エラー: [結果の形が違う場合はKeyError]
    }
    """
    lines = [
        "| 条件 | 行の整列 | 開始 中央値 / p95 / 100 ms以内 | 終了 中央値 / p95 / 100 ms以内 |",
        "|---|---|---|---|",
    ]
    lines.extend(summary_row(label, result) for label, result in results)
    return "\n".join(lines)


def _parse_pair(item: str) -> tuple[str, Path]:
    """
    {
      責務: [_parse_pair: 「条件名=結果JSON」の1組を分ける]
      処理: [1: 最初の=で分ける, 2: 条件名と経路が空でないか確かめる]
      引数: [item: 「条件名=パス」の文字列]
      戻り値: [(条件名, 結果JSONのパス)]
      副作用: [なし]
      エラー: [=が無い、または空の場合はargparse.ArgumentTypeError]
    }
    """
    label, sep, path = item.partition("=")
    if not sep or not label or not path:
        raise argparse.ArgumentTypeError(f"「条件名=結果JSON」で指定してください: {item}")
    return label, Path(path)


def main(argv: list[str] | None = None) -> int:
    """
    {
      責務: [main: 指定した結果JSONを読み、報告用の表を標準出力へ書く]
      処理: [1: 引数を読む, 2: 各JSONを読んで表にする, 3: 表を書く]
      引数: [argv: コマンド引数（省略時はsys.argv）。「条件名=結果JSON」を1つ以上]
      戻り値: [終了コード（0）]
      副作用: [標準出力へ表を書く。ファイルは読むだけ]
      エラー: [不正な引数はargparseが終了する。読めないJSONは例外のまま報告する]
    }
    """
    parser = argparse.ArgumentParser(description="PJS評価の結果JSONを報告用の表にする")
    parser.add_argument("results", nargs="+", type=_parse_pair, help="条件名=結果JSON")
    arguments = parser.parse_args(argv)
    results = [
        (label, json.loads(path.read_text(encoding="utf-8"))) for label, path in arguments.results
    ]
    sys.stdout.write(build_table(results) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
