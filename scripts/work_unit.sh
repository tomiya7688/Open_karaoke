#!/usr/bin/env bash
# 処理: 基準（既定 origin/main）から作業ツリーまでの変更行数（追加+削除）を数え、作業単位の目安と照合する。
# 引数: $1 = 基準の参照（既定 origin/main）。未追跡ファイルは `git add -N` するまで数えない。
# 目安: 1作業単位は追加+削除で約5000行。6000行を超えたら単位を分けてPRを分ける。
# 終了コード: 0 = 目安以内, 1 = 目安超え（分割を検討）, 2 = 上限超え（分割が必要）
# 副作用: なし（読取りのみ。fetchはしない）。
set -euo pipefail

base="${1:-origin/main}"
target=5000
limit=6000
# 生成物・ロックファイルは作業量に含めない（ロックの自動更新で行数が膨らむため）。
exclude=(':(exclude)*.lock' ':(exclude)*.lock.json')

if ! git rev-parse --verify -q "$base" >/dev/null; then
  echo "基準 $base が見つかりません。先に git fetch -q origin を実行してください" >&2
  exit 2
fi

read -r added deleted files < <(
  git diff --numstat "$base" -- . "${exclude[@]}" |
    awk '$1 ~ /^[0-9]+$/ { a += $1; d += $2; n++ } END { print a + 0, d + 0, n + 0 }'
)
total=$((added + deleted))

echo "基準: $base"
echo "変更: ${files}ファイル / 追加 ${added} + 削除 ${deleted} = ${total}行（目安 ${target}、上限 ${limit}）"
echo "大きいファイル（上位8件、行数 ファイル）:"
git diff --numstat "$base" -- . "${exclude[@]}" |
  awk '{ n = $1 + $2; print n, $3 }' | sort -rn | head -n 8

if [ "$total" -gt "$limit" ]; then
  echo "判定: 上限超え。作業単位を分けてください（既存部分の改良や一括の書換えは単独の単位にする）"
  exit 2
fi
if [ "$total" -gt "$target" ]; then
  echo "判定: 目安超え。分割できるか確認してください"
  exit 1
fi
echo "判定: 目安以内"
