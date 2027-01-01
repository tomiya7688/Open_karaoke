"""Judge evaluation JSON metrics against explicit numeric thresholds."""

import argparse
import json
import math
from fractions import Fraction
from pathlib import Path

from .adapters import atomic_json
from .lyric_regression import _unique_object

# 評価結果JSONは詳細を含むため上限を1MiBにする。
MAX_JSON_BYTES = 1_048_576
_SPEC_KEYS = {"format_version", "expect", "metrics", "regression"}
_MISSING = object()


def _finite_number(value: object) -> bool:
    """{
    責務: [値が有限の実数（boolを除く）か判定する]
    処理: [1: bool・非数・無限大・NaNを除外する, 2: 有限の int/float なら True を返す]
    引数: [value: 判定する任意の値]
    戻り値: [有限の実数なら True、それ以外は False]
    }"""
    return type(value) in (int, float) and math.isfinite(value)


def _validated_rule(metric: str, rule: object) -> tuple[str, float]:
    """{
    責務: [1指標の閾値規則を検証し、方向と値を返す]
    処理: [1: 規則が dict で max か min のどちらか1つだけを持つか確認する,
          2: 値が有限の実数か確認する]
    引数: [metric: 指標名（エラー表示用）, rule: {"max": x} または {"min": x}]
    戻り値: [(方向 "max" または "min", 閾値)]
    エラー: [ValueError: 規則の形式が不正なとき]
    }"""
    if type(rule) is not dict or len(rule) != 1:
        raise ValueError(f"Threshold for {metric} must have exactly one of max or min")
    ((direction, limit),) = rule.items()
    if direction not in ("max", "min"):
        raise ValueError(f"Unsupported threshold direction for {metric}")
    if not _finite_number(limit):
        raise ValueError(f"Threshold for {metric} must be a finite number")
    return direction, float(limit)


def evaluate_thresholds(result: dict, thresholds: dict) -> dict:
    """{
    責務: [評価結果の指標を閾値と比べ、合否と不合格・未確認の指標を返す]
    処理: [
      1: 閾値規則を検証する,
      2: 各指標を閾値と比較する（値が無い・数値でない指標は未確認とする）,
      3: 不合格も未確認も無いときだけ passed を True にする
    ]
    引数: [
      result: 指標名から数値への辞書（評価結果JSONの指標部分）,
      thresholds: 指標名から {"max": x} または {"min": x} への辞書
    ]
    戻り値: [{
      format_version: 1,
      passed: 全指標が閾値内なら True,
      failing: 閾値を外れた指標名のソート済みリスト,
      unverified: 値が無い・数値でない指標名のソート済みリスト
    }]
    エラー: [ValueError: 閾値規則が空・不正、または result が辞書でないとき]
    補足: [この関数は絶対値のみを判定する。baseline との比較は gate_report が担当する]
    }"""
    if type(result) is not dict:
        raise ValueError("result must be a dict of metrics")
    if type(thresholds) is not dict or not thresholds:
        raise ValueError("thresholds must be a non-empty dict")
    rules = {metric: _validated_rule(metric, rule) for metric, rule in thresholds.items()}
    failing: list[str] = []
    unverified: list[str] = []
    for metric, (direction, limit) in rules.items():
        value = result.get(metric)
        if not _finite_number(value):
            unverified.append(metric)
        elif (direction == "max" and value > limit) or (direction == "min" and value < limit):
            failing.append(metric)
    failing.sort()
    unverified.sort()
    return {
        "format_version": 1,
        "passed": not failing and not unverified,
        "failing": failing,
        "unverified": unverified,
    }


def _lookup(document: object, path: str) -> object:
    """{
    責務: [ドット区切りの経路で評価結果内の値を取り出す]
    処理: [1: 経路を順にたどる, 2: 途中が dict でない・キーが無い場合は欠損を返す]
    引数: [document: 評価結果JSON, path: 例 "ensemble.median_abs_cents"]
    戻り値: [見つかった値。無ければ内部の欠損値]
    }"""
    for key in path.split("."):
        if type(document) is not dict or key not in document:
            return _MISSING
        document = document[key]
    return document


def _validated_spec(spec: object) -> dict:
    """{
    責務: [ゲート定義ファイルの形式を検証する]
    処理: [
      1: 最上位キーと format_version を確認する,
      2: expect が経路からスカラー値への辞書か確認する,
      3: 回帰規則が max_increase か max_decrease の1つだけで非負の有限値か確認する
    ]
    引数: [spec: 非信頼のJSON値]
    戻り値: [expect と regression を補った定義]
    エラー: [ValueError: 形式が不正なとき。metrics の規則は evaluate_thresholds が検証する]
    }"""
    if type(spec) is not dict or not set(spec) <= _SPEC_KEYS:
        raise ValueError("Gate spec has unknown keys or is not an object")
    if type(spec.get("format_version")) is not int or spec["format_version"] != 1:
        raise ValueError("Unsupported gate spec format_version")
    expect, regression = spec.get("expect", {}), spec.get("regression", {})
    if type(expect) is not dict or any(type(v) not in (str, int, bool) for v in expect.values()):
        raise ValueError("expect must map result paths to string, integer or boolean values")
    if type(regression) is not dict:
        raise ValueError("regression must be an object")
    for metric, rule in regression.items():
        if type(rule) is not dict or len(rule) != 1:
            raise ValueError(f"Regression rule for {metric} must have exactly one key")
        ((kind, tolerance),) = rule.items()
        if kind not in ("max_increase", "max_decrease"):
            raise ValueError(f"Unsupported regression rule for {metric}")
        if not _finite_number(tolerance) or tolerance < 0:
            raise ValueError(f"Regression tolerance for {metric} must be finite and nonnegative")
    return {"expect": expect, "metrics": spec.get("metrics"), "regression": regression}


