"""Judge evaluation JSON metrics against explicit numeric thresholds."""

import math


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
    補足: [閾値は絶対値の判定のみを行う。前回結果との比較（回帰）は lyric_regression が担当する]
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
