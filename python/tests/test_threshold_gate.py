import pytest

from open_karaoke_analysis.threshold_gate import evaluate_thresholds


def test_passes_when_all_metrics_within_thresholds():
    out = evaluate_thresholds(
        {"cer": 0.1, "score": 0.9},
        {"cer": {"max": 0.2}, "score": {"min": 0.8}},
    )
    assert out == {"format_version": 1, "passed": True, "failing": [], "unverified": []}


def test_boundary_values_pass():
    out = evaluate_thresholds(
        {"cer": 0.2, "score": 0.8}, {"cer": {"max": 0.2}, "score": {"min": 0.8}}
    )
    assert out["passed"] is True


def test_reports_failing_metrics_sorted():
    out = evaluate_thresholds(
        {"b": 3, "a": 0.0},
        {"b": {"max": 2}, "a": {"min": 0.5}},
    )
    assert out["passed"] is False
    assert out["failing"] == ["a", "b"]
    assert out["unverified"] == []


def test_missing_or_non_numeric_metric_is_unverified():
    out = evaluate_thresholds(
        {"cer": "0.1", "wer": True},
        {"cer": {"max": 0.2}, "wer": {"max": 0.2}, "score": {"min": 0.1}},
    )
    assert out["passed"] is False
    assert out["failing"] == []
    assert out["unverified"] == ["cer", "score", "wer"]


def test_nan_and_inf_metric_is_unverified():
    out = evaluate_thresholds(
        {"cer": float("nan"), "wer": float("inf")}, {"cer": {"max": 1}, "wer": {"max": 1}}
    )
    assert out["unverified"] == ["cer", "wer"]
    assert out["passed"] is False


def test_extra_metrics_in_result_are_ignored():
    out = evaluate_thresholds({"cer": 0.1, "other": 99}, {"cer": {"max": 0.2}})
    assert out["passed"] is True


@pytest.mark.parametrize(
    "thresholds",
    [
        {},
        {"cer": {}},
        {"cer": {"max": 0.1, "min": 0.0}},
        {"cer": {"upper": 0.1}},
        {"cer": {"max": float("nan")}},
        {"cer": {"max": True}},
        {"cer": {"max": "0.1"}},
        {"cer": 0.1},
    ],
)
def test_invalid_thresholds_raise(thresholds):
    with pytest.raises(ValueError):
        evaluate_thresholds({"cer": 0.1}, thresholds)


def test_non_dict_inputs_raise():
    with pytest.raises(ValueError):
        evaluate_thresholds([0.1], {"cer": {"max": 0.2}})
    with pytest.raises(ValueError):
        evaluate_thresholds({"cer": 0.1}, [("cer", {"max": 0.2})])
