"""{
  責務: [CLAUDE.md の並列件数と subagent_cloud.py の PARALLEL_LIMIT・毎ターン指示の整合を検証する]
  フィールド: []
  補足: [python3 -m unittest tools/test_cloud_rules.py -v で実行する]
}"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLAUDE_MD = ROOT / "CLAUDE.md"
HOOK = ROOT / ".claude" / "hooks" / "subagent_cloud.py"

# 並列件数を表す CLAUDE.md の記述。例: 「最大8件（目安）」
PARALLEL_PATTERN = re.compile(r"最大(\d+)件（目安）")


# {
#   "責務": {"read_text": "UTF-8 のファイル内容を文字列で返す"},
#   "処理": ["指定パスをUTF-8で読む"],
#   "引数": {"path": "読むファイルのパス"},
#   "戻り値": {"result": "ファイル全文の文字列"},
#   "副作用": "ファイルを読む"
# }
def read_text(path):
    return path.read_text(encoding="utf-8")


# {
#   "責務": {"parse_parallel_limit_from_claude_md": "CLAUDE.md の並列件数 N を取り出す"},
#   "処理": ["正規表現で「最大N件（目安）」を探す", "一致したNを整数で返す"],
#   "引数": {"text": "CLAUDE.md の全文"},
#   "戻り値": {"result": "並列件数 N（見つからなければ None）"},
#   "副作用": "なし"
# }
def parse_parallel_limit_from_claude_md(text):
    matches = PARALLEL_PATTERN.findall(text)
    if not matches:
        return None
    return int(matches[0])


# {
#   "責務": {"parse_parallel_limit_from_hook": "フックのソースから PARALLEL_LIMIT の値を取り出す"},
#   "処理": ["代入文 PARALLEL_LIMIT = N を正規表現で探す", "一致したNを整数で返す"],
#   "引数": {"source": "subagent_cloud.py の全文"},
#   "戻り値": {"result": "PARALLEL_LIMIT の値（見つからなければ None）"},
#   "副作用": "なし"
# }
def parse_parallel_limit_from_hook(source):
    match = re.search(r"^PARALLEL_LIMIT\s*=\s*(\d+)\s*$", source, re.MULTILINE)
    if not match:
        return None
    return int(match.group(1))


class CloudRulesTest(unittest.TestCase):
    # {
    #   "責務": {"CloudRulesTest": "CLAUDE.md・フックの並列件数の一致と毎ターン指示の文言を検証する"},
    #   "処理": ["CLAUDE.md の N を取り出す", "フックの PARALLEL_LIMIT と比べる", "REMINDER_TEXT の文言を確認する"],
    #   "引数": [],
    #   "戻り値": [],
    #   "副作用": "ファイルを読む"
    # }

    def test_claude_md_limit_matches_hook_constant(self):
        claude_n = parse_parallel_limit_from_claude_md(read_text(CLAUDE_MD))
        self.assertIsNotNone(claude_n, "CLAUDE.md に「最大N件（目安）」が見つからない")
        hook_n = parse_parallel_limit_from_hook(read_text(HOOK))
        self.assertIsNotNone(
            hook_n, "subagent_cloud.py に PARALLEL_LIMIT = N が見つからない"
        )
        self.assertEqual(claude_n, hook_n)

    def test_reminder_text_contains_limit(self):
        # フックを import せず（main() が即時実行されるため）、ソースを文字列として検査する。
        # 値はハードコードせず、フック側の PARALLEL_LIMIT から取る。
        source = read_text(HOOK)
        limit = parse_parallel_limit_from_hook(source)
        self.assertIsNotNone(
            limit, "subagent_cloud.py に PARALLEL_LIMIT = N が見つからない"
        )
        self.assertIsNotNone(limit)
        # REMINDER_TEXT の f 文字列が PARALLEL_LIMIT を埋め込む形であることを確認する。
        self.assertIn("最大{PARALLEL_LIMIT}件", source)


if __name__ == "__main__":
    unittest.main()
