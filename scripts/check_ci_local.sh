#!/usr/bin/env bash
# CIと同じ検査をbashで実行する(`pwsh`が無いクラウド環境向け。`check_local.ps1`の代替)。
# 変更ファイルから必要な検査だけを選び、PASS/FAIL/SKIPを1つの要約で出す。FAILがあれば終了コード1。
# 使い方: bash scripts/check_ci_local.sh [--all] [--base origin/main]
# 補足: ローカルのclippyはCIの`stable`より新しい場合があり、mainに元からある指摘が出ることがある。
#       そのためclippyは「今回の変更行に出た指摘」だけをFAILとし、他は件数をNOTEに出す。
#       `-D warnings`を付けないのは、mainの既存指摘でlibが止まり、結合テスト等の後続ターゲットが
#       検査されなくなる(=指摘を見逃す)のを避けるため。
set -u
cd "$(git rev-parse --show-toplevel)"
# このスクリプトが置かれた checkout のルート(worktree ごとに異なる)。
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BASE=origin/main
ALL=0
while [ $# -gt 0 ]; do
  case "$1" in
    --all) ALL=1 ;;
    --base) shift; BASE="$1" ;;
  esac
  shift
done
git fetch -q origin main 2>/dev/null || true
CHANGED=$(git diff --name-only "$BASE"...HEAD; git diff --name-only; git diff --name-only --cached)
CHANGED=$(printf '%s\n' "$CHANGED" | sort -u | sed '/^$/d')
changed() { [ "$ALL" = 1 ] || printf '%s\n' "$CHANGED" | grep -Eq "$1"; }
FAILS=0
SUMMARY=""
step() { # step <名前> <コマンド...>
  local name="$1"; shift
  if "$@" >"/tmp/ci_local_$$.log" 2>&1; then
    SUMMARY+="PASS  $name"$'\n'
  else
    SUMMARY+="FAIL  $name"$'\n'; FAILS=$((FAILS + 1))
    tail -n 25 "/tmp/ci_local_$$.log" | sed 's/^/      /'
  fi
}
skip() { SUMMARY+="SKIP  $1 (対象の変更なし)"$'\n'; }

step "宣言コメント差分検査" python3 scripts/check_declaration_comments.py --base "$BASE" --head WORKTREE

if changed '^python/|^pyproject'; then
  step "ruff check" python3 -m ruff check python
  step "ruff format --check" python3 -m ruff format --check python
  # Python 3.13以降のrootではPath.existsを差し替える既存テストがINTERNALERRORになる(CIは3.12)。
  KEXPR=""
  if python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 13) else 1)'; then
    KEXPR="not test_unreadable_bundle_is_a_problem_not_a_crash"
    SUMMARY+="NOTE  pytest: Python>=3.13のため test_unreadable_bundle_is_a_problem_not_a_crash を除外(UNVERIFIED)"$'\n'
  fi
  # editable install(共有checkout)より先に、実行中のcheckoutの python/src を読ませる。既存のPYTHONPATHは後ろに連結する。
  export PYTHONPATH="$ROOT/python/src${PYTHONPATH:+:$PYTHONPATH}"
  if [ -n "$KEXPR" ]; then step "pytest python/tests" python3 -m pytest python/tests -q -p no:cacheprovider -k "$KEXPR"
  else step "pytest python/tests" python3 -m pytest python/tests -q -p no:cacheprovider; fi
else skip "Python検査"; fi

if changed '^core/|^Cargo\.|^examples/'; then
  step "cargo fmt --check" cargo fmt --all -- --check
  cargo clippy --locked --workspace --all-targets >"/tmp/ci_clippy_$$.log" 2>&1
  # clippyの指摘のうち、今回追加・変更した行(git diff -U0)に出たものだけをFAILにする。
  RESULT=$(python3 - "$BASE" "/tmp/ci_clippy_$$.log" <<'PY'
import re, subprocess, sys
base, log = sys.argv[1], sys.argv[2]
diff = subprocess.run(["git", "diff", "-U0", base + "...HEAD"], capture_output=True, text=True).stdout
diff += subprocess.run(["git", "diff", "-U0", "HEAD"], capture_output=True, text=True).stdout
added, current = {}, None
for line in diff.splitlines():
    if line.startswith("+++ b/"):
        current = line[6:]
    m = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", line)
    if m and current:
        start, count = int(m.group(1)), int(m.group(2) or 1)
        added.setdefault(current, set()).update(range(start, start + count))
hits = re.findall(r"^\s+--> ([^:\n]+):(\d+):\d+", open(log, encoding="utf-8", errors="replace").read(), re.M)
mine = sorted({f"{f}:{n}" for f, n in hits if int(n) in added.get(f, ())})
print(len(hits), " ".join(mine))
PY
)
  TOTAL=${RESULT%% *}
  MINE=${RESULT#* }
  if [ -n "$MINE" ] && [ "$MINE" != "$RESULT" ]; then
    SUMMARY+="FAIL  cargo clippy (変更行の指摘: $MINE)"$'\n'; FAILS=$((FAILS + 1))
  else
    SUMMARY+="PASS  cargo clippy (変更行の指摘なし。全体の指摘${TOTAL}件はNOTE: mainに元からある/CIのstableとの版差の可能性)"$'\n'
  fi
  step "cargo test --workspace --all-targets" cargo test --locked --workspace --all-targets
  step "job_api --ignored" cargo test --locked --test job_api -- --ignored
  step "song_import --ignored" cargo test --locked --test song_import -- --ignored
  step "Cargo.lock 不変" git diff --exit-code -- Cargo.lock
else skip "Rust検査"; fi

if changed '^gui/'; then
  # dotnetは~/.dotnet(dotnet-install.sh)にあることがある。無ければ検査できないことをUNVERIFIEDで残す。
  export PATH="$PATH:$HOME/.dotnet" DOTNET_CLI_TELEMETRY_OPTOUT=1 DOTNET_NOLOGO=1
  if command -v dotnet >/dev/null 2>&1; then
    step "dotnet build (sln)" dotnet build gui/OpenKaraoke.sln --configuration Release -nologo -v:q
    step "dotnet format --verify-no-changes" dotnet format gui/OpenKaraoke.sln --verify-no-changes --no-restore
    step "dotnet run Client.Tests --unit" dotnet run --project gui/OpenKaraoke.Client.Tests --configuration Release --no-build -- --unit
  else
    SUMMARY+="UNVERIFIED  GUI検査: dotnetが無いためbuild/format/--unitを実行していない"$'\n'
  fi
else skip "GUI検査"; fi

printf '\n== check_ci_local 要約 (base=%s) ==\n%s' "$BASE" "$SUMMARY"
rm -f /tmp/ci_local_$$.log /tmp/ci_clippy_$$.log
if [ "$FAILS" -gt 0 ]; then echo "結果: FAIL ($FAILS)"; exit 1; fi
# PASSした commit の tree に印を残す。git push 前の push_guard がこの印を確認する。
STAMP_DIR="$(git rev-parse --git-common-dir)/ci_local_ok"
mkdir -p "$STAMP_DIR" && git rev-parse "HEAD^{tree}" > "$STAMP_DIR/$(git rev-parse "HEAD^{tree}")"
echo "結果: PASS (SKIP/NOTE/UNVERIFIEDはPRのUnverifiedへ)"