def gate_report(result: dict, spec: dict, baseline: dict | None = None) -> dict:
    """{
    責務: [評価結果を絶対閾値と任意の baseline 比較で判定する]
    処理: [
      1: 定義を検証する,
      2: データセット版などの expect が結果（と baseline）に一致するか確認する,
      3: 指標を取り出して evaluate_thresholds で判定する,
      4: 回帰規則があれば baseline との差を十進表示の有理数で比較する
    ]
    引数: [result: 評価結果JSON, spec: ゲート定義, baseline: 基準の評価結果JSON]
    戻り値: [{format_version, kind, passed, metrics, failing, unverified, regressed, mismatched}]
    エラー: [ValueError: 定義が不正、または回帰規則と baseline の有無が食い違うとき]
    補足: [値が欠けた指標は unverified とし合格にしない]
    }"""
    if type(result) is not dict or (baseline is not None and type(baseline) is not dict):
        raise ValueError("Evaluation result must be a JSON object")
    spec = _validated_spec(spec)
    regression = spec["regression"]
    if bool(regression) != (baseline is not None):
        raise ValueError("A baseline and regression rules must be given together")
    rules = spec["metrics"]
    if type(rules) is not dict:
        raise ValueError("metrics must be a non-empty object")
    names = set(rules) | set(regression)
    values = {name: _lookup(result, name) for name in names}
    verdict = evaluate_thresholds(values, rules)
    documents = [result] if baseline is None else [result, baseline]
    mismatched = sorted(
        path
        for path, expected in spec["expect"].items()
        # bool と int を同一視しないよう型も比べる。
        if any(
            type(found) is not type(expected) or found != expected
            for found in (_lookup(document, path) for document in documents)
        )
    )
    regressed: list[str] = []
    unverified = set(verdict["unverified"])
    for metric, rule in regression.items():
        before, after = _lookup(baseline, metric), values[metric]
        if not (_finite_number(before) and _finite_number(after)):
            unverified.add(metric)
            continue
        ((kind, tolerance),) = rule.items()
        change = Fraction(str(after)) - Fraction(str(before))
        if kind == "max_decrease":
            change = -change
        if change > Fraction(str(tolerance)):
            regressed.append(metric)
    return {
        "format_version": 1,
        "kind": "accuracy_gate",
        "passed": not (verdict["failing"] or unverified or regressed or mismatched),
        "metrics": {
            name: value if _finite_number(value) else None for name, value in values.items()
        },
        "failing": verdict["failing"],
        "unverified": sorted(unverified),
        "regressed": sorted(regressed),
        "mismatched": mismatched,
    }


def _load(path: Path) -> object:
    """{
    責務: [ゲートの入力JSONをサイズ制限付きで読む]
    処理: [1: 上限以内を読む, 2: 重複キーを拒否して解釈する]
    引数: [path: JSONファイル]
    戻り値: [未検証のJSON値]
    エラー: [ValueError: 上限超過・JSON不正・重複キー・深すぎる入れ子, OSError: 読めない]
    }"""
    with path.open("rb") as stream:
        raw = stream.read(MAX_JSON_BYTES + 1)
    if len(raw) > MAX_JSON_BYTES:
        raise ValueError("Gate input exceeds 1 MiB")
    try:
        return json.loads(raw, object_pairs_hook=_unique_object)
    except RecursionError as error:
        raise ValueError("Gate input nesting is too deep") from error


def main(argv: list[str] | None = None) -> int:
    """{
    責務: [評価結果JSONを読み、閾値と回帰を判定するCLI]
    処理: [1: 入力を読む, 2: 判定する, 3: 判定JSONを標準出力と任意の保存先へ書く]
    引数: [argv: テスト用の引数列。省略時はsys.argv]
    戻り値: [0: 合格, 1: 閾値外・回帰・未確認・データ版不一致。入力不正は2で終了]
    }"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("result", type=Path)
    parser.add_argument("spec", type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    try:
        inputs = [path for path in (args.result, args.spec, args.baseline) if path is not None]
        if args.output is not None and args.output.resolve() in {p.resolve() for p in inputs}:
            raise ValueError("Output must differ from the inputs")
        verdict = gate_report(
            _load(args.result),
            _load(args.spec),
            None if args.baseline is None else _load(args.baseline),
        )
        if args.output is not None:
            atomic_json(args.output, verdict)
    except (OSError, UnicodeError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(verdict, ensure_ascii=False, allow_nan=False, indent=2))
    return 0 if verdict["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
