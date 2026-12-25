# #58 過去PRバックログの完了確認と残件整理 設計

> 状態: 残件の棚卸し済み（2026-12-25時点）。open PRは0件。閉じた未統合PRは7件あり、いずれも未処理。統合・closeは未実施。
> 親: [設計書索引](README.md)。関連: [協働ルール](../collaboration.md)、[実装チェックリスト](../implementation_checklist.md)
> 最終確認日: 2026-12-25

## 要約

- 対象は `tomiya7688/Open_karaoke` の PR 全218件（merged 211件、closed-unmerged 7件、open 0件）。
- 閉じた未統合PRのうち、Issue の完了条件に照らして残件として扱うものは **7件**。
- 内訳は、統合候補が1件（#77）、重複の確認後に close する候補が6件（#61・#62・#63・#30・#79・#111）。
- 優先順は #77、#61、#62、#63、#30 の順。#77 だけが main に無いコードを含む。
- 本書は棚卸しと次の処理の指定だけを行う。コード・既存設計書は変更しない。

## 目的

Issue #58 の完了条件「PRバックログが処理待ちの山ではなく、全件が状態管理された状態」を満たすため、閉じた未統合PRのうち Issue の未完了項目を含むものを突き合わせ、残件の一覧と次の処理を1か所に残す。

## 受入条件（Issue から転記・要約）

- 旧滞留PRについて、完了・クローズ理由・元Issueの要求が残っていないか確認する。
- openのまま残るPRには、残っている理由と次のアクションを明記する。
- 不要・重複・陳腐化したPRは、差分を確認したうえで理由付きで close する。
- 本Issueを閉じるかどうかを判断する。

## 非目標

- コードの変更、テストの追加、既存PRのマージや close の実行（次作業で行う）。
- マージ済みPR（211件）の後続項目の全件洗い出し。後続項目の正本は各設計書と [実装状況](../current_status.md) とし、本書では扱わない。
- 外部AIレビューの実施。

## 調査方法

1. `gh api repos/tomiya7688/Open_karaoke/pulls?state=all&per_page=100`（ページング）で PR 218件の状態・本文を取得した。`gh` の porcelain（`gh pr` / `gh issue`）は GraphQL を使うため利用しない。
2. 閉じた未統合PR（closed かつ merged_at なし）7件を抽出した。
3. 各PRの内容が main に存在するかを、対象ファイルの存在（`python/src/...`、`docs/...`、`scripts/...`）と、PR の head ブランチが main の祖先かどうかで確認した。ブランチは古い基点のため、祖先判定とファイル差分だけでは決まらない箇所は、機能の存在で判断した。
4. PR本文中の「未検証」「後続」等の記述は、マージ済みPRだけで約180件あった。本書では扱わず、非目標とした。

## 残件一覧

「判定案」は次作業での推奨処理である。最終判断は差分確認の後に行う。

