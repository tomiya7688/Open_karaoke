"""#108.6a 再解析計画と共同再整列の配線テスト(偽realignのみ。実音声・実モデルは使わない)。"""

import pytest

from open_karaoke_analysis.adapters import AnalysisCancelled
from open_karaoke_analysis.alignment_repair import RealignOutcome, run_planned_realignment
from open_karaoke_analysis.quality_report import (
    BoundarySignal,
    LyricSegmentSignal,
    QualityOptions,
    assess_signals,
    build_quality_report,
)
from open_karaoke_analysis.repair_planner import RepairBudget, plan_repairs

RATE = 48_000


def line(name, start, end):
    """
    {
      責務: [line: 整列済みの最小の行を作る],
      処理: [1: 秒をsampleへ直す],
      引数: [name: 行ID, start/end: 秒],
      戻り値: [整列行]
    }
    """
    return {
        "id": name,
        "status": "aligned",
        "start_sample": start * RATE,
        "end_sample": end * RATE,
        "asr_start_sample": start * RATE,
        "asr_end_sample": end * RATE,
    }


LINES = [line("a", 0, 5), line("b", 4, 8), line("c", 20, 25), line("d", 40, 45)]


def setup(lyrics=False, **budget):
    """
    {
      責務: [setup: 境界の重なり(任意で歌詞反復)を持つレポートと計画を作る],
      処理: [1: flagを組む, 2: 計画する],
      引数: [lyrics: 歌詞flagも足すか, budget: 予算の上書き],
      戻り値: [(report, plan)]
    }
    """
    options = QualityOptions()
    repeats = (LyricSegmentSignal(40 * RATE, 41 * RATE, 0.9, 0.0),) if lyrics else ()
    flags = assess_signals(
        options,
        lyrics=repeats,
        boundaries=(BoundarySignal("alignment", 4 * RATE, 5 * RATE, RATE),),
    )
    report = build_quality_report(
        options=options, assessor_version="1", inputs=(), stage_models={}, flags=flags
    )
    return report, plan_repairs(report, RepairBudget(**budget), 60 * RATE)


def fake(calls, accepted):
    """
    {
      責務: [fake: 呼び出しを記録する偽のrealignを作る],
      処理: [1: 行IDと隣接時刻を記録, 2: 指定の採否を返す],
      引数: [calls: 記録先, accepted: 採否],
      戻り値: [realign関数]
    }
    """

    def realign(lines, audio, backend, options, checkpoint, previous_end, next_start):
        """
        {
          責務: [realign: 呼び出しを記録して固定の結末を返す],
          処理: [1: 記録, 2: 採用なら印を付けた行を返す],
          引数: [realign_adjacentと同じ],
          戻り値: [RealignOutcome]
        }
        """
        calls.append(([x["id"] for x in lines], previous_end, next_start))
        fixed = tuple({**x, "fixed": True} for x in lines) if accepted else ()
        return RealignOutcome(accepted, None if accepted else "x", fixed, None, None)

    return realign


def run(report, plan, calls, accepted=True, checkpoint=lambda: None):
    """
    {
      責務: [run: 偽realignで配線を実行する],
      処理: [1: run_planned_realignmentを呼ぶ],
      引数: [report/plan: 入力, calls: 記録先, accepted: 採否, checkpoint: 中断確認],
      戻り値: [(行, RepairResult)]
    }
    """
    return run_planned_realignment(
        report, plan, LINES, None, None, {}, checkpoint, fake(calls, accepted)
    )


def test_only_planned_alignment_lines_are_realigned():
    report, plan = setup(lyrics=True)
    assert {w.stage for w in plan.windows} == {"lyrics", "alignment"}
    calls = []
    lines, result = run(report, plan, calls)
    assert calls == [(["a", "b"], None, 20 * RATE)]
    assert [x.get("fixed", False) for x in lines] == [True, True, False, False]
    assert [f.stage for f in result.flags] == ["lyrics"]
    assert [o.status for o in result.outcomes] == ["resolved"]
    assert "fixed" not in LINES[0]


def test_rejected_realignment_keeps_lines_and_flags_without_retry():
    report, plan = setup(max_attempts=3)
    calls = []
    lines, result = run(report, plan, calls, accepted=False)
    assert len(calls) == 1 and lines == LINES
    assert result.flags == report.flags and result.outcomes[0].status == "failed"


def test_plan_without_alignment_windows_runs_nothing():
    report, plan = setup()
    calls = []
    empty = plan_repairs(report, RepairBudget(), 60 * RATE, previous=report)
    lines, result = run(report, empty, calls)
    assert not calls and result.attempt is None and lines == LINES


def test_cancellation_propagates():
    report, plan = setup()

    def cancel():
        """
        {
          責務: [cancel: 中止を通知する],
          処理: [1: AnalysisCancelledを送出],
          引数: [],
          戻り値: [なし]
        }
        """
        raise AnalysisCancelled

    with pytest.raises(AnalysisCancelled):
        run(report, plan, [], checkpoint=cancel)
