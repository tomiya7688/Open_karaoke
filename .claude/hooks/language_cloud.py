"""クラウド用UserPromptSubmitフック: 毎ターン、返答を日本語で行う指示を追加文脈として与える。"""

import json
import sys

# 毎回の入力に必ず付ける日本語の返答指示（コードやコマンド名の英語は除く）。
LANGUAGE_TEXT = (
    "[言語規則] ユーザーへの返答・説明・報告・質問はすべて日本語で書く。"
    "英語で書いてよいのは、コード・コマンド・ファイルパス・ログ原文・識別子など、"
    "英語のままでなければ意味が変わるものだけ。英語で返答しない。"
)


# {"責務":{"main":"全ての入力に、日本語で返答する指示を追加文脈として添える"},
#  "処理":["入力JSONを読む","日本語返答の指示を追加文脈としてJSONで出力する"],
#  "引数":[],"戻り値":[],"副作用":{"stdout":"追加文脈のJSON"}}
def main():
    try:
        json.loads(sys.stdin.buffer.read().decode("utf-8", "replace"))
    except ValueError:
        # 入力が読めなくても指示は出す。読めない入力で規則を止めないため。
        pass
    out = {
        "hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": LANGUAGE_TEXT,
        }
    }
    print(json.dumps(out, ensure_ascii=False))


main()
