"""#108.4 RepairExecutorの契約テスト(注入した偽runnerのみ。実モデル・実精度は含まない)。"""

import json

import pytest

from open_karaoke_analysis.adapters import AnalysisCancelled
from open_karaoke_analysis.contracts import ServiceError
from open_karaoke_analysis.quality_report import (
    CalibrationState,
    LyricSegmentSignal,
    QualityFlag,
    QualityOptions,
    QualityReportError,
    assess_signals,
    build_quality_report,
    report_from_json,
    report_to_json,
)
from open_karaoke_analysis.repair_executor import WindowMap, execute_plan, finalize_report
from open_karaoke_analysis.repair_planner import RepairBudget, plan_repairs

RATE = 48_000
DURATION = 60 * RATE


def make_report(*spans):
    """
    {
      責務: [make_report: 歌詞の反復flagを持つ品質レポートを組む]
      引数: [spans: (start, end)の一覧]
      戻り値: [QualityReport]
    }
    """
    options = QualityOptions()
    flags = assess_signals(
        options, lyrics=tuple(LyricSegmentSignal(s, e, 0.9, 0.0) for s, e in spans)
    )
    return build_quality_report(
        options=options, assessor_version="1", inputs=(), stage_models={}, flags=flags
    )


def planned(report, **budget):
    """
    {
      責務: [planned: 既定の予算で計画を作る]
      引数: [report: 元レポート, budget: 予算の上書き]
      戻り値: [RepairPlan]
    }
    """
    return plan_repairs(report, RepairBudget(context_samples=RATE, **budget), DURATION)


def residual(start, end):
    """
    {
      責務: [residual: 再評価後も残る診断flagを作る]
      引数: [start/end: 区間]
      戻り値: [QualityFlag]
    }
    """
    return QualityFlag(
        "whisper_repeat", "lyrics", start, end, "repeat_ratio",
        CalibrationState.DIAGNOSTIC, None, 0.9, 0.9, 0.5,
    )  # fmt: skip


def test_resolved_window_drops_its_flags_and_records_the_repair_attempt():
    report = make_report((10 * RATE, 12 * RATE), (40 * RATE, 41 * RATE))
    plan = planned(report)
    calls = []

    def runner(window, mapping):
        calls.append(mapping.song_start)
        return ()

    result = execute_plan(report, plan, runner)
    assert len(calls) == 2 and not result.flags
    assert result.attempt.kind == "repair" and result.attempt.pass_index == 1
    assert result.attempt.parent_report_sha256 == plan.input_fingerprint
    assert {o.status for o in result.outcomes} == {"resolved"}


def test_parent_hash_is_the_parent_reports_own_sha256_and_mismatch_is_rejected():
    report = make_report((10 * RATE, 12 * RATE))
    plan = planned(report)
    result = execute_plan(report, plan, lambda w, m: ())
    assert json.loads(report_to_json(report))["report_sha256"] == report.sha256()
    assert result.attempt.parent_report_sha256 == report.sha256()
    other = make_report((20 * RATE, 22 * RATE))
    with pytest.raises(QualityReportError):
        execute_plan(other, plan, lambda w, m: ())


def test_finalized_report_round_trips_with_repair_provenance():
    report = make_report((10 * RATE, 12 * RATE))
    result = execute_plan(report, planned(report), lambda w, m: ())
    final = finalize_report(report, result)
    assert final.attempt.kind == "repair" and final.playability == "playable"
    assert report_from_json(report_to_json(final)) == final


def test_unresolved_window_is_retried_within_the_attempt_budget():
    report = make_report((10 * RATE, 12 * RATE))
    seen = []

    def runner(window, mapping):
        seen.append(1)
        return (residual(10 * RATE, 12 * RATE),)

    result = execute_plan(report, planned(report, max_attempts=2), runner)
    assert len(seen) == 2 and result.attempt.pass_index == 2
    assert result.outcomes[0].status == "unresolved" and len(result.flags) == 1


