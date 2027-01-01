"""評価結果JSONの精度ゲートCLIを合成データだけで確かめる。"""

import json
from pathlib import Path

import pytest

from open_karaoke_analysis.threshold_gate import gate_report, main

FIXTURES = Path(__file__).parent / "fixtures"

SPEC = {
    "format_version": 1,
    "expect": {"dataset.version": "v1"},
    "metrics": {"scores.f1": {"min": 0.9}, "scores.error_ms": {"max": 20}},
    "regression": {"scores.f1": {"max_decrease": 0.02}, "scores.error_ms": {"max_increase": 2}},
}


def _result(f1=0.95, error_ms=10.0, version="v1"):
    """{
    責務: [合成の評価結果を作る]
    処理: [1: 指定値を入れた入れ子の辞書を返す]
    引数: [f1: 指標値, error_ms: 指標値, version: データ版]
    戻り値: [評価結果の辞書]
    }"""
    return {"dataset": {"version": version}, "scores": {"f1": f1, "error_ms": error_ms}}


def _run(tmp_path, result, spec=SPEC, baseline=None):
    """{
    責務: [一時ファイルを作ってCLIを実行する]
    処理: [1: 入力を書き出す, 2: mainを呼ぶ, 3: 判定JSONがあれば読む]
    引数: [tmp_path: 作業先, result: 評価結果, spec: ゲート定義, baseline: 基準結果]
    戻り値: [(終了コード, 判定JSON)]
    }"""
    baseline = _result() if baseline is None else baseline
    paths = []
    for name, value in (("result", result), ("spec", spec), ("baseline", baseline)):
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(value), encoding="utf-8")
        paths.append(str(path))
    output = tmp_path / "out" / "verdict.json"
    output.parent.mkdir(exist_ok=True)
    code = main([paths[0], paths[1], "--baseline", paths[2], "--output", str(output)])
    return code, json.loads(output.read_text(encoding="utf-8"))


def test_pass_exits_zero(tmp_path):
    code, verdict = _run(tmp_path, _result())
    assert code == 0
    assert verdict["passed"] is True
    assert verdict["metrics"] == {"scores.f1": 0.95, "scores.error_ms": 10.0}


def test_below_threshold_fails(tmp_path):
    code, verdict = _run(tmp_path, _result(f1=0.5))
    assert code == 1
    assert verdict["failing"] == ["scores.f1"]
    assert verdict["regressed"] == ["scores.f1"]


def test_regression_within_absolute_threshold_fails(tmp_path):
    code, verdict = _run(tmp_path, _result(f1=0.92, error_ms=13.0))
    assert code == 1
    assert verdict["failing"] == []
    assert verdict["regressed"] == ["scores.error_ms", "scores.f1"]


def test_regression_boundary_passes(tmp_path):
    code, _ = _run(tmp_path, _result(f1=0.93, error_ms=12.0))
    assert code == 0


@pytest.mark.parametrize("value", [None, "0.95", True, float("nan")])
def test_unusable_metric_is_unverified(tmp_path, value):
    code, verdict = _run(tmp_path, _result(f1=value))
    assert code == 1
    assert verdict["unverified"] == ["scores.f1"]


def test_missing_baseline_metric_is_unverified(tmp_path):
    code, verdict = _run(tmp_path, _result(), baseline={"dataset": {"version": "v1"}})
    assert code == 1
    assert verdict["unverified"] == ["scores.error_ms", "scores.f1"]


@pytest.mark.parametrize("which", ["result", "baseline"])
def test_dataset_version_mismatch_fails(tmp_path, which):
    inputs = {"result": _result(), "baseline": _result()}
    inputs[which] = _result(version="v2")
    code, verdict = _run(tmp_path, inputs["result"], baseline=inputs["baseline"])
    assert code == 1
    assert verdict["mismatched"] == ["dataset.version"]


@pytest.mark.parametrize(
    "spec",
    [
        [],
        {**SPEC, "format_version": 2},
        {**SPEC, "typo": {}},
        {**SPEC, "expect": {"dataset.version": 1.0}},
        {**SPEC, "metrics": {}},
        {**SPEC, "metrics": None},
        {**SPEC, "regression": []},
        {**SPEC, "regression": {"scores.f1": {"max_decrease": -1}}},
        {**SPEC, "regression": {"scores.f1": {"drop": 1}}},
        {**SPEC, "regression": {"scores.f1": {}}},
        {key: value for key, value in SPEC.items() if key != "regression"},
    ],
)
def test_invalid_spec_exits_two(tmp_path, spec):
    with pytest.raises(SystemExit) as error:
        _run(tmp_path, _result(), spec=spec)
    assert error.value.code == 2


@pytest.mark.parametrize("content", ["{", '{"a": 1, "a": 2}', "[]", " " * 1_048_577])
def test_invalid_result_file_exits_two(tmp_path, content):
    result, spec = tmp_path / "result.json", tmp_path / "spec.json"
    result.write_text(content, encoding="utf-8")
    spec.write_text(json.dumps({"format_version": 1, "metrics": {"a": {"max": 1}}}))
    with pytest.raises(SystemExit) as error:
        main([str(result), str(spec)])
    assert error.value.code == 2


def test_output_must_differ_from_inputs(tmp_path):
    result, spec = tmp_path / "result.json", tmp_path / "spec.json"
    result.write_text('{"a": 0}')
    spec.write_text(json.dumps({"format_version": 1, "metrics": {"a": {"max": 1}}}))
    with pytest.raises(SystemExit) as error:
        main([str(result), str(spec), "--output", str(result)])
    assert error.value.code == 2
    assert result.read_text() == '{"a": 0}'


def test_committed_pitch_gate_passes_and_detects_degradation():
    # CIが使う定義とbaselineを、実際の合成ピッチ評価器の出力で確かめる。
    pytest.importorskip("numpy")
    from open_karaoke_analysis.pitch_evaluator import synthetic_benchmark

    spec = json.loads((FIXTURES / "accuracy_gate_pitch.json").read_text(encoding="utf-8"))
    baseline = json.loads(
        (FIXTURES / "accuracy_gate_pitch_baseline.json").read_text(encoding="utf-8")
    )
    report = synthetic_benchmark()
    assert gate_report(report, spec, baseline)["passed"] is True
    report["ensemble"]["gross_pitch_error_rate"] = 0.5
    verdict = gate_report(report, spec, baseline)
    assert verdict["passed"] is False
    assert verdict["failing"] == verdict["regressed"] == ["ensemble.gross_pitch_error_rate"]


@pytest.mark.parametrize(
    ("module", "fixture", "metric"),
    [
        ("note_evaluator", "score_notes_reference.json", "aggregate.pitch_f1"),
        ("vocal_event_evaluator", "vocal_event_boundaries.json", "aggregate.note.f1"),
    ],
)
def test_other_evaluators_connect_without_format_change(module, fixture, metric):
    # 既存評価器の出力JSONは変更せず、経路指定だけでゲートへ接続できる。
    evaluator = pytest.importorskip(f"open_karaoke_analysis.{module}")
    document = json.loads((FIXTURES / fixture).read_text(encoding="utf-8"))
    report = evaluator.evaluate_dataset(document, 1440)
    for limit, passed in ((0.5, True), (1.01, False)):
        spec = {"format_version": 1, "metrics": {metric: {"min": limit}}}
        assert gate_report(report, spec)["passed"] is passed
