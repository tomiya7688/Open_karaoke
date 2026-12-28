"""#108.3 RepairPlannerの契約テスト(合成flagのみ。精度は主張しない)。"""

import json
from dataclasses import replace

import pytest

from open_karaoke_analysis.quality_report import (
    AlignmentCoverageSignal,
    BoundarySignal,
    InputRef,
    IntegrityCheck,
    LyricSegmentSignal,
    ModelRef,
    QualityOptions,
    QualityReportError,
    assess_signals,
    build_quality_report,
)
from open_karaoke_analysis.repair_planner import RepairBudget, plan_repairs

RATE = 48_000
DURATION = 60 * RATE


def report_with(**signals):
    """
    {
      責務: [report_with: 合成信号からテスト用の品質レポートを組む]
      引数: [signals: assess_signalsへ渡す信号]
      戻り値: [QualityReport]
    }
    """
    options = QualityOptions()
    flags = assess_signals(options, **signals)
    return build_quality_report(
        options=options, assessor_version="1", inputs=(), stage_models={}, flags=flags
    )


def repeat(start, end):
    """
    {
      責務: [repeat: 反復が強い歌詞区間の信号を作る]
      引数: [start/end: 区間]
      戻り値: [LyricSegmentSignal]
    }
    """
    return LyricSegmentSignal(start, end, 0.9, 0.0)


def test_clean_report_has_no_repair():
    plan = plan_repairs(report_with(), RepairBudget(), DURATION)
    assert not plan.actionable
    assert plan.windows == () and plan.invalidated_stages == () and plan.skipped == ()


def test_lyrics_flag_repairs_lyrics_and_invalidates_downstream():
    plan = plan_repairs(
        report_with(lyrics=(repeat(10 * RATE, 12 * RATE),)), RepairBudget(), DURATION
    )
    assert plan.selected_stages == ("lyrics",)
    assert plan.invalidated_stages == ("alignment", "events", "notes")
    (window,) = plan.windows
    assert (window.start_sample, window.end_sample) == (10 * RATE, 12 * RATE)
    assert window.context_before == 2 * RATE and window.context_after == 2 * RATE


def test_context_is_clipped_at_song_edges():
    plan = plan_repairs(report_with(lyrics=(repeat(0, RATE),)), RepairBudget(), DURATION)
    assert plan.windows[0].context_before == 0
    tail = plan_repairs(
        report_with(lyrics=(repeat(DURATION - RATE, DURATION),)), RepairBudget(), DURATION
    )
    assert tail.windows[0].context_after == 0


def test_overlapping_flags_in_one_stage_merge():
    plan = plan_repairs(
        report_with(
            lyrics=(repeat(10 * RATE, 12 * RATE), repeat(11 * RATE, 14 * RATE)),
        ),
        RepairBudget(context_samples=0),
        DURATION,
    )
    assert [(w.start_sample, w.end_sample) for w in plan.windows] == [(10 * RATE, 14 * RATE)]


def test_coverage_flag_invalidates_events_and_notes_only():
    plan = plan_repairs(
        report_with(
            coverage=(AlignmentCoverageSignal(5 * RATE, 6 * RATE, 0.1),),
        ),
        RepairBudget(),
        DURATION,
    )
    assert plan.selected_stages == ("alignment",)
    assert plan.invalidated_stages == ("events", "notes")


def test_integrity_violation_is_skipped_not_repaired():
    plan = plan_repairs(
        report_with(
            integrity=(IntegrityCheck("notes", "sha", False, 0, RATE),),
        ),
        RepairBudget(),
        DURATION,
    )
    assert not plan.actionable
    assert [item.reason for item in plan.skipped] == ["not_repairable"]


def test_window_budget_keeps_first_and_records_the_rest():
    spans = tuple(repeat(i * 5 * RATE, i * 5 * RATE + RATE) for i in range(3))
    plan = plan_repairs(
        report_with(lyrics=spans), RepairBudget(max_windows=2, context_samples=0), DURATION
    )
    assert len(plan.windows) == 2
    assert [item.reason for item in plan.skipped] == ["over_budget"]


def test_overlong_window_is_skipped_with_reason():
    plan = plan_repairs(
        report_with(lyrics=(repeat(0, 20 * RATE),)),
        RepairBudget(max_window_samples=10 * RATE, context_samples=0),
        DURATION,
    )
    assert not plan.actionable
    assert [item.reason for item in plan.skipped] == ["window_too_long"]


def test_boundary_flag_targets_alignment():
    plan = plan_repairs(
        report_with(boundaries=(BoundarySignal("alignment", 0, RATE, 10),)),
        RepairBudget(),
        DURATION,
    )
    assert plan.selected_stages == ("alignment",)


def test_only_flags_changed_since_previous_report_are_repaired():
    old = repeat(10 * RATE, 12 * RATE)
    previous = report_with(lyrics=(old,))
    current = report_with(lyrics=(old, repeat(30 * RATE, 32 * RATE)))
    plan = plan_repairs(current, RepairBudget(), DURATION, previous)
    assert [(w.start_sample, w.end_sample) for w in plan.windows] == [(30 * RATE, 32 * RATE)]
    assert [(s.start_sample, s.reason) for s in plan.skipped] == [(10 * RATE, "unchanged")]


def test_identical_previous_report_has_nothing_to_repair():
    report = report_with(lyrics=(repeat(RATE, 2 * RATE),))
    assert not plan_repairs(report, RepairBudget(), DURATION, report).actionable


def test_previous_report_with_other_inputs_or_models_is_ignored():
    report = report_with(lyrics=(repeat(RATE, 2 * RATE),))
    for change in (
        {"inputs": (InputRef("lyrics.json", 1, "0" * 64),)},
        {"stage_models": (("lyrics", ModelRef("other", "1", None, "0" * 64)),)},
    ):
        plan = plan_repairs(report, RepairBudget(), DURATION, replace(report, **change))
        assert plan == plan_repairs(report, RepairBudget(), DURATION)


def test_plan_is_deterministic_and_fingerprinted():
    report = report_with(lyrics=(repeat(RATE, 2 * RATE),))
    first = plan_repairs(report, RepairBudget(), DURATION)
    second = plan_repairs(report, RepairBudget(), DURATION)
    assert first.to_json() == second.to_json()
    document = json.loads(first.to_json())
    assert document["plan_sha256"] == first.plan_sha256()
    assert len(document["plan_sha256"]) == 64


def test_budget_and_duration_are_validated():
    with pytest.raises(QualityReportError):
        RepairBudget(max_attempts=0)
    with pytest.raises(QualityReportError):
        RepairBudget(max_windows=True)
    with pytest.raises(QualityReportError):
        RepairBudget(context_samples=-1)
    with pytest.raises(QualityReportError):
        plan_repairs(report_with(), RepairBudget(), 0)
