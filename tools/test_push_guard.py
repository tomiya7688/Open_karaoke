"""push_guard フックの単体テスト。一時的な git リポジトリで印の有無による判定を確かめる。"""

import importlib.util
import pathlib
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("push_guard", ROOT / ".claude" / "hooks" / "push_guard.py")
push_guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(push_guard)


# {
#   "責務": {"ScriptGitRepoTest": "一時リポジトリを作り、push_guard の判定を確かめる"},
#   "処理": ["git init と commit を行う", "印の有無で decide の結果を比べる"],
#   "引数": {},
#   "戻り値": {},
#   "副作用": "一時ディレクトリに git リポジトリを作る(テスト後に削除)"
# }
class PushGuardTest(unittest.TestCase):
    # テスト全体で使う一時リポジトリの準備

    def setUp(self):
        # 一時リポジトリを作り、1コミットを作る
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = pathlib.Path(self._tmp.name)
        self._git("init", "-q")
        self._git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "--allow-empty", "-m", "init")

    def tearDown(self):
        # 一時ディレクトリを消す
        self._tmp.cleanup()

    def _git(self, *args):
        # git を実行し、標準出力を返す
        return subprocess.run(["git", *args], cwd=self.repo, capture_output=True, text=True, check=True).stdout.strip()

    def test_non_push_command_is_allowed(self):
        # push 以外のコマンドは印が無くても通す
        self.assertIsNone(push_guard.decide("git status", str(self.repo)))

    def test_push_without_stamp_is_denied(self):
        # 印が無い git push は拒否する
        reason = push_guard.decide("git push -u origin HEAD", str(self.repo))
        self.assertIsNotNone(reason)
        self.assertIn("check_ci_local.sh", reason)

    def test_push_with_stamp_is_allowed(self):
        # HEAD の tree に対応する印があれば通す
        tree = self._git("rev-parse", "HEAD^{tree}")
        stamp_dir = pathlib.Path(self._git("rev-parse", "--git-common-dir")) / "ci_local_ok"
        if not stamp_dir.is_absolute():
            stamp_dir = self.repo / stamp_dir
        stamp_dir.mkdir(parents=True, exist_ok=True)
        (stamp_dir / tree).write_text(tree + "\n", encoding="utf-8")
        self.assertIsNone(push_guard.decide("git push origin HEAD", str(self.repo)))

    def test_outside_git_is_allowed(self):
        # git リポジトリの外では検査できないので通す(作業を止めない)
        with tempfile.TemporaryDirectory() as plain:
            self.assertIsNone(push_guard.decide("git push", plain))


if __name__ == "__main__":
    unittest.main()
