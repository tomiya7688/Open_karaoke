---
name: open-karaoke-cloud-workflow
description: Open Karaokeをクラウドで「設計→実装→評価→レビュー→PR→マージ」まで1つの流れで進める手順。作業単位は追加+削除で約5000行（4000〜6000行の帯）を目安にし、足りなければ次の作業や既存部分の改良をまとめ、多ければ分けて、単位ごとに1つのPRにする。「次」「〜を進めて」と言われたら最初に使う。
---

# Open Karaoke クラウド作業ワークフロー

目的: 1回の依頼から、設計・実装・評価・レビュー・PRまでを、このskillだけで進める。読む量と1回の更新量を抑える。

正本は、規則が `AGENTS.md`、編集箇所が `docs/implementation_navigation.md`、設計書が `docs/design/README.md`。このskillは手順だけを書く。ローカルPC（`E:/`、外部レビューCLI、共通キュー）の手順は使わない。

## 0. 入口の判断

- 「次」は、今の目標に沿って、次の作業単位をコミット可能な状態（テスト通過・設計書更新済み）まで、確認なしで進める指示。
- 対象が指定されていなければ、`docs/implementation_plan.md` の未着手の先頭を選び、選んだ理由を1行で報告する。
- 次の作業を選ぶときは、その作業が約5000行（4000〜6000行）になる範囲を見積もる。小さければ次の作業項目や既存部分の改良をまとめる。大きければ分ける（手順2）。
- 迷ったら既存の設計書と安全側の既定値で進める。破壊的操作・課金・秘密・必須CIの迂回だけは確認する。

## 1. 準備（依頼ごとに1回）

1. `git fetch -q origin && git status -sb`。作業ツリーが汚れていれば、他者の変更は捨てず、確認する。
2. 対象の設計書を開く: `docs/implementation_navigation.md` の該当行 → `docs/design/issue-<N>-*.md`。受入条件を番号で抜き出す。設計書が無い、または契約が決まっていないなら、実装の前に `design-doc` skillで書く。
3. 作業ブランチ: `git switch -C <type>/issue-<N>-<要約> origin/main`。既存ブランチが統合済みなら作り直す。未統合の作業は捨てない。
4. 探索は Grep / Glob で位置を絞り、必要な範囲だけ Read する。広い調査は Explore のサブエージェントに結論だけ返させる。

## 2. 作業単位の大きさ（目安は約5000行）

- **1作業単位 = 追加+削除で約5000行**。帯は **4000〜6000行**。`bash scripts/work_unit.sh` で測る（終了コード0=帯の中、1=4000行未満、2=6000行超）。
- **4000行未満なら増やす**（終了コード1）。次の作業項目を同じ単位にまとめる、または既存部分の改良を足す。例:
  - 次の受入条件・次の関連モジュールを、同じ設計のまとまりとして足す
  - 既存の評価・検査・ドキュメントの改良（古い手順の書換え、テストの補強、重複の整理）を、設計書に候補として書いたうえで足す
  - 足すものは設計書に明記する。行数を埋めるためだけの変更はしない（意味のない整形や生成物で増やさない）
- **6000行超なら分ける**（終了コード2）。分け方の例:
  - 契約（型・API・設計書）と、その最小の実装・テスト
  - 評価（測定ツール・結果の表・設計書の数値）
  - 既存部分の改良や一括の書換え（単独の単位にし、他と混ぜない）
- 単位ごとに手順3を1回ずつ行い、PRを1つ作る。次の単位は、前の単位のマージ後の `origin/main` から始める。
- 作業中に行数が変わったら、`work_unit.sh` で測り直す（未追跡ファイルは `git add -N` するまで数えない）。

## 3. 単位の作業（この順番で）

