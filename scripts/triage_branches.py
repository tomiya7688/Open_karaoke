"""リモートブランチとオープン PR の状態を分類して高速に一覧表示する。"""

import argparse
import json
import subprocess
import sys


def run(cmd):
    """コマンドを実行して標準出力を文字列で返す。"""
    return subprocess.check_output(cmd, text=True, encoding="utf-8", errors="replace")


def show_prs():
    """オープン PR の変更ファイルと CI 状態を表示する。"""
    raw = run([
        "gh",
        "pr",
        "list",
        "--state",
        "open",
        "--json",
        "number,headRefName,mergeable,reviewDecision,statusCheckRollup,files,additions,deletions,title",
        "--limit",
        "100",
    ])
    prs = sorted(json.loads(raw), key=lambda x: x["number"])
    print(f"=== OPEN PRs ({len(prs)}) ===", flush=True)
    for p in prs:
        checks = p.get("statusCheckRollup") or []
        fails = [
            c.get("name", "?")
            for c in checks
            if c.get("conclusion") in ("FAILURE", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED")
        ]
        pend = sum(1 for c in checks if c.get("status") != "COMPLETED")
        ok = sum(1 for c in checks if c.get("conclusion") == "SUCCESS")
        files = [f["path"] for f in p.get("files", [])]
        fstr = ", ".join(files[:3]) + (f" (+{len(files) - 3})" if len(files) > 3 else "")
        ci = f"FAIL({len(fails)}: {','.join(fails[:2])})" if fails else f"PASS({ok})"
        if pend:
            ci += f"+PEND({pend})"
        rev = p.get("reviewDecision") or "-"
        print(
            f"#{p['number']:3d} | {p['mergeable']:9s} | {ci:28s} | rev={rev:16s} | +{p['additions']}/-{p['deletions']} | {p['headRefName']} | {p['title']} -> [{fstr}]",
            flush=True,
        )


def classify_branches():
    """未マージリモートブランチを過去の PR 状態と照合して分類する。"""
    unmerged_raw = run([
        "git",
        "for-each-ref",
        "--no-merged=origin/main",
        "--format=%(refname:short)|%(committerdate:short)|%(subject)",
        "refs/remotes/origin/",
    ]).splitlines()
    unmerged = [
        line for line in unmerged_raw if line.strip() and not line.startswith("origin/HEAD|")
    ]

    all_prs_raw = run([
        "gh",
        "pr",
        "list",
        "--state",
        "all",
        "--json",
        "number,headRefName,state,title",
        "--limit",
        "500",
    ])
    prs_by_branch = {}
    for p in json.loads(all_prs_raw):
        prs_by_branch.setdefault(p["headRefName"], []).append(p)

    buckets = {"OPEN_PR": [], "MERGED_PR": [], "CLOSED_PR": [], "NO_PR": []}
    for line in unmerged:
        parts = line.split("|", 2)
        short = parts[0].removeprefix("origin/")
        date = parts[1] if len(parts) > 1 else ""
        subj = parts[2] if len(parts) > 2 else ""
        linked = prs_by_branch.get(short, [])
        if any(p["state"] == "OPEN" for p in linked):
            tag = "OPEN_PR"
        elif any(p["state"] == "MERGED" for p in linked):
            tag = "MERGED_PR"
        elif linked:
            tag = "CLOSED_PR"
        else:
            tag = "NO_PR"
        pr_refs = ",".join(f"#{p['number']}({p['state'][0]})" for p in linked[:3])
        buckets[tag].append((date, short, pr_refs, subj))

    print(
        f"\n=== UNMERGED REMOTE BRANCHES ({len(unmerged)}) ===",
        flush=True,
    )
    for tag in ("OPEN_PR", "MERGED_PR", "CLOSED_PR", "NO_PR"):
        items = sorted(buckets[tag], reverse=True)
        print(f"\n[{tag}] count={len(items)}", flush=True)
        for date, short, pr_refs, subj in items:
            ref_info = f" [{pr_refs}]" if pr_refs else ""
            print(f"  {date} | {short}{ref_info} | {subj}", flush=True)


def show_fails():
    """失敗しているオープン PR のジョブとエラー要点を表示する。"""
    raw = run([
        "gh",
        "pr",
        "list",
        "--state",
        "open",
        "--json",
        "number,headRefName,headRefOid,statusCheckRollup,title",
        "--limit",
        "100",
    ])
    prs = sorted(json.loads(raw), key=lambda x: x["number"])
    for p in prs:
        checks = p.get("statusCheckRollup") or []
        fails = [
            c
            for c in checks
            if c.get("conclusion") in ("FAILURE", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED")
        ]
        if not fails:
            continue
        oid = (p.get("headRefOid") or "")[:7]
        print(f"\n=== PR #{p['number']} ({p['headRefName']} @ {oid}): {p['title']} ===", flush=True)
        seen_runs = set()
        for f in fails:
            url = f.get("detailsUrl") or ""
            print(f"  FAIL: {f.get('workflowName', '')} / {f.get('name', '')} | {url}", flush=True)
            if "/actions/runs/" in url:
                run_id = url.split("/actions/runs/")[1].split("/")[0]
                if run_id not in seen_runs:
                    seen_runs.add(run_id)
                    try:
                        log = run(["gh", "run", "view", run_id, "--log-failed"])
                        err_lines = [
                            ln
                            for ln in log.splitlines()
                            if any(k in ln for k in ("error", "ERROR", "FAIL", "Error:", "failed", "panicked"))
                        ]
                        for ln in err_lines[:8]:
                            print(f"    LOG: {ln[:180]}", flush=True)
                    except subprocess.CalledProcessError:
                        print(f"    LOG: (failed to fetch run {run_id})", flush=True)


def main():
    """CLI 引数に応じて棚卸しを実行する。"""
    parser = argparse.ArgumentParser(description="Open_karaoke PR/ブランチ棚卸し")
    parser.add_argument("--prs", action="store_true", help="オープン PR を詳しく表示")
    parser.add_argument("--branches", action="store_true", help="未マージブランチを分類表示")
    parser.add_argument("--fails", action="store_true", help="CI 失敗 PR の詳細とエラーログを表示")
    args = parser.parse_args()
    if not args.prs and not args.branches and not args.fails:
        args.prs = True
        args.branches = True
    if args.prs:
        show_prs()
    if args.branches:
        classify_branches()
    if args.fails:
        show_fails()
    return 0


if __name__ == "__main__":
    sys.exit(main())
