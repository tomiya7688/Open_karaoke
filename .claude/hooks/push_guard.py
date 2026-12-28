"""PreToolUse フック(Bash用): ローカル検査の印が無い git push を拒否する。
  git push を含むコマンドで、HEAD の tree に対応する印(.git の共通ディレクトリ/ci_local_ok/<tree>)が無ければ拒否する。
  印は scripts/check_ci_local.sh が PASS した時にだけ作られる。
通す時・例外・不正な入力・git が使えない時は、何も出力せず終了コード0(作業を止めない)。
拒否は permissionDecision "deny" の JSON を返す。
"""

import json
import pathlib
import re
import subprocess
import sys

PUSH_PATTERN = re.compile(r"\bgit\s+push\b")

DENY_REASON = (
    "[push_guard] この commit のローカル検査の印がありません。"
    "先に bash scripts/check_ci_local.sh を実行し、PASS してから push してください。"
)


# {
#   "責務": {"is_push": "コマンドが git push を含むかを判定する"},
#   "処理": ["git push の語を1つでも含むかを調べる"],
#   "引数": {"command": "Bash のコマンド文字列"},
#   "戻り値": {"result": "git push を含むなら True"},
#   "副作用": "なし"
# }
def is_push(command):
    # 戻り値: bool。git push を含むかどうか
    return bool(PUSH_PATTERN.search(command))


# {
#   "責務": {"stamp_path": "HEAD の tree に対応する印のパスを返す"},
#   "処理": ["git rev-parse で共通の .git ディレクトリと HEAD の tree を取る", "ci_local_ok/<tree> のパスを組み立てる"],
#   "引数": {"cwd": "git を実行するディレクトリ"},
#   "戻り値": {"path": "印のパス。取得できない時は None"},
#   "副作用": "git を読み取りのため実行する"
# }
def stamp_path(cwd):
    # 戻り値: pathlib.Path または None
    try:
        common = subprocess.run(
            ["git", "rev-parse", "--git-common-dir"], cwd=cwd, capture_output=True, text=True, check=True
        ).stdout.strip()
        tree = subprocess.run(
            ["git", "rev-parse", "HEAD^{tree}"], cwd=cwd, capture_output=True, text=True, check=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None
    base = pathlib.Path(common)
    if not base.is_absolute():
        base = pathlib.Path(cwd) / base
    return base / "ci_local_ok" / tree


# {
#   "責務": {"decide": "push を通すか拒否するかを決める"},
#   "処理": ["push でなければ通す", "印があれば通す", "印が無ければ拒否の理由を返す"],
#   "引数": {"command": "Bash のコマンド文字列", "cwd": "実行ディレクトリ"},
#   "戻り値": {"reason": "拒否するなら理由の文字列、通すなら None"},
#   "副作用": "なし(git の読み取りのみ)"
# }
def decide(command, cwd):
    # 戻り値: 拒否理由の文字列、または None
    if not is_push(command):
        return None
    path = stamp_path(cwd)
    if path is None:
        # git が使えない等は検査できないので通す
        return None
    return None if path.exists() else DENY_REASON


# {
#   "責務": {"main": "標準入力の hook 入力を読み、拒否なら JSON を出す"},
#   "処理": ["入力を JSON として読む", "decide で判定する", "拒否なら deny の JSON を出す"],
#   "引数": {},
#   "戻り値": {"exit_code": "常に 0"},
#   "副作用": "標準出力へ拒否の JSON を書く場合がある"
# }
def main():
    # 戻り値: 終了コード(常に0)
    try:
        data = json.load(sys.stdin)
        command = data.get("tool_input", {}).get("command", "")
        cwd = data.get("cwd") or "."
    except (ValueError, AttributeError):
        return 0
    reason = decide(command, cwd)
    if reason:
        print(json.dumps({
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
