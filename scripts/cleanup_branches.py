"""MERGED / CLOSED PR に紐づく不要なリモートブランチを安全に一覧表示・削除する。"""

import argparse
import json
import subprocess
import sys


def run(cmd):
    """コマンドを実行して標準出力を文字列で返す。"""
    return subprocess.check_output(cmd, text=True, encoding="utf-8", errors="replace")


def collect_deletable(include_closed=False):
    """origin/main 以外の削除候補リモートブランチを返す。"""
    merged_refs = [
        line.strip().removeprefix("origin/")
        for line in run(["git", "branch", "-r", "--merged", "origin/main"]).splitlines()
        if line.strip() and "->" not in line
    ]
    unmerged_refs = [
        line.strip().removeprefix("origin/")
        for line in run([
            "git",
            "for-each-ref",
            "--no-merged=origin/main",
            "--format=%(refname:short)",
            "refs/remotes/origin/",
        ]).splitlines()
        if line.strip() and line.strip() != "origin/HEAD"
    ]

    all_prs = json.loads(
        run([
            "gh",
            "pr",
            "list",
            "--state",
            "all",
            "--json",
            "number,headRefName,state",
            "--limit",
            "500",
        ])
    )
    prs_by_branch = {}
    for p in all_prs:
        prs_by_branch.setdefault(p["headRefName"], []).append(p)

    protected = {"main", "HEAD"}
    candidates = []
    for name in sorted(set(merged_refs)):
        if name in protected:
            continue
        linked = prs_by_branch.get(name, [])
        if any(p["state"] == "OPEN" for p in linked):
            continue
        candidates.append((name, "ANCESTOR_MERGED"))

    for name in sorted(set(unmerged_refs)):
        if name in protected:
            continue
        linked = prs_by_branch.get(name, [])
        if any(p["state"] == "OPEN" for p in linked):
            continue
        if any(p["state"] == "MERGED" for p in linked):
            candidates.append((name, "SQUASH_MERGED_PR"))
        elif include_closed and linked:
            candidates.append((name, "CLOSED_PR"))

    return candidates


def main():
    """CLI 引数に応じてドライランまたは削除を実行する。"""
    parser = argparse.ArgumentParser(description="マージ済みリモートブランチの一括整理")
    parser.add_argument("--apply", action="store_true", help="実際に origin から削除する")
    parser.add_argument("--include-closed", action="store_true", help="CLOSED PR のみのブランチも含める")
    args = parser.parse_args()

    candidates = collect_deletable(include_closed=args.include_closed)
    print(f"Candidates: {len(candidates)}", flush=True)
    for name, reason in candidates:
        print(f"  [{reason}] {name}", flush=True)

    if not args.apply or not candidates:
        if not args.apply and candidates:
            print("\nDry run only. Pass --apply to delete from origin.", flush=True)
        return 0

    names = [name for name, _ in candidates]
    chunk_size = 25
    failed = []
    for i in range(0, len(names), chunk_size):
        chunk = names[i : i + chunk_size]
        print(f"\nDeleting batch {i + 1}..{i + len(chunk)} ({len(chunk)} branches)...", flush=True)
        res = subprocess.run(["git", "push", "origin", "--delete", *chunk], check=False)
        if res.returncode != 0:
            failed.extend(chunk)
    if failed:
        print(f"Failed to delete some branches in batch: {len(failed)}", flush=True)
        return 1
    print(f"Deleted {len(names)} remote branches.", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
