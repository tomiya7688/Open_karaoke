"""クラウド用サブエージェント規則フック: 毎ターンの指示と、Agent呼出し時のモデル指定の強制を行う。"""

import json
import sys

# 1回の呼出しで並列に進めるサブエージェントの目安件数。CLAUDE.md の並列実行の記述と一致させる。
PARALLEL_LIMIT = 8

# 毎回の入力に付ける、実装のサブエージェント駆動とモデル段階の指示。
REMINDER_TEXT = (
    "[実装規則] 実装はサブエージェント駆動で行い、メインでファイルを多く書かない。"
    "サブエージェント（Agent）は必ず model を明示する。"
    "基本は haiku。設計判断や難しい実装・レビューは sonnet、最も難しい判断は opus。"
    "model を省いた Agent 呼出しは、フックが拒否する。"
    f"並列は1回の呼出しで最大{PARALLEL_LIMIT}件（目安）を並列に進める。"
)

# 指定を許すモデル段階。これ以外、または省略は拒否する。
ALLOWED_MODELS = ("haiku", "sonnet", "opus")


# {"責務":{"main":"入力の種類に応じて、指示の追加か Agent 呼出しの拒否を決める"},
#  "処理":["標準入力のJSONを読む","イベント名で分岐する","UserPromptSubmitは指示を追加する","Agentでmodel未指定や不正値なら拒否する"],
#  "引数":[],"戻り値":[],"副作用":{"stdout":"フックの判定JSON"}}
def main():
    raw = sys.stdin.buffer.read().decode("utf-8", "replace")
    try:
        data = json.loads(raw)
    except ValueError:
        # 入力が読めない時は止めず、指示だけ出す。
        data = {}

    event = data.get("hook_event_name", "UserPromptSubmit")
    if event == "PreToolUse":
        tool_input = data.get("tool_input") or {}
        # fork は親と同じモデルで動くため、model 指定の対象外。
        if tool_input.get("subagent_type") == "fork":
            return
        model = str(tool_input.get("model") or "").lower()
        if model not in ALLOWED_MODELS:
            out = {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": (
                        "サブエージェントは model を明示する必要があります（haiku / sonnet / opus）。"
                        "基本は haiku、難しい作業は sonnet、最も難しい判断は opus。"
                    ),
                }
            }
            print(json.dumps(out, ensure_ascii=False))
        return

    out = {
        "hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": REMINDER_TEXT,
        }
    }
    print(json.dumps(out, ensure_ascii=False))


main()
