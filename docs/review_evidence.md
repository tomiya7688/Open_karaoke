# レビュー証跡（PR #292〜#304）

この文書は、単位 b32 で確認した PR #292〜#304 の証跡表を置く。

## 要約

- 対象は 13 件の PR（#292〜#304）。確認日は 2026-12-28（UTC）。
- 差分の要点、宣言コメント検査（`scripts/check_declaration_comments.py`）、Python の `ruff check` と `ruff format --check` を、各 PR の head で確認した。
- 確定した不具合は 0 件。確認事項として、PR #299 の応答書込み時間の制限が未実装である点を記録した（設計書に未実装と明記済み）。
- 外部 AI レビュー（cloud-review の自動実行）と CodeRabbit の結果確認は未実施。PR へのコメントは行っていない。
- 試験（`pytest`・`cargo test`・`dotnet test`）は、この確認では実行していない。試験ありの欄は、差分に試験が含まれるかの確認に留まる。

## 確認方法

1. 各 PR の差分ファイルを `gh api repos/<owner>/<repo>/pulls/<n>/files` で取得し、変更の種類と規模を読んだ。
2. 各 PR の head を一時的に detached checkout し、`python3 scripts/check_declaration_comments.py --base <merge-base> --head HEAD` を実行した。
3. 変更された Python ファイルに `ruff check` と `ruff format --check` を実行した（終了コード 0 を確認）。
4. 差分に、ソース変更に対応する試験ファイルの変更または新規追加があるかを確認した。

## 証跡表

| PR | 差分の要点 | 宣言コメント検査 | ruff（Python） | 試験の有無 | 指摘 | 未実施 |
|---|---|---|---|---|---|---|
| #292 | docs 2 件（lyric_alignment.md、pjs_timing_calibration.md） | 対象 0 件・PASS | 対象外 | 対象外（文書のみ） | なし | 外部AIレビュー、CodeRabbit |
| #293 | docs 1 件（licensed_corpus_candidates.md の 2 行） | 対象 0 件・PASS | 対象外 | 対象外（文書のみ） | なし | 外部AIレビュー、CodeRabbit |
| #294 | repair_planner.py（+38/-3）、test_repair_planner.py（+27）、設計書 | 対象 1 件・PASS | check 0・format 0 | あり（test_repair_planner.py） | なし | 外部AIレビュー、CodeRabbit、pytest |
| #295 | model_install.py（+53）、test_model_install_fake.py（+89/-1）、設計書 | 対象 1 件・PASS | check 0・format 0 | あり（test_model_install_fake.py） | なし | 外部AIレビュー、CodeRabbit、pytest |
| #296 | core/tests/live_scoring.rs（+38、試験のみ）、設計書 1 行 | 対象 0 件・PASS | 対象外（Rust） | 試験の追加のみ | なし | 外部AIレビュー、CodeRabbit、cargo test |
| #297 | ScoreSummaryModel.cs（+27/-6）、ScoreSummaryModelTests.cs（+6/-1） | 対象 1 件・PASS | 対象外（C#） | あり（ScoreSummaryModelTests.cs） | なし | 外部AIレビュー、CodeRabbit、dotnet test |
| #298 | 設計書のみ（issue-14-realtime-scoring.md、+10） | 対象 0 件・PASS | 対象外 | 対象外（文書のみ） | なし | 外部AIレビュー、CodeRabbit |
| #299 | core の http_server.rs（新規 185 行）、session.rs（+77/-6）、lib.rs、main.rs、Cargo.toml、Cargo.lock、docs | 対象 4 件・PASS | 対象外（Rust） | あり（http_server.rs 内の接続上限・header 受信の試験、session.rs の本文受信の試験） | 確認事項 1 件（後述） | 外部AIレビュー、CodeRabbit、cargo test・clippy |
| #300 | alignment_repair.py（+90/-1）、repair_planner.py（+38/-3）、test_repair_planner.py（+27）、test_repair_wiring.py（新規 146 行）、docs | 対象 2 件・PASS | check 0・format 0（4 ファイル） | あり | なし | 外部AIレビュー、CodeRabbit、pytest |
| #301 | CoreApiClient.cs（+58/-98）、CoreApiRules.cs（新規 374 行）、CoreApiRulesTests.cs（新規 149 行）、Program.cs | 対象 2 件・PASS | 対象外（C#） | あり（CoreApiRulesTests.cs） | なし | 外部AIレビュー、CodeRabbit、dotnet test |
| #302 | karaoke_session_api.rs（+5/-4）、core/tests/karaoke_session_api.rs（+52）、設計書 | 対象 1 件・PASS | 対象外（Rust） | あり（core/tests） | なし | 外部AIレビュー、CodeRabbit、cargo test |
| #303 | docs 1 件（current_status.md） | 対象 0 件・PASS | 対象外 | 対象外（文書のみ） | なし | 外部AIレビュー、CodeRabbit |
| #304 | service.py（+104/-1）、model_install の API 試験（新規 115 行）、analysis_service.md、設計書 | 対象 2 件・PASS（実 checkout） | check 0・format 0（4 ファイル） | あり（test_model_install_api.py） | なし | 外部AIレビュー、CodeRabbit、pytest |

## 確認事項と補足

- PR #299（確認事項）: 応答の書込み時間（読まない client）の制限は未実装である。接続数の上限と受信の制限時間だけで抑える設計で、docs の記述も未実装と明記されている。不具合ではなく、後続の作業として扱う。
- PR #304（検査ツールの誤判定）: 作業ツリーを使わない参照モードで宣言コメント検査を実行すると、service.py の 2 件（error_response、shutdown）が誤って FAIL と出た。実 checkout の head で再実行すると PASS した。PR の不具合ではない。

## 未実施

- 外部 AI レビュー（cloud-review の自動実行、CodeRabbit の結果確認）は、この単位では実施していない。PR #292〜#304 はいずれもこの証跡の対象外とし、必要な場合は別の作業で行う。
- 試験の実行（pytest・cargo test・dotnet test）と、Rust の clippy は未実施である。
- PR へのコメントは行っていない。
