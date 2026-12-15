"""PreToolUse フック(Bash用): ブランチを作る前に最新の main を取得させる。
  ブランチ作成(git checkout -b/-B、git switch -c/-C、git branch <名前>)を含むコマンドで、
  同じコマンド文字列に git fetch と、pull または origin main の同期が無ければ拒否する。
通す時・例外・不正な入力は、何も出力せず終了コード0。拒否は permissionDecision "deny" の JSON を返す。
"""

import json
import re
import sys

# ブランチ作成とみなすパターン(git branch は -d/-D/-m/--list など、先頭が - の引数を除外する)
BRANCH_CREATE_PATTERNS = (
    re.compile(r"\bgit\s+checkout\s+-[bB]\b"),
    re.compile(r"\bgit\s+switch\s+-[cC]\b"),
    re.compile(r"\bgit\s+branch\s+(?!-)[^\s;&|]+"),
)

DENY_REASON = (
    "[main_sync_guard] ブランチを作る前に git fetch origin main で最新を取得してください。"
    "例: git fetch origin main && git checkout -B <名前> origin/main"
)


# {
#   "責務": {"is_branch_create": "コマンドがブランチ作成を含むかを判定する"},
#   "処理": ["ブランチ作成のパターンを1つでも含むかを調べる"],
#   "引数": {"command": "Bash のコマンド文字列"},
#   "戻り値": {"result": "ブランチ作成とみなすなら True"},
#   "副作用": "なし"
# }
def is_branch_create(command):
    # 文字列に対して各パターンを調べ、1つでも当たればブランチ作成とみなす
    return any(pattern.search(command) for pattern in BRANCH_CREATE_PATTERNS)


# {
#   "責務": {"has_sync": "同じコマンド内に main の最新取得があるかを判定する"},
#   "処理": ["git fetch が含まれるかを調べる", "pull または origin main が含まれるかを調べる", "両方そろった時だけ True にする"],
#   "引数": {"command": "Bash のコマンド文字列"},
#   "戻り値": {"result": "fetch と同期の両方が含まれるなら True"},
#   "副作用": "なし"
# }
def has_sync(command):
    # 包含の判定で十分とする(厳密なシェル解析はしない)
    has_fetch = "git fetch" in command
    has_pull_or_main = "pull" in command or "origin main" in command
    return has_fetch and has_pull_or_main


# {
#   "責務": {"main": "PreToolUse の入力を読み、拒否が必要なら deny の JSON を出す"},
#   "処理": ["標準入力の JSON を読む", "tool_input.command を取り出す", "ブランチ作成でなければ通す", "同期があれば通す", "無ければ deny を出力する"],
#   "引数": [],
#   "戻り値": {"exit_code": "常に 0"},
#   "副作用": {"stdout": "deny の時だけ hookSpecificOutput の JSON を出力する"}
# }
def main():
    # 読めない入力は何もせず通す
    try:
        data = json.loads(sys.stdin.read())
    except (ValueError, OSError):
        return 0
    if not isinstance(data, dict):
        return 0
    tool_input = data.get("tool_input")
    if not isinstance(tool_input, dict):
        return 0
    command = tool_input.get("command")
    if not isinstance(command, str):
        return 0

    # ブランチ作成でない、または同期済みなら通す
    if not is_branch_create(command) or has_sync(command):
        return 0

    output = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": DENY_REASON,
        }
    }
    # ASCIIだけのJSONにして Windows の cp932 出力で壊れないようにする
    sys.stdout.write(json.dumps(output) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
