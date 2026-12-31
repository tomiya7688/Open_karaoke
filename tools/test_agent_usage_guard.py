"""agent_usage_guard フックの判定・保存・表示を検証する unittest。"""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / ".claude" / "hooks" / "agent_usage_guard.py"

# フックモジュールを直接読み込み、関数を呼び出せるようにする。
_spec = importlib.util.spec_from_file_location("agent_usage_guard", HOOK)
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)


def agent_call(model=None, subagent_type=None):
    """Agent 呼出しの PreToolUse 入力を作る。"""
    tool_input = {"prompt": "test"}
    if model is not None:
        tool_input["model"] = model
    if subagent_type is not None:
        tool_input["subagent_type"] = subagent_type
    return {
        "hook_event_name": "PreToolUse",
        "tool_name": "Agent",
        "tool_input": tool_input,
    }


class AgentUsageGuardTest(unittest.TestCase):
    """判定関数 decide を一時ファイルで検証する。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.path = self.dir / "usage.json"
        self._saved_env = os.environ.get(guard.USAGE_ENV)
        os.environ[guard.USAGE_ENV] = str(self.path)

    def tearDown(self):
        if self._saved_env is None:
            os.environ.pop(guard.USAGE_ENV, None)
        else:
            os.environ[guard.USAGE_ENV] = self._saved_env
        self._tmp.cleanup()

    def write_state(self, **counts):
        """指定件数の使用量ファイルを作る。"""
        state = guard.zero_state()
        state.update(counts)
        self.path.write_text(json.dumps(state), encoding="utf-8")

    def read_state(self):
        """使用量ファイルを読んで辞書で返す。"""
        return json.loads(self.path.read_text(encoding="utf-8"))

    def test_haiku_always_allowed_and_counted(self):
        for _ in range(15):
            self.assertIsNone(guard.decide(agent_call("haiku"), self.path))
        self.assertEqual(self.read_state()["haiku"], 15)

    def test_sonnet_denied_on_empty_state(self):
        # 立ち上げ期間なし: 空の状態では (0+1)/(0+1)=1.0 > 0.10 なので最初の sonnet も拒否する。
        out = guard.decide(agent_call("sonnet"), self.path)
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertFalse(self.path.exists())

    def test_sonnet_allowed_after_four_haiku_by_ratio(self):
        # 合計 n の時、sonnet 件数 s は (s+1)/(n+1) <= 0.10 で通る。
        # haiku 8件: (0+1)/(8+1)=0.111 > 0.10 で拒否。
        self.write_state(haiku=8)
        out = guard.decide(agent_call("sonnet"), self.path)
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        # haiku 10件: (0+1)/(10+1)=0.091 <= 0.10 で通り、件数は1になる。
        self.write_state(haiku=10)
        self.assertIsNone(guard.decide(agent_call("sonnet"), self.path))
        self.assertEqual(self.read_state()["sonnet"], 1)

    def test_sonnet_denied_when_over_target(self):
        # 合計10件、sonnet 4件: (4+1)/(10+1)=0.45 > 0.10 なので拒否。
        self.write_state(haiku=6, sonnet=4)
        out = guard.decide(agent_call("sonnet"), self.path)
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn(
            "haiku で依頼", out["hookSpecificOutput"]["permissionDecisionReason"]
        )
        self.assertEqual(self.read_state()["sonnet"], 4)

    def test_sonnet_allowed_within_target(self):
        # 合計21件、sonnet 1件: (1+1)/(21+1)=0.0909 <= 0.10 なので通す。
        self.write_state(haiku=20, sonnet=1)
        self.assertIsNone(guard.decide(agent_call("sonnet"), self.path))
        self.assertEqual(self.read_state()["sonnet"], 2)

    def test_sonnet_boundary(self):
        # 合計99件: sonnet 9件なら (10)/(100)=0.10 で境界内として通り、10件なら 11/100=0.11 で拒否。
        self.write_state(haiku=90, sonnet=9)
        self.assertIsNone(guard.decide(agent_call("sonnet"), self.path))
        self.assertEqual(self.read_state()["sonnet"], 10)
        self.write_state(haiku=89, sonnet=10)
        out = guard.decide(agent_call("sonnet"), self.path)
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_opus_denied_when_over_target(self):
        # 合計21件、opus 1件: (1+1)/(21+1)=0.0909 > 0.05 なので拒否。
        self.write_state(haiku=20, opus=1)
        out = guard.decide(agent_call("opus"), self.path)
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_opus_allowed_within_target(self):
        # 合計41件、opus 1件: (1+1)/(41+1)=0.0476 <= 0.05 なので通す。
        self.write_state(haiku=40, opus=1)
        self.assertIsNone(guard.decide(agent_call("opus"), self.path))
        self.assertEqual(self.read_state()["opus"], 2)

    def test_model_is_case_insensitive(self):
        # 大文字小文字の違いは同じ sonnet として判定する（haiku 10件で比率内にしてから確認）。
        self.write_state(haiku=10)
        self.assertIsNone(guard.decide(agent_call("Sonnet"), self.path))
        self.assertEqual(self.read_state()["sonnet"], 1)

    def test_omitted_model_is_allowed_and_counted_as_other(self):
        self.write_state(haiku=20, opus=5)
        self.assertIsNone(guard.decide(agent_call(), self.path))
        state = self.read_state()
        self.assertEqual(state["other"], 1)
        self.assertEqual(state["opus"], 5)

    def test_fork_is_allowed_and_counted_as_other(self):
        # fork は model 指定が sonnet でも other 扱いで通す。
        self.write_state(haiku=20, sonnet=10)
        self.assertIsNone(
            guard.decide(agent_call("sonnet", subagent_type="fork"), self.path)
        )
        state = self.read_state()
        self.assertEqual(state["other"], 1)
        self.assertEqual(state["sonnet"], 10)

    def test_unknown_model_counted_as_other(self):
        self.assertIsNone(guard.decide(agent_call("gpt"), self.path))
        self.assertEqual(self.read_state()["other"], 1)

    def test_non_agent_tool_is_ignored(self):
        data = {"tool_name": "Bash", "tool_input": {"model": "opus"}}
        self.assertIsNone(guard.decide(data, self.path))
        self.assertFalse(self.path.exists())

    def test_broken_json_state_is_treated_as_zero(self):
        # 壊れた状態は全て0として扱うため、haiku は通り件数1になる。
        self.path.write_text("{broken", encoding="utf-8")
        self.assertIsNone(guard.decide(agent_call("haiku"), self.path))
        self.assertEqual(self.read_state()["haiku"], 1)

    def test_non_object_state_is_treated_as_zero(self):
        self.path.write_text("[1, 2, 3]", encoding="utf-8")
        self.assertEqual(guard.load_state(self.path), guard.zero_state())

    def test_invalid_value_in_state_resets_all_to_zero(self):
        self.path.write_text(json.dumps({"haiku": -1, "sonnet": 0}), encoding="utf-8")
        self.assertEqual(guard.load_state(self.path), guard.zero_state())

    def test_undecodable_state_file_is_treated_as_zero(self):
        self.path.write_bytes(b"\xff\xfe\x00broken")
        self.assertEqual(guard.load_state(self.path), guard.zero_state())

    def test_unreadable_state_passes_without_counting(self):
        # 読めない（ディレクトリ）場合は例外にせず通し、件数も更新しない。
        self.path.mkdir()
        self.assertIsNone(guard.decide(agent_call("opus"), self.path))

    def test_save_creates_parent_directory(self):
        nested = self.dir / "a" / "b" / "usage.json"
        self.assertIsNone(guard.decide(agent_call("haiku"), nested))
        self.assertEqual(json.loads(nested.read_text(encoding="utf-8"))["haiku"], 1)

    def test_render_report_contains_table(self):
        text = guard.render_report(guard.zero_state(), self.path)
        self.assertIn("| sonnet | 0 | 0.0% | 5.0%", text)
        self.assertIn("| opus | 0 | 0.0% | 0.0%", text)


class AgentUsageGuardProcessTest(unittest.TestCase):
    """subprocess でフックを起動して、標準入力と標準出力を検証する。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "usage.json"
        self.env = dict(os.environ, **{guard.USAGE_ENV: str(self.path)})

    def tearDown(self):
        self._tmp.cleanup()

    def run_hook(self, stdin_text, args=()):
        return subprocess.run(
            [sys.executable, str(HOOK), *args],
            check=False,
            input=stdin_text.encode("utf-8"),
            capture_output=True,
            env=self.env,
            timeout=30,
        )

    def test_hook_denies_over_target_sonnet_via_stdin(self):
        self.path.write_text(
            json.dumps({"haiku": 6, "sonnet": 4, "opus": 0, "other": 0}),
            encoding="utf-8",
        )
        proc = self.run_hook(json.dumps(agent_call("sonnet")))
        self.assertEqual(proc.returncode, 0)
        out = json.loads(proc.stdout.decode("utf-8"))
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "PreToolUse")
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_hook_allows_haiku_silently(self):
        proc = self.run_hook(json.dumps(agent_call("haiku")))
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout, b"")
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["haiku"], 1)

    def test_hook_exits_zero_on_invalid_stdin(self):
        proc = self.run_hook("not json")
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout, b"")

    def test_report_prints_table_without_reading_stdin(self):
        proc = self.run_hook("", args=("--report",))
        self.assertEqual(proc.returncode, 0)
        stdout = proc.stdout.decode("utf-8")
        self.assertIn("| モデル | 件数 | 割合 | 目安 | 目安との差 |", stdout)
        self.assertIn("| haiku |", stdout)


if __name__ == "__main__":
    unittest.main()
