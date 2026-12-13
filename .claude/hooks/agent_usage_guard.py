"""サブエージェント呼出しの使用割合を記録し、目安を超える sonnet / opus の Agent 呼出しを拒否するフック。"""

import json
import os
import sys
from pathlib import Path

# 各モデル段階の目安の使用割合。haiku は --report の表示用、sonnet / opus は判定に使う。
TARGETS = {"haiku": 0.80, "sonnet": 0.18, "opus": 0.02}
# 目安からの許容差。(そのモデルの件数+1)/(合計+1) がこの範囲を超えた時だけ拒否する。
MARGIN = 0.05
# 立ち上げ期間の合計件数。合計がこれ未満の間は割合を見ずに通す。
BOOTSTRAP_TOTAL = 10
# 集計するバケット。fork と model 未指定・想定外の値は other に入る。
KEYS = ("haiku", "sonnet", "opus", "other")
# 判定対象の段階。haiku と other は常に通す。
JUDGED_MODELS = ("sonnet", "opus")
# 使用量ファイルの場所を上書きする環境変数名。
USAGE_ENV = "AGENT_USAGE_FILE"
# 拒否時に表示する日本語の理由。
DENY_REASON = (
    "使用割合の目安を超えるため haiku で依頼してください。"
    "sonnet / opus は、設計判断が必要な時か、haiku が同じ作業で2回失敗した時だけ使います。"
)


# {"責務":{"main":"--report なら使用量の表を出し、それ以外はフック入力を判定する"},
#  "処理":["--report 引数があれば表を標準出力へ出して終了する","標準入力のJSONを読む","decideで判定して拒否なら JSON を出す","例外や読めない入力では何もせず 0 で終わる"],
#  "引数":[],"戻り値":["終了コード 0"],"副作用":{"stdout":"拒否時の hookSpecificOutput JSON または --report の表","stderr":"保存・読込の失敗時の警告"}}
def main():
    if "--report" in sys.argv[1:]:
        try:
            state = load_state(usage_path())
        except OSError as exc:
            sys.stderr.write(f"agent_usage_guard: 使用量を読めません: {exc}\n")
            return 0
        print(render_report(state, usage_path()))
        return 0

    raw = sys.stdin.buffer.read().decode("utf-8", "replace")
    try:
        data = json.loads(raw)
    except ValueError:
        # 入力が読めない時は何もせず通す。
        return 0

    out = decide(data, usage_path())
    if out is not None:
        print(json.dumps(out, ensure_ascii=False))
    return 0


# {"責務":{"main":"使用量ファイルの既定パスか環境変数の指定先を返す"},
#  "処理":["AGENT_USAGE_FILE があればそれを返す","なければ ~/.cache/open_karaoke/agent_usage.json を返す"],
#  "引数":[],"戻り値":["使用量ファイルの Path"],"副作用":{"stdout":"なし"}}
def usage_path():
    env = os.environ.get(USAGE_ENV)
    if env:
        return Path(env)
    return Path.home() / ".cache" / "open_karaoke" / "agent_usage.json"


# {"責務":{"main":"全バケットが0の集計を作る"},
#  "処理":["KEYS の各項目を0にした辞書を返す"],
#  "引数":[],"戻り値":["バケット名から件数0への辞書"],"副作用":{"stdout":"なし"}}
def zero_state():
    return {key: 0 for key in KEYS}


# {"責務":{"main":"使用量ファイルを読み、正しい集計を返す"},
#  "処理":["ファイルが無いか壊れていれば全て0を返す","値が整数で0以上かを全項目で確認する","不正な項目が1つでもあれば全て0を返す"],
#  "引数":[{"path":"使用量ファイルの Path"}],
#  "戻り値":["バケット名から件数への辞書"],
#  "副作用":{"stdout":"なし","stderr":"なし。読み取りの OSError は呼び出し側へ送る"},
#  "エラー":"ファイルが読めない(権限・ディレクトリ等)の OSError はそのまま送出する"}
def load_state(path):
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return zero_state()
    except UnicodeDecodeError:
        # 文字化けした壊れたファイルは全て0として扱う。
        return zero_state()

    try:
        data = json.loads(raw)
    except ValueError:
        return zero_state()
    if not isinstance(data, dict):
        return zero_state()

    state = {}
    for key in KEYS:
        value = data.get(key)
        # bool は int の部分型なので、型を厳密に確認する。
        if type(value) is not int or value < 0:
            return zero_state()
        state[key] = value
    return state


