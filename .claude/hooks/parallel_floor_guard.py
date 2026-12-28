"""Stop フック: 並列の枠（実行中の subagent）が下限未満のまま止まるのを防ぐ。
  実行中の件数が MIN_IN_FLIGHT 未満で、backlog に未着手(todo)の単位があれば、停止を止めて補充を促す。
  backlog が空、件数が足りている、または stop_hook_active が真(同じ停止の再入)なら、何も出さず通す。
  backlog が読めない・形式不正なら通す(作業を止めない)。
"""

import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import parallel_guard  # noqa: E402

MIN_IN_FLIGHT = 8
BACKLOG_REL = pathlib.Path(".claude/cloud-rules/parallel_backlog.json")


# {
#   "責務": {"load_todo_units": "backlog から未着手(todo)の単位を順に返す"},
#   "処理": ["backlog の JSON を読む", "status が todo の単位だけを残す", "読めない時は空を返す"],
#   "引数": {"root": "プロジェクトのルートのパス"},
#   "戻り値": {"units": "未着手の単位の一覧(backlog の順)"},
#   "副作用": "ファイルを読むのみ"
# }
def load_todo_units(root):
    # 戻り値: 未着手の単位の list
    try:
        data = json.loads((pathlib.Path(root) / BACKLOG_REL).read_text(encoding="utf-8"))
        units = data.get("units", [])
    except (OSError, ValueError, AttributeError):
        return []
    return [u for u in units if isinstance(u, dict) and u.get("status") == "todo"]


# {
#   "責務": {"decide": "停止を止めるべきかを決め、理由の文字列を返す"},
#   "処理": ["再入なら通す", "実行中の件数を数える", "下限以上なら通す", "未着手が無ければ通す", "不足分の単位を示して止める"],
#   "引数": {"event": "Stop フックの入力 JSON", "root": "プロジェクトのルート", "in_flight": "実行中の件数"},
#   "戻り値": {"reason": "止める時の理由。通す時は None"},
#   "副作用": "なし"
# }
def decide(event, root, in_flight):
    # 戻り値: 理由の文字列、または None
    if event.get("stop_hook_active"):
        return None
    if in_flight >= MIN_IN_FLIGHT:
        return None
    todo = load_todo_units(root)
    if not todo:
        return None
    need = MIN_IN_FLIGHT - in_flight
    picks = todo[:need]
    lines = [f"- {u.get('id')}: #{u.get('issue')} {u.get('title')}（model: {u.get('model', 'haiku')}）" for u in picks]
    return (
        f"[parallel_floor_guard] 実行中の subagent が {in_flight} 件で、下限 {MIN_IN_FLIGHT} 件に届いていません。"
        f"未着手の単位から {len(picks)} 件を、別々の git worktree で起動してください。"
        f".claude/cloud-rules/parallel_backlog.json の上から順に:\n" + "\n".join(lines)
    )


# {
#   "責務": {"main": "Stop のフック入力を読み、止めるべき時だけ block の JSON を出す"},
#   "処理": ["標準入力を JSON として読む", "状態ファイルから実行中の件数を取る", "decide で判定する", "止める時だけ JSON を出す"],
#   "引数": {},
#   "戻り値": {"exit_code": "常に 0"},
#   "副作用": "標準出力へ block の JSON を書く場合がある"
# }
def main():
    # 戻り値: 終了コード(常に0)
    try:
        event = json.load(sys.stdin)
    except ValueError:
        return 0
    root = pathlib.Path(__file__).resolve().parents[2]
    try:
        in_flight = len(parallel_guard.load_state(parallel_guard.state_path()))
    except Exception:
        return 0
    reason = decide(event if isinstance(event, dict) else {}, root, in_flight)
    if reason:
        print(json.dumps({"decision": "block", "reason": reason}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
