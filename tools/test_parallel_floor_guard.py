"""parallel_floor_guard（Stop フック）の単体テスト。判定の分岐を一時的な backlog で確かめる。"""

import importlib.util
import json
import pathlib
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("parallel_floor_guard", ROOT / ".claude" / "hooks" / "parallel_floor_guard.py")
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)


# {
#   "責務": {"ParallelFloorGuardTest": "件数・backlog・再入の組み合わせで decide の結果を確かめる"},
#   "処理": ["一時ディレクトリに backlog を書く", "件数を変えて decide を呼ぶ"],
#   "引数": {},
#   "戻り値": {},
#   "副作用": "一時ディレクトリを作る(テスト後に削除)"
# }
class ParallelFloorGuardTest(unittest.TestCase):
    # テスト全体で使う一時的な backlog の準備

    def setUp(self):
        # 未着手2件と完了1件の backlog を作る
        self._tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self._tmp.name)
        path = self.root / ".claude" / "cloud-rules"
        path.mkdir(parents=True)
        units = [
            {"id": "t1", "issue": 1, "title": "a", "model": "haiku", "status": "todo"},
            {"id": "t0", "issue": 2, "title": "b", "model": "haiku", "status": "done"},
            {"id": "t2", "issue": 3, "title": "c", "model": "sonnet", "status": "todo"},
        ]
        (path / "parallel_backlog.json").write_text(json.dumps({"units": units}), encoding="utf-8")

    def tearDown(self):
        # 一時ディレクトリを消す
        self._tmp.cleanup()

    def test_enough_in_flight_passes(self):
        # 実行中が下限に届いていれば通す
        self.assertIsNone(guard.decide({}, self.root, guard.MIN_IN_FLIGHT))

    def test_below_floor_with_todo_blocks_and_lists_todo_only(self):
        # 下限未満で未着手があれば止め、未着手の単位だけを示す
        reason = guard.decide({}, self.root, 6)
        self.assertIsNotNone(reason)
        self.assertIn("t1", reason)
        self.assertIn("t2", reason)
        self.assertNotIn("t0", reason)

    def test_reentry_passes(self):
        # stop_hook_active が真なら、同じ停止の再入として通す(無限ループを防ぐ)
        self.assertIsNone(guard.decide({"stop_hook_active": True}, self.root, 0))

    def test_empty_backlog_passes(self):
        # 未着手が無ければ、件数が少なくても通す
        empty = self.root / "empty"
        (empty / ".claude" / "cloud-rules").mkdir(parents=True)
        (empty / ".claude" / "cloud-rules" / "parallel_backlog.json").write_text('{"units": []}', encoding="utf-8")
        self.assertIsNone(guard.decide({}, empty, 0))

    def test_missing_backlog_passes(self):
        # backlog が無ければ通す(作業を止めない)
        self.assertIsNone(guard.decide({}, self.root / "nothing", 0))


if __name__ == "__main__":
    unittest.main()
