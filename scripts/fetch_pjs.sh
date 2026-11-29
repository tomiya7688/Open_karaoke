#!/usr/bin/env bash
# 処理: PJSコーパス(CC BY-SA 4.0)をハッシュ固定で取得し、リポジトリ外のdatasets/へ展開する。
# 引数: $1 = 展開先ディレクトリ(既定 datasets/pjs。Git管理外であること)
# 注意: データはコミットしない。取得元はコーパス配布ページが案内するGoogle Drive(ver.1.1)。
set -euo pipefail
dest="${1:-datasets/pjs}"
file_id="1hPHwOkSe2Vnq6hXrhVtzNskJjVMQmvN_"
expected="683c00253ee35a62d50de0375bb9d8e003a74338d4ce3495ac3f7ad096abc1ca"
root="$(git rev-parse --show-toplevel 2>/dev/null || true)"
# 現在のディレクトリ基準で絶対化し、検査してから作成する(拒否した場所を作らない)。
resolved="$(realpath -m "$dest")"
if [ -n "$root" ]; then
  case "$resolved" in
    "$root"/datasets/*) ;;
    "$root"/*|"$root") echo "展開先はdatasets/配下か、リポジトリ外にしてください" >&2; exit 2 ;;
  esac
fi
mkdir -p "$resolved"
dest="$resolved"
zip="$dest/PJS_corpus_ver1.1.zip"
if [ ! -f "$zip" ]; then
  # 一時ファイルへ取得してハッシュを確認してから置く(中断・案内ページの混入で壊れた物を残さない)。
  partial="$zip.partial"
  curl -fsSL "https://drive.usercontent.google.com/download?id=${file_id}&export=download&confirm=t" -o "$partial"
  actual="$(sha256sum "$partial" | cut -d' ' -f1)"
  if [ "$actual" != "$expected" ]; then
    rm -f "$partial"
    echo "SHA-256が一致しません: $actual (期待 $expected)" >&2
    exit 1
  fi
  mv "$partial" "$zip"
fi
actual="$(sha256sum "$zip" | cut -d' ' -f1)"
if [ "$actual" != "$expected" ]; then
  echo "既存のzipのSHA-256が一致しません。削除して再実行してください: $zip" >&2
  exit 1
fi
unzip -q -o "$zip" -d "$dest/extracted"
echo "OK: $dest/extracted (sha256 $actual)"
