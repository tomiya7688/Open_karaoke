---
name: open-karaoke-efficient-dev
description: Open Karaoke で PR 整理・リモートブランチ統合・不足機能の実装を低使用量かつ高速に進めるための標準手順。
---

# Open Karaoke 効率的開発手順（Gemini / Antigravity）

## 1. 開始・現状把握（1ターンで完結）

```powershell
git fetch --prune
python scripts/triage_branches.py --prs
gh issue list --state open --limit 30 --json number,title,labels
```

- 共有 checkout (`E:\projects\Open_karaoke`) は同期・確認のみとし、編集は `E:/projects/worktrees/<topic>/Open_karaoke` で行う。
- テスト実行時に一時ディレクトリが必要な場合は `$env:TMP="E:\temp"; $env:TEMP="E:\temp"` を設定し、C ドライブの使用を避ける。

## 2. PR・ブランチ整理の優先順

1. **CI 全 PASS かつコンフリクトなし**: 依存順を確認して `gh pr merge <N> --squash --delete-branch` で速やかに統合する。
2. **不要・重複・ツール固有の過剰制約**: 理由コメントを付けて `gh pr close <N> --delete-branch` する。
3. **コンフリクトのみ**: worktree で `git merge origin/main` → 競合箇所だけ解消 → 関連テスト → push → CI 通過後にマージ。
4. **CI 失敗**: `python scripts/triage_branches.py --fails` でエラー要点のみ抽出し、原因（古い main ベース / clippy / テスト不具合）を特定して修正する。
5. **残骸リモートブランチ**: `python scripts/triage_branches.py --branches` で `MERGED_PR` / `CLOSED_PR` を識別し、未統合変更が無いことを確認して整理する。

## 3. 機能実装の最短ループ

1. `docs/implementation_navigation.md` と対象 `docs/design/issue-<N>-*.md` の該当節だけを読む。
2. 変更範囲のテストと `scripts/check_declaration_comments.py`（および `ruff` / `cargo fmt --check` / `dotnet format --verify-no-changes`）だけを実行する。
3. 設計書・JSON-like 宣言コメント（新規・変更した型/関数/メソッド）を同一 PR で更新する。
4. `gh pr create` → CI 完了を待って `gh pr merge --squash --delete-branch` → `git worktree remove` で後片付け。
