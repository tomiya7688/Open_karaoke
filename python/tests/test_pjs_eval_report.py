"""pjs_eval_reportの表示の検査（測定はしない。結果JSONの形だけを見る）。"""

import argparse
import json

import pytest

from open_karaoke_analysis.pjs_eval_report import build_table, main, summary_row


def _result(lines: int, songs: int, failed: int, start_n: int) -> dict:
    """
    {
      責務: [_result: pjs_alignment_evalの出力に似た最小の結果を作る]
      引数: [lines: 整列行数, songs: 曲数, failed: 失敗数, start_n: 開始誤差の件数]
      戻り値: [結果の辞書]
    }
    """
    summary = {
        "n": start_n,
        "median_ms": 34,
        "p95_ms": 232,
        "within_100ms": 0.882,
    }
    return {
        "summary": {
            "songs": songs,
            "failed": failed,
            "lines_aligned": lines,
            "start": summary,
            "end": {**summary, "median_ms": 37, "within_100ms": 0.823},
        }
    }


def test_summary_row_shows_aligned_lines_and_percentages() -> None:
    """
    {
      責務: [test_summary_row_shows_aligned_lines_and_percentages: 1行の列と割合の表記を確かめる]
      処理: [1: 97曲・失敗1の結果を1行にする, 2: 整列96/96と88.2%・82.3%が出ることを見る]
    }
    """
    row = summary_row("伴奏なし", _result(lines=96, songs=97, failed=1, start_n=3724))
    assert row == "| 伴奏なし | 96/96 | 34 / 232 ms / 88.2% | 37 / 232 ms / 82.3% |"


def test_empty_measurement_is_shown_as_none() -> None:
    """
    {
      責務: [test_empty_measurement_is_shown_as_none: 件数0の誤差を「なし」と表示すること]
      処理: [1: 全曲失敗の結果を1行にする, 2: 開始・終了がどちらも「なし」になることを見る]
    }
    """
    row = summary_row("全滅", _result(lines=0, songs=97, failed=97, start_n=0))
    assert row.endswith("| なし | なし |")


def test_build_table_has_header_and_one_row_per_condition() -> None:
    """
    {
      責務: [test_build_table_has_header_and_one_row_per_condition: 見出しと条件数の行を確かめる]
      処理: [1: 2条件の表を作る, 2: 見出し2行と条件数の行が出ることを見る]
    }
    """
    table = build_table(
        [("a", _result(96, 97, 1, 3724)), ("b", _result(96, 97, 1, 3724))]
    ).splitlines()
    assert table[0].startswith("| 条件 |")
    assert table[1] == "|---|---|---|---|"
    assert len(table) == 4


def test_main_reads_result_files_and_prints_table(
    tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    """
    {
      責務: [test_main_reads_result_files_and_prints_table: 結果JSONを読んで表を標準出力へ書くこと]
      処理: [1: 結果JSONを一時ファイルに書く, 2: 「条件=パス」で呼ぶ, 3: 標準出力の行を見る]
    }
    """
    path = tmp_path / "r.json"
    path.write_text(json.dumps(_result(96, 97, 1, 3724)), encoding="utf-8")
    assert main([f"伴奏なし={path}"]) == 0
    assert "| 伴奏なし | 96/96 |" in capsys.readouterr().out


def test_parse_pair_rejects_missing_label_or_path() -> None:
    """
    {
      責務: [test_parse_pair_rejects_missing_label_or_path: 「条件名=パス」でない引数を拒否すること]
      処理: [1: =が無い引数と空の条件名を渡す, 2: argparseの引数エラーになることを見る]
    }
    """
    with pytest.raises(SystemExit):
        main(["no-equals-sign"])
    with pytest.raises((argparse.ArgumentTypeError, SystemExit)):
        main(["=x.json"])
