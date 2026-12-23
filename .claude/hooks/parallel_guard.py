"""サブエージェントの同時実行数を数え、上限に達していれば Agent 呼出しを拒否するフック。"""

import json
import os
import sys
import time
from pathlib import Path

# 同時に実行できるサブエージェントの上限。
MAX_IN_FLIGHT = 8
# この秒数より古い開始記録は、完了通知の取りこぼしとみなして捨てる(3時間)。
STALE_SECONDS = 10800
# 状態ファイルの場所を上書きする環境変数名。
STATE_ENV = "PARALLEL_STATE_FILE"
# 拒否時に表示する日本語の理由。
DENY_REASON = (
    f"同時に実行中のサブエージェントが{MAX_IN_FLIGHT}件に達しています。"
    "実行中の完了を待ってから次を起動してください。"
)


# {"責務":{"main":"フック入力を読み、Agent 起動なら件数を判定・加算し、SubagentStop なら1件減らす"},
#  "処理":["標準入力のJSONを読む","hook_event_name で分岐する","拒否なら hookSpecificOutput JSON を出す","形式不正は何もせず通す"],
#  "引数":[],"戻り値":["終了コード 0"],
#  "副作用":{"stdout":"拒否時の JSON","stderr":"状態ファイルを書けない時の警告"}}
def main():
    raw = sys.stdin.buffer.read().decode("utf-8", "replace")
    try:
        data = json.loads(raw)
    except ValueError:
        return 0
    if not isinstance(data, dict):
        return 0

    event = data.get("hook_event_name")
    path = state_path()
    if event == "PreToolUse" and data.get("tool_name") == "Agent":
        out = handle_start(path, time.time())
        if out is not None:
            print(json.dumps(out, ensure_ascii=False))
    elif event == "SubagentStop":
        handle_stop(path)
    return 0


# {"責務":{"main":"状態ファイルの既定パスか環境変数の指定先を返す"},
#  "処理":["PARALLEL_STATE_FILE があればそれを返す","なければ ~/.cache/open_karaoke/agent_inflight.json を返す"],
#  "引数":[],"戻り値":["状態ファイルの Path"],"副作用":{"stdout":"なし"}}
def state_path():
    env = os.environ.get(STATE_ENV)
    if env:
        return Path(env)
    return Path.home() / ".cache" / "open_karaoke" / "agent_inflight.json"


# {"責務":{"main":"状態ファイルから実行中の開始時刻リストを読む"},
#  "処理":["読めない・壊れている・list でない場合は空リストを返す","数値以外の要素は捨てる"],
#  "引数":[{"path":"状態ファイルの Path"}],"戻り値":["開始時刻(UNIX秒)の list"],
#  "副作用":{"stdout":"なし"},"補足":"bool は数値として扱わない"}
def load_state(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return [x for x in data if isinstance(x, (int, float)) and not isinstance(x, bool)]


# {"責務":{"main":"開始時刻リストを状態ファイルへ保存する"},
#  "処理":["親ディレクトリを作る","JSONで書き込む","失敗したら警告を出して続行する"],
#  "引数":[{"path":"状態ファイルの Path"},{"items":"開始時刻の list"}],"戻り値":["なし"],
#  "副作用":{"ファイル":"状態ファイルの更新","stderr":"書込失敗の警告"}}
def save_state(path, items):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(items), encoding="utf-8")
    except OSError as exc:
        sys.stderr.write(f"parallel_guard: 状態を保存できません: {exc}\n")


# {"責務":{"main":"Agent 起動の可否を判定し、通すなら1件加算する"},
#  "処理":["古い要素を捨てる","上限以上なら拒否のJSONを返す","未満なら現在時刻を追加して保存する"],
#  "引数":[{"path":"状態ファイルの Path"},{"now":"現在時刻(UNIX秒)"}],
#  "戻り値":["拒否時は出力JSONの辞書、通す時は None"],
#  "副作用":{"ファイル":"状態ファイルの更新"}}
def handle_start(path, now):
    items = [x for x in load_state(path) if now - x <= STALE_SECONDS]
    if len(items) >= MAX_IN_FLIGHT:
        save_state(path, items)
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": DENY_REASON,
            }
        }
    items.append(now)
    save_state(path, items)
    return None


# {"責務":{"main":"サブエージェント完了時に最も古い記録を1件削除する"},
#  "処理":["状態を読む","空なら何もしない","最小の開始時刻を1件取り除いて保存する"],
#  "引数":[{"path":"状態ファイルの Path"}],"戻り値":["なし"],
#  "副作用":{"ファイル":"状態ファイルの更新"}}
def handle_stop(path):
    items = load_state(path)
    if not items:
        return
    items.remove(min(items))
    save_state(path, items)


if __name__ == "__main__":
    sys.exit(main())
