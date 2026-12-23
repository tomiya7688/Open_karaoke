"""parallel_guard.py の同時実行数制限のテスト。"""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parents[1] / ".claude" / "hooks" / "parallel_guard.py"


# {"責務":{"main":"parallel_guard を一時状態ファイルで起動して検証する"},
#  "フィールド":{"state":"一時状態ファイルの Path"}}
class ParallelGuardTest(unittest.TestCase):
    # {"責務":{"main":"一時ディレクトリと状態ファイルのパスを用意する"},
    #  "処理":["一時ディレクトリを作る","後始末を登録する"],"引数":[],"戻り値":["なし"]}
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "sub" / "inflight.json"

    # {"責務":{"main":"フックを subprocess で起動する"},
    #  "処理":["PARALLEL_STATE_FILE を設定して標準入力を渡す"],
    #  "引数":[{"stdin":"標準入力へ渡す文字列"}],"戻り値":["CompletedProcess"]}
    def run_hook(self, stdin):
        env = dict(os.environ, PARALLEL_STATE_FILE=str(self.state))
        return subprocess.run(
            [sys.executable, str(HOOK)],
            check=False,
            input=stdin,
            capture_output=True,
            text=True,
            env=env,
        )

    # {"責務":{"main":"Agent 起動イベントを送る"},"処理":["PreToolUse の JSON を渡す"],
    #  "引数":[{"tool":"ツール名"}],"戻り値":["CompletedProcess"]}
    def start(self, tool="Agent"):
        return self.run_hook(
            json.dumps({"hook_event_name": "PreToolUse", "tool_name": tool})
        )

    # {"責務":{"main":"状態ファイルへ開始時刻を書き込む"},"処理":["JSON list を書く"],
    #  "引数":[{"items":"書き込む値"}],"戻り値":["なし"]}
    def seed(self, items):
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text(json.dumps(items), encoding="utf-8")

    # {"責務":{"main":"状態ファイルの件数を返す"},"処理":["読み込んで長さを返す"],
    #  "引数":[],"戻り値":["件数"]}
    def count(self):
        return len(json.loads(self.state.read_text(encoding="utf-8")))

    # {"責務":{"main":"0件なら通り、1件記録される"},"処理":["起動する"],"引数":[],"戻り値":["なし"]}
    def test_zero_passes(self):
        r = self.start()
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout, "")
        self.assertEqual(self.count(), 1)

    # {"責務":{"main":"8件なら拒否する"},"処理":["8件を仕込んで起動する"],"引数":[],"戻り値":["なし"]}
    def test_eight_denied(self):
        self.seed([time.time()] * 8)
        r = self.start()
        self.assertEqual(r.returncode, 0)
        out = json.loads(r.stdout)["hookSpecificOutput"]
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertEqual(self.count(), 8)

    # {"責務":{"main":"7件なら通り件数が増える"},"処理":["7件を仕込んで起動する"],"引数":[],"戻り値":["なし"]}
    def test_seven_passes_and_increments(self):
        self.seed([time.time()] * 7)
        r = self.start()
        self.assertEqual(r.stdout, "")
        self.assertEqual(self.count(), 8)

    # {"責務":{"main":"SubagentStop で1件減る"},"処理":["3件を仕込んで停止イベントを送る"],"引数":[],"戻り値":["なし"]}
    def test_stop_decrements(self):
        self.seed([time.time()] * 3)
        r = self.run_hook(json.dumps({"hook_event_name": "SubagentStop"}))
        self.assertEqual(r.returncode, 0)
        self.assertEqual(self.count(), 2)

    # {"責務":{"main":"3時間より古い要素は無視される"},"処理":["古い8件を仕込んで起動する"],"引数":[],"戻り値":["なし"]}
    def test_stale_ignored(self):
        self.seed([time.time() - 10801] * 8)
        r = self.start()
        self.assertEqual(r.stdout, "")
        self.assertEqual(self.count(), 1)

    # {"責務":{"main":"壊れた状態ファイルは0件扱い"},"処理":["不正な内容を書いて起動する"],"引数":[],"戻り値":["なし"]}
    def test_corrupt_state_is_zero(self):
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text("{not json", encoding="utf-8")
        r = self.start()
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout, "")
        self.assertEqual(self.count(), 1)

    # {"責務":{"main":"Agent 以外のツールは何もしない"},"処理":["Bash で起動する"],"引数":[],"戻り値":["なし"]}
    def test_other_tool_noop(self):
        r = self.start("Bash")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout, "")
        self.assertFalse(self.state.exists())

    # {"責務":{"main":"不正な JSON でも終了コード 0"},"処理":["壊れた入力を渡す"],"引数":[],"戻り値":["なし"]}
    def test_invalid_stdin(self):
        r = self.run_hook("not json")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout, "")


if __name__ == "__main__":
    unittest.main()