1. **設計**: `design-doc` skill。契約・失敗経路・受入条件（番号）・評価の方法と合格の条件を書く。設計が変わるなら同じ単位で設計書を更新する。
2. **実装**: 対象ファイルだけを読んで変更する。追加・変更する宣言の直前に日本語のJSON風コメント（`json-like-comment` skill、`docs/coding_rules.md`）。既存コードの一括書換えはしない。
3. **テスト**: 変更範囲の単体テストを書く。受入条件1つにつき最低1つ。
4. **評価**:
   - 必須: `bash scripts/check_ci_local.sh`（整形・宣言コメント・ruff・pytest。Rust/GUIは変更がある時だけ）。
   - 測定が要る単位（精度・時刻・品質）: `references/evaluation.md` の手順。数値は条件・件数・失敗数を添えて設計書とPRへ残す。
5. **行数確認**: `bash scripts/work_unit.sh`。終了コード1（4000行未満）なら、次の作業や既存部分の改良を足して増やす。終了コード2（6000行超）なら単位を分けてから続ける。
6. **レビュー**: `cloud-review` skill（`/code-review` → `code-reviewer` → PR後のCodeRabbit）。証跡表をPRコメントに書く。
7. **完了確認**: `start-finish-checklist` skill（設計書・リンク・整形・テスト・個人情報）。
8. **コミット**: 件名と本文は日本語でよい。本文に作業内容と検証結果を書く。末尾は `Claude-Session: <セッションURL>` のみ。モデル名はコミット・PR・コードに書かない（システムの規則）。
9. **push・PR**:
   - `git push -u origin <branch>`。古いリモートブランチが統合済みなら `--force-with-lease`（履歴は消さない条件のときだけ）。
   - PRは `gh api repos/tomiya7688/Open_karaoke/pulls -f title=... -f head=... -f base=main -F body=@<本文ファイル>`。`gh pr create` はGraphQLで失敗しやすい。
   - 本文は `.github/pull_request_template.md` の見出しに従う。`Verified` に実行したコマンドと結果、`Unverified` に未実測・未確認を書く。末尾は `🤖 Generated with [Claude Code](https://claude.com/claude-code)` とセッションURL。
10. **購読・マージ**: `subscribe_pr_activity` でPRを購読する。CIが全て成功し、`mergeable_state` が `clean`、自己レビューに未解決がなければ、
    `gh api -X PUT repos/tomiya7688/Open_karaoke/pulls/<N>/merge -f merge_method=squash`。
    CIが赤なら原因を直す。テストを消す・スキップする・空コミットで再実行する、はしない。
11. **報告**: 1回だけ短く。作ったもの（PR番号・マージSHA）、数値、未検証、次の単位の候補。

## 4. 文脈と時間の管理

- 文脈が約150kを超えたら `.claude/cloud-rules/HANDOFF.md` に従って引き継ぐ。
- 長い処理（測定・全テスト）は `run_in_background` で実行し、完了通知を待つ。5秒を超える前景の sleep や、確認だけの繰り返しはしない。
- ログは行数を絞って読む（`tail -n`、失敗箇所だけ）。

## 5. 落とし穴（実際に起きたもの）

- `gh pr` / `gh issue` の一部はGraphQLで失敗する。REST（`gh api`）を使う。
- ruffは `==0.17.2` に固定されている。版が違うと結果がCIと食い違う。`ruff --version` を確かめてから整形する。
- 宣言コメント検査（`scripts/check_declaration_comments.py`）は、ファイルを `git add` した後に動く。未追跡ファイルは対象にならない。
- 製品のモデル取得はプロキシを使わないため、評価では `scripts/fetch_alignment_model.sh` で先に置く。
- PJSの音源・モデル・結果JSONはGit管理外（`datasets/`）。コミットしない。数値だけを文書に残す。
- レビューの枠切れや未応答は「省略」と記録し、成功扱いにしない。

## 6. 関連skill

- `design-doc`（設計書）、`json-like-comment`（宣言コメント）、`cloud-review`（レビュー証跡）、`start-finish-checklist`（完了確認）。
- `open-karaoke-issue-loop` と `open-karaoke-dev` はWindows（`E:/`）前提の旧手順。クラウドでは本skillを優先する。
