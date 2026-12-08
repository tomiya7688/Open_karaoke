"""#42 PJS整列評価の集計部の契約テスト(実モデルは使わない)。"""

from open_karaoke_analysis.pjs_alignment_eval import _quantile, _summary


def test_summary_uses_absolute_errors_and_threshold_shares():
    result = _summary([-50, 50, 200, -400])
    assert result["n"] == 4 and result["median_ms"] == 125
    assert result["within_100ms"] == 0.5 and result["within_300ms"] == 0.75
    assert _quantile([1, 2, 3, 4], 0.0) == 1 and _quantile([1, 2, 3, 4], 1.0) == 4


def test_empty_errors_do_not_divide_by_zero():
    assert _summary([]) == {"n": 0}


def test_score_bins_split_errors_by_the_syllable_minimum_score():
    from open_karaoke_analysis.pjs_alignment_eval import _by_score

    table = _by_score([(0.001, 400), (0.02, 50), (0.9, -20), (1.0, 10)])
    assert [row["n"] for row in table] == [1, 1, 0, 0, 2]
    assert table[0]["within_300ms"] == 0.0 and table[4]["within_100ms"] == 1.0
    assert "median_ms" not in table[2]


def test_signed_summary_shows_which_direction_the_error_leans():
    from open_karaoke_analysis.pjs_alignment_eval import _signed

    result = _signed([-200, -100, 50])
    assert result["share_early"] == 0.667 and result["median_ms"] == -100
    assert _signed([]) == {"n": 0}


def test_position_splits_line_end_before_gap_and_linked() -> None:
    """
    {
      責務: [test_position_splits_line_end_before_gap_and_linked: 終了の位置の3分類を確かめる]
      処理: [1: 間の無い2音節・間のある2音節・最後の音節を作る, 2: 各分類になることを見る]
    }
    """
    from open_karaoke_analysis.pjs_alignment_eval import _position

    units = [
        {"start_sample": 0, "end_sample": 100},
        {"start_sample": 100, "end_sample": 200},
        {"start_sample": 300, "end_sample": 400},
    ]
    assert _position(units, 0) == "linked"
    assert _position(units, 1) == "before_rest"
    assert _position(units, 2) == "line_end"


def test_missing_dependencies_are_named_before_a_long_run(monkeypatch) -> None:
    """依存が無い時は名前を返し、伴奏を使う時だけ mido を要求する。"""
    import importlib.util

    from open_karaoke_analysis.pjs_alignment_eval import _missing_dependencies

    present = {"torch", "transformers", "mido"}
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name: object() if name in present else None,
    )
    assert _missing_dependencies(accompaniment=False) == []
    assert _missing_dependencies(accompaniment=True) == []
    present.discard("mido")
    assert _missing_dependencies(accompaniment=False) == []
    assert _missing_dependencies(accompaniment=True) == ["mido"]
    present.discard("torch")
    assert _missing_dependencies(accompaniment=False) == ["torch"]
