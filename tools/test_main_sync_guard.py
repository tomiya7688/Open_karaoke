"""{
  責務: [main_sync_guard.py フックの判定を subprocess で起動して検証する]
  フィールド: []
  補足: [python3 -m unittest tools/test_main_sync_guard.py -v で実行する]
}"""

import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / ".claude" / "hooks" / "main_sync_guard.py"


# {
#   "責務": {"run_hook": "フックを subprocess で起動し、標準入力と出力を返す"},
#   "処理": ["入力文字列を標準入力へ渡して起動する", "終了コードと標準出力を取り出す"],
#   "引数": {"stdin_text": "フックへ渡す標準入力の文字列"},
#   "戻り値": {"result": "終了コードと標準出力の組"},
#   "副作用": "子プロセスを1つ起動する"
# }
def run_hook(stdin_text):
    proc = subprocess.run(
        [sys.executable, str(HOOK)],
        input=stdin_text,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    return proc.returncode, proc.stdout


# {
#   "責務": {"bash_input": "Bash ツールの入力 JSON 文字列を作る"},
#   "処理": ["command を tool_input に入れて JSON 化する"],
#   "引数": {"command": "Bash のコマンド文字列"},
#   "戻り値": {"result": "JSON 文字列"},
#   "副作用": "なし"
# }
def bash_input(command):
    return json.dumps({"tool_input": {"command": command}}, ensure_ascii=False)


class MainSyncGuardTest(unittest.TestCase):
    # {
    #   "責務": {"MainSyncGuardTest": "ブランチ作成の拒否と通過、入力の異常系を検証する"},
    #   "処理": ["各コマンドを hook に渡し、deny の有無と終了コードを確認する"],
    #   "引数": [],
    #   "戻り値": [],
    #   "副作用": "子プロセスを起動する"
    # }

    def assert_denied(self, command):
        rc, out = run_hook(bash_input(command))
        self.assertEqual(rc, 0)
        data = json.loads(out)
        spec = data["hookSpecificOutput"]
        self.assertEqual(spec["hookEventName"], "PreToolUse")
        self.assertEqual(spec["permissionDecision"], "deny")
        self.assertIn("git fetch origin main", spec["permissionDecisionReason"])

    def assert_passed(self, command):
        rc, out = run_hook(bash_input(command))
        self.assertEqual(rc, 0)
        self.assertEqual(out, "")

    def test_checkout_B_without_fetch_is_denied(self):
        self.assert_denied("git checkout -B x origin/main")

    def test_fetch_then_checkout_B_passes(self):
        self.assert_passed("git fetch origin main && git checkout -B x origin/main")

    def test_switch_c_alone_is_denied(self):
        self.assert_denied("git switch -c x")

    def test_status_passes(self):
        self.assert_passed("git status")

    def test_checkout_existing_branch_passes(self):
        self.assert_passed("git checkout main")

    def test_checkout_b_without_fetch_is_denied_variants(self):
        self.assert_denied("git checkout -b feature")
        self.assert_denied("git switch -C feature")
        self.assert_denied("git branch newbranch")

    def test_branch_listing_and_delete_pass(self):
        self.assert_passed("git branch --list")
        self.assert_passed("git branch -d old")
        self.assert_passed("git branch -D old")
        self.assert_passed("git branch")

    def test_fetch_without_sync_is_denied(self):
        # fetch だけでは同期とみなさない(pull か origin main が必要)
        self.assert_denied("git fetch && git checkout -B x")

    def test_fetch_and_pull_passes(self):
        self.assert_passed(
            "git fetch origin && git pull --ff-only && git checkout -b x"
        )

    def test_invalid_json_does_not_raise(self):
        rc, out = run_hook("これはJSONではない")
        self.assertEqual(rc, 0)
        self.assertEqual(out, "")

    def test_empty_input_does_not_raise(self):
        rc, out = run_hook("")
        self.assertEqual(rc, 0)
        self.assertEqual(out, "")

    def test_non_string_command_does_not_raise(self):
        rc, out = run_hook(json.dumps({"tool_input": {"command": 123}}))
        self.assertEqual(rc, 0)
        self.assertEqual(out, "")


if __name__ == "__main__":
    unittest.main()