| PR | 内容 | main の現状（根拠） | 残件 | 判定案 |
|---|---|---|---|---|
| tomiya7688/Open_karaoke#77 | Job結果の匿名集計契約（#18.6c1、head: `feat/issue-18-job-summary`） | main に job_summary 相当のモジュールは無い。集計は tomiya7688/Open_karaoke#117 の `job_benchmark.py`（`format_version` 1）が担う | 単一Jobの版付き集計契約（入力と識別子を含まない集計、件数・率・時間の整合検証）が main に無い。#117 と重なる範囲の確認が必要 | 統合候補。#117 との差分を比較し、不足分だけを新PRで統合する。重複部分は捨てる |
| tomiya7688/Open_karaoke#61 | 注釈と音源 snapshot の束縛（#42.2） | `python/src/open_karaoke_analysis/dataset_manifest.py` に歌詞注釈の検証（`reference_segments` 等）がある。PR本体は古い基点のブランチ | 機能の重複を確認する必要がある | 差分確認の後 close（重複） |
| tomiya7688/Open_karaoke#62 | 歌詞参照区間の検証（#42.3） | 同上。`_lyrics_payload` で区間の ID・時刻順・境界を検査している | 同上 | 差分確認の後 close（重複） |
| tomiya7688/Open_karaoke#63 | 私有歌詞データの CER/WER 集計（#42.4） | `python/src/open_karaoke_analysis/lyric_dataset_report.py` と `python/tests/test_lyric_dataset_report.py` がある | 同上 | 差分確認の後 close（重複） |
| tomiya7688/Open_karaoke#30 | 切替可能な F0 検出器とアンサンブル融合（Closes #9） | `pitch_detectors.py`、`pitch_fusion.py` がある。#9 は closed | 機能は main にある。PR を閉じる判断が未実施 | 差分確認の後 close（重複。#9 は closed のまま） |
| tomiya7688/Open_karaoke#79 | 継承の禁止境界とレビュー原則（コーディング規約） | `docs/coding_rules.md` の「継承の共通規約」に反映済み（tomiya7688/Open_karaoke#78 で統合） | 残件なし | close（重複） |
| tomiya7688/Open_karaoke#111 | Issue 編集の対応表と宣言コメントCI（#106） | `docs/implementation_navigation.md`、`docs/closed_issue_coverage.md`、`scripts/check_declaration_comments.py` がある（tomiya7688/Open_karaoke#139 で統合） | 残件なし | close（重複） |

### 件数

- 残件: 7件（PR単位）。
- 統合候補: 1件（#77）。
- close候補（差分確認後）: 6件（#61、#62、#63、#30、#79、#111）。ただし #79 と #111 は main での反映を確認済みのため、差分確認は軽く済む。

## 設計

### 処理の順序

1. #77 を先に処理する。#117 との差分を比較し、残す部分と捨てる部分を決める。
2. #61、#62、#63 を一組として、main の `dataset_manifest.py` と `lyric_dataset_report.py` の挙動と、各PRの検査項目を照合する。欠けた検査が無ければ close する。
3. #30 を、`pitch_detectors.py` と `pitch_fusion.py` の検出器と融合の要件と照合して close する。
4. #79、#111 は反映先のファイルを確認したうえで close する。
5. 全件の処理後、#58 の完了条件（処理待ちの山が無い）を確認して Issue を閉じる。

### 処理の規則

- 差分を確認せずに機械的に close しない（Issue #58 の処理ルール）。
- close の理由は、重複先の PR または main 上のファイルを書く。
- 統合する場合は、最新 main から新しいブランチを作る（[協働ルール](../collaboration.md)）。

## 実装スライス

本Issueは実装を伴わない。次の1スライスだけを次作業で行う。

- S1: #77 と #117 の差分比較。結果を本書の表へ反映する。
- S2: 重複の close（#61、#62、#63、#30、#79、#111）。各 close コメントに重複先を書く。
- S3: S1 の結果に従い、統合が必要な部分の新PR。CI と自己レビューの後に統合する。

## 触るファイル

- `docs/design/issue-58-pr-backlog.md`（本書）
- `docs/design/README.md`（#58 の行から本書へのリンク）

## 守る規則

- PR番号は `tomiya7688/Open_karaoke#番号` 形式で書く。
- トークン・認証情報・個人情報は書かない。
- 本書の内容は、GitHub の状態が変わったら同じ作業で更新する。

## 未決事項

- 旧滞留PR4件（Issue本文の「起票時のopen PR 4件」）の番号が本文に無い。本書は閉じた未統合PR7件を対象とした。4件が特定できない場合、Issue本文の記録を補う必要がある。
- #77 を統合するか、#117 に吸収して close するかは、S1 の比較結果で決める。
- マージ済みPR（211件）の後続項目の一覧化は、本書の範囲外とした。必要なら別Issueとして扱う。
- 「マージ済みPRのCIが成功していること」（Issue の完了条件）は、本書では確認していない。Unverified とする。
