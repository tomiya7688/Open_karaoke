"""#42 PJS整列評価の集計部の契約テスト(実モデルは使わない)。"""

from open_karaoke_analysis.pjs_alignment_eval import _quantile, _summary


def test_summary_uses_absolute_errors_and_threshold_shares():
    result = _summary([-50, 50, 200, -400])
    assert result["n"] == 4 and result["median_ms"] == 125
    assert result["within_100ms"] == 0.5 and result["within_300ms"] == 0.75
    assert _quantile([1, 2, 3, 4], 0.0) == 1 and _quantile([1, 2, 3, 4], 1.0) == 4


def test_empty_errors_do_not_divide_by_zero():
    assert _summary([]) == {"n": 0}