# {"責務":{"main":"集計を使用量ファイルへ保存する"},
#  "処理":["親ディレクトリを作る","一時ファイルへ書いてから置き換える","OSError は警告を出して False を返す"],
#  "引数":[{"path":"使用量ファイルの Path"},{"state":"バケット名から件数への辞書"}],
#  "戻り値":["保存できたら True、失敗したら False"],
#  "副作用":{"stdout":"なし","stderr":"保存失敗時の警告","file":"使用量ファイルを上書きする"}}
def save_state(path, state):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        os.replace(tmp, path)
        return True
    except OSError as exc:
        sys.stderr.write(f"agent_usage_guard: 使用量を保存できません: {exc}\n")
        return False


# {"責務":{"main":"Agent呼出しのモデルをバケット名へ分類する"},
#  "処理":["subagent_type が fork なら other を返す","model を小文字化して haiku / sonnet / opus なら返す","それ以外（省略を含む）は other を返す"],
#  "引数":[{"tool_input":"Agent呼出しの tool_input 辞書"}],
#  "戻り値":["バケット名（haiku / sonnet / opus / other）"],
#  "副作用":{"stdout":"なし"}}
def classify(tool_input):
    if tool_input.get("subagent_type") == "fork":
        return "other"
    model = str(tool_input.get("model") or "").strip().lower()
    if model in ("haiku", "sonnet", "opus"):
        return model
    return "other"


# {"責務":{"main":"指定モデルの呼出しを、使用割合の目安に照らして通すか判定する"},
#  "処理":["haiku と other は常に通す","合計が立ち上げ件数未満なら通す","(件数+1)/(合計+1) が目安+許容差以下なら通す","それ以外は通さない"],
#  "引数":[{"state":"バケット名から件数への辞書"},{"bucket":"判定するバケット名"}],
#  "戻り値":["通してよければ True、拒否するなら False"],
#  "副作用":{"stdout":"なし"}}
def is_within_target(state, bucket):
    if bucket not in JUDGED_MODELS:
        return True
    total = sum(state.values())
    if total < BOOTSTRAP_TOTAL:
        return True
    share = (state[bucket] + 1) / (total + 1)
    return share <= TARGETS[bucket] + MARGIN


# {"責務":{"main":"フック入力を判定し、拒否する時は出力を作り、通す時は件数を加算する"},
#  "処理":["tool_name が Agent 以外なら何もしない","model 省略は判定せず other として数える","sonnet / opus が目安超えなら拒否の出力を返し保存しない","通す時は件数を1加算して保存する"],
#  "引数":[{"data":"標準入力を json.loads した値"},{"path":"使用量ファイルの Path"}],
#  "戻り値":["拒否時は hookSpecificOutput の辞書、通す時は None"],
#  "副作用":{"file":"通した時に使用量ファイルを更新する","stderr":"読み取り失敗時の警告"},
#  "補足":"使用量ファイルが読めない時は判定せず通し、件数も更新しない"}
def decide(data, path):
    if not isinstance(data, dict) or data.get("tool_name") != "Agent":
        return None
    tool_input = data.get("tool_input")
    if not isinstance(tool_input, dict):
        tool_input = {}

    bucket = classify(tool_input)
    try:
        state = load_state(path)
    except OSError as exc:
        sys.stderr.write(
            f"agent_usage_guard: 使用量を読めないため判定を省略します: {exc}\n"
        )
        return None

    if not is_within_target(state, bucket):
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": DENY_REASON,
            }
        }

    state[bucket] += 1
    save_state(path, state)
    return None


# {"責務":{"main":"集計を目安との差が分かる日本語の表にする"},
#  "処理":["合計と各バケットの割合を計算する","目安との差を百分率点で付ける","表と立ち上げ状態の説明を1つの文字列にする"],
#  "引数":[{"state":"バケット名から件数への辞書"},{"path":"使用量ファイルの Path"}],
#  "戻り値":["表示用の文字列"],
#  "副作用":{"stdout":"なし"}}
def render_report(state, path):
    total = sum(state.values())
    lines = [
        f"使用量ファイル: {path}",
        f"合計: {total} 件（立ち上げ期間は合計 {BOOTSTRAP_TOTAL} 件未満）",
        "",
        "| モデル | 件数 | 割合 | 目安 | 目安との差 |",
        "|---|---:|---:|---:|---:|",
    ]
    for key in KEYS:
        share = state[key] / total if total else 0.0
        if key in TARGETS:
            target = TARGETS[key]
            target_text = f"{target * 100:.1f}%"
            diff_text = f"{(share - target) * 100:+.1f}pt"
        else:
            target_text = "-"
            diff_text = "-"
        lines.append(
            f"| {key} | {state[key]} | {share * 100:.1f}% | {target_text} | {diff_text} |"
        )
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main())