def test_failing_window_keeps_original_flags_and_does_not_stop_others():
    report = make_report((10 * RATE, 12 * RATE), (40 * RATE, 41 * RATE))

    def runner(window, mapping):
        if window.start_sample == 10 * RATE:
            raise ServiceError("model_failed", "boom")
        return ()

    result = execute_plan(report, planned(report), runner)
    assert [o.status for o in result.outcomes] == ["failed", "resolved"]
    assert [(f.start_sample, f.end_sample) for f in result.flags] == [(10 * RATE, 12 * RATE)]


def test_result_outside_the_window_is_rejected():
    report = make_report((10 * RATE, 12 * RATE))
    result = execute_plan(report, planned(report), lambda w, m: (residual(0, 100),))
    assert result.outcomes[0].status == "rejected"
    assert [(f.start_sample, f.end_sample) for f in result.flags] == [(10 * RATE, 12 * RATE)]


def test_non_actionable_plan_runs_nothing():
    report = make_report()
    result = execute_plan(report, planned(report), lambda w, m: pytest.fail("must not run"))
    assert result.attempt is None and finalize_report(report, result) is report


def test_cancellation_aborts_without_a_partial_result():
    report = make_report((10 * RATE, 12 * RATE), (40 * RATE, 41 * RATE))
    count = {"n": 0}

    def cancelled():
        count["n"] += 1
        return count["n"] > 1

    with pytest.raises(AnalysisCancelled):
        execute_plan(report, planned(report), lambda w, m: (), cancelled)


def test_window_map_converts_and_rejects_out_of_range():
    report = make_report((10 * RATE, 12 * RATE))
    mapping = WindowMap.of(planned(report).windows[0])
    assert mapping.song_start == 9 * RATE and mapping.length == 4 * RATE
    assert mapping.to_song(RATE) == 10 * RATE and mapping.to_local(10 * RATE) == RATE
    with pytest.raises(QualityReportError):
        mapping.to_song(mapping.length + 1)
    with pytest.raises(QualityReportError):
        mapping.to_local(0)


def test_time_budget_stops_before_the_next_window_and_keeps_its_flags():
    report = make_report((10 * RATE, 12 * RATE), (40 * RATE, 41 * RATE))
    plan = planned(report)
    assert len(plan.windows) == 2
    now = [0.0]
    calls = []

    def runner(window, mapping):
        calls.append(mapping.song_start)
        now[0] += 2.0
        return ()

    result = execute_plan(report, plan, runner, max_seconds=1.0, clock=lambda: now[0])
    assert len(calls) == 1
    assert [o.status for o in result.outcomes] == ["resolved", "timed_out"]
    assert [f.start_sample for f in result.flags] == [40 * RATE]
    assert result.attempt.pass_index == 1


def test_time_budget_does_not_count_a_pass_that_ran_no_window():
    report = make_report((10 * RATE, 12 * RATE))
    plan = planned(report, max_attempts=2)
    now = [0.0]

    def runner(window, mapping):
        now[0] += 5.0
        return (residual(10 * RATE, 12 * RATE),)

    result = execute_plan(report, plan, runner, max_seconds=1.0, clock=lambda: now[0])
    assert result.outcomes[0].status == "timed_out" and result.outcomes[0].passes == 1
    assert result.attempt.pass_index == 1


@pytest.mark.parametrize("bad", [0, -1.0, float("nan"), float("inf"), True, "1"])
def test_time_budget_must_be_a_positive_finite_number(bad):
    report = make_report((10 * RATE, 12 * RATE))
    with pytest.raises(QualityReportError):
        execute_plan(report, planned(report), lambda w, m: (), max_seconds=bad)


def test_without_a_time_budget_the_clock_is_never_read():
    report = make_report((10 * RATE, 12 * RATE), (40 * RATE, 41 * RATE))

    def clock():
        raise AssertionError("clock must not be read without max_seconds")

    result = execute_plan(report, planned(report), lambda w, m: (), clock=clock)
    assert {o.status for o in result.outcomes} == {"resolved"}
