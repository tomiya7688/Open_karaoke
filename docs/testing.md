# Quality Evaluation and CI

## この文書の読み方

機能を実装する際は、その機能の**再現可能な自動テスト/Evaluator**も用意する。
ただし、CIのgreen表示には複数の意味があるため、下記の段階を混同しない。

1. **Contract / static checks**: コード、API、保存形式、キャンセルなどが仕様通りか。
2. **Synthetic regression**: 手製の波形・タイムラインで数値処理が期待通りか。
3. **Real-model smoke**: 実際のモデル重みを読み、推論と入出力が動くか。
4. **Real-singing accuracy**: 非公開の手元の人声/合成歌唱(配布しない)・正解歌詞・正解譜面に対する精度。
5. **Release evaluation**: 店舗利用を想定したWindows実機、遅延、長時間稼働、配布物・依存ライセンスの検査。

**現時点で1〜3の検証コード・workflowがあることは、4〜5の合格を意味しない。**
実装ごとの未検証範囲は [現在の実装状況](current_status.md) に集約する。

## CIの入り口

| Workflow | 対象 | 確認するもの |
|---|---|---|
| [CI](../.github/workflows/ci.yml) | push/PR等 | Rust/Python lint・format・テスト、Core/Pythonプロセス統合、Avaloniaビルド、依存inventory |
| [Distribution provenance](../.github/workflows/distribution.yml) | push/同一repo PR/手動 | 配布候補（Core/GUI zip、wheel/sdist）のSHA-256 manifest、Artifact Attestation生成・検証、改ざん拒否（Authenticode署名は未実施） |
| [Audio clock synthetic evaluator](../.github/workflows/ci.yml) | 同じCIのRust test後 | sample-level drift/latency/epoch契約を数値レポートへ出力（物理機材は未計測） |
| [Stem model integration](../.github/workflows/stem-model.yml) | 該当PR/手動 | UMX-HQの重み・推論・cacheとsynthetic smoke |
| [Lyric transcription](../.github/workflows/lyric-model.yml) | 該当PR/手動 | Whisper関連contract・実モデルsmoke |
| [Lyric alignment](../.github/workflows/alignment-model.yml) | 該当PR/手動 | 日本語CTCのcontract・実モデルsmoke |
| [Pitch regression](../.github/workflows/pitch-regression.yml) | 該当PR/手動 | YIN/NACFの合成F0精度・合議 |
| [Vocal Event regression](../.github/workflows/vocal-event-regression.yml) | 該当PR/手動 | 合成注釈境界のprecision/recall/F1 |
| [Note generation regression](../.github/workflows/note-regression.yml) | 該当PR/手動 | 合成採点ノートのpitch F1・onset/offset等 |
| [Release gate](../.github/workflows/release-gate.yml) | 手動のみ | 全blockingがpass以外はjob失敗。実データが無い間は常にunverifiedで失敗 |

Path filterがあるworkflowは**全変更で必ず走るわけではない**。変更したファイルと各workflowのトリガー、対象コミットの実行結果を確認する。
この文書はCIの実行成功を報告するものではない。

## 機能別指標

| 機能 | 主な指標 | 実データ評価の前提 |
|---|---|---|
| Stem Separation | SI-SDR、分離後SDR等 | 正解vocals/accompanimentのある音源 |
| 歌詞認識 | CER/WER、幻覚/反復 | 正解歌詞・音声・言語/ジャンル情報 |
| Alignment | mean/p95境界誤差、coverage | 人手で付与した時間境界 |
| Pitch | cent誤差、voicing、octave error | 正解F0/voicing |
| Vocal Event | 境界precision/recall/F1 | 注釈済みnote・lyric境界 |
| Score Generation | note F1、onset/offset誤差、octave error | 人手検証した理想譜面 |
| Audio clock | 48kHz整数sampleの最大誤差、stale epoch拒否、補正品質 | 実機loopbackによるroundtrip p95、clock drift、seek等の検証 |
| Realtime Scoring | cent・タイミングずれに対する単調性、人手評価相関 | マイク歌唱・機材遅延・基準譜面 |
| Commercial release | 依存ライセンス・同梱重み・長時間稼働 | 実配布バイナリ、実機、非公開の実曲 |

CI上の合成fixture閾値はアルゴリズム回帰防止用であり、店頭利用できる品質の合格閾値ではない。
機能ごとの確定済みコマンドと個別制約は[Stem](stem_separation.md)、
[ASR](lyric_transcription.md)、[Alignment](lyric_alignment.md)、
[Pitch](pitch_analysis.md)、[Vocal Events](vocal_events.md)、
[Score Generation](score_generation.md)に記載する。

## 開発者向けの実行

Windows PowerShell 7.4+、依存インストール後にリポジトリ直下から:

```powershell
./scripts/check.ps1
./scripts/dependency-inventory.ps1
```

Linux用のcontract checksや実モデルworkflowは対応するGitHub Actionsを参照する。
依存inventoryはライセンス審査の**入力情報**であり、生成しただけで全依存の利用・再配布条件を法的に確認できたことにはならない。

## Evaluatorの出力契約

各Evaluatorは結果メトリクス、利用データ/モデルのバージョンまたは識別情報、
品質閾値が適用されたかどうか、pass/failを追跡できる形で保存する。

現在、個別EvaluatorのJSONはそれぞれの仕様で定義されており、**全Evaluatorで同一JSON schemaが強制されているわけではない**。
共通フォーマットとベースライン比較の統合は [Issue #18](https://github.com/tomiya7688/Open_karaoke/issues/18) の対象。

#18.1では歌詞 Evaluator に任意の集計サマリー出力を追加する。既存の `--output` は詳細 JSON を保存する。サマリーを出す場合は `--summary-output` と、`--dataset-id`、`--dataset-version`、`--model-name`、`--model-version`、`--evaluation-kind synthetic|real_singing` をすべて指定する。

サマリーは `format_version: 1` と次の項目を持つ。参照歌詞・予測歌詞・sample ID は含まない。

| 項目 | 意味 |
|---|---|
| `dataset.id` / `version` | 実行者が指定したデータ名と版 |
| `dataset.sha256` | 予測も含む入力 JSON の生バイトの SHA-256。入力の追跡用 |
| `dataset.reference_sha256` | ID と未正規化の参照歌詞の集合の SHA-256。予測が変わっても同じ参照集合を識別する |
| `model` / `evaluation_kind` | 自己申告のモデル名・版と評価種別 |
| `evaluator` / `configuration` | 評価器の版、正規化、CER の空白処理、WER の分割方法 |
| `metrics` / `gate` | CER/WER、集計カウント、閾値の有無・値・判定 |

参照集合hashは、ID順に整列した `[id, reference]` の配列を `ensure_ascii=True, separators=(",", ":")` でJSON化し、ASCII化したバイト列の前に `open-karaoke-lyric-reference-v1` と NUL を付けて計算する。ID省略時は詳細評価と同じ配列位置の文字列を使うため、明示IDのある行の並べ替えは同じhash、ID省略時の異なる参照の並べ替えは異なるhashになる。旧 version 1 サマリーや既存の関数呼び出しは `reference_sha256` を持たないことがあり、その結果だけでは参照集合の一致を確認できない。

サマリーの `detail_sha256` は、同時に書いた詳細 JSON の生バイトの SHA-256。詳細→サマリーの順に置き換えるが、2ファイルの置き換えは不可分ではなく、途中の失敗で「新しい詳細+古いサマリー」が残り得る。読み手は `evaluation_summary.verify_detail_binding(summary, 詳細のバイト列)` で不一致を検出し、不一致または `detail_sha256` なし（旧形式）なら組として扱わない。詳細には、サマリー(`detail_sha256`を除く)のSHA-256を `summary_binding_sha256` として埋めて相互に束ねるため、詳細の入力が同一でメタデータだけ異なる再実行の途中失敗でも古いサマリーを検出できる(`verify_detail_binding` が両方向を検査する)。失敗注入テストは `python/tests/test_evaluation_summary.py`。

モデル間比較では参照集合hashだけでなく、データ名・版、評価種別、評価器と正規化設定の一致も確認する。音源の一致や権利、注釈品質はこのhashでは確認しない。`real_singing` も実行者の申告値である。詳細 JSON と入力データは権利条件に従って非公開で扱う。

例: `python -m open_karaoke_analysis.lyric_evaluator pairs.json --output artifacts/lyrics/detail.json --summary-output artifacts/lyrics/summary.json --dataset-id local-set --dataset-version v1 --model-name asr --model-version snapshot-1 --evaluation-kind real_singing`

GUIなしでのCI実行はJob APIまたは既存のEvaluator CLIによって可能にする。現在の評価器の多くは保存済みartifact/fixtureを直接読み込むCLIであり、必ずJob APIを呼ぶ実装ではない。

### 歌詞CERの回帰判定（#18.3）

`python -m open_karaoke_analysis.lyric_regression baseline.json candidate.json --output artifacts/lyrics/regression.json --max-cer-increase 0.01` は共通サマリーを比較する。許容する CER 増分は既定で0。集計カウントの整数比と許容値の十進表示を使って境界を判定する。モデル名・版と入力全体のhashは異なってよいが、データ名・版・参照集合hash、評価種別、評価器・正規化設定、参照文字/単語数は一致が必要。参照hashのない旧サマリー、未知の項目や版、率と集計の不整合、null CER、負値/非有限の許容値は拒否する。入力は各64KiB以内、重複JSONキーは不可。

終了コードは0が合格、1が回帰または候補の既存絶対品質ゲートの不合格、2が不正入力・比較不能・I/Oエラー。比較が成立すれば不合格でも集計JSONを保存し、双方のモデル版・入力hash、CERと増分・許容値・判定を残す。入力と同じ出力先は拒否する。WER等の回帰、baselineの自動更新、Job API runner、公開CIへの実データ集計のアップロードは後続単位。

合成歌詞CERの固定baseline比較と集計artifact保存は [#18.4のCI手順](lyric_ci.md) を参照する。実歌唱評価・Job API runnerの完了とは分ける。

### 評価結果JSONの精度ゲート（#18.7）

`python -m open_karaoke_analysis.threshold_gate result.json spec.json [--baseline baseline.json] [--output verdict.json]` は、任意の評価器が出力したJSONを閾値と baseline で判定します。指標はドット区切りの経路（例: `ensemble.median_abs_cents`、`aggregate.note.f1`）で指定するため、評価器の出力形式は変えずに接続できます。

定義ファイルは次の項目を持ちます。

| 項目 | 意味 |
|---|---|
| `format_version` | 1 のみ |
| `expect` | 結果と baseline が一致すべき値（データ名・版など）。文字列・整数・真偽値を型も含めて比較します |
| `metrics` | 経路ごとの絶対閾値 `{"max": x}` または `{"min": x}`（1件以上） |
| `regression` | 任意。経路ごとの `{"max_increase": x}` または `{"max_decrease": x}`。`--baseline` と必ず組で指定します |

終了コードは、0 が合格、1 が閾値外・回帰・値の欠落や非数（`unverified`）・`expect` の不一致、2 が入力や定義の不正です。入力は各1MiB以内で、重複キーは不可です。判定JSONは `format_version`、`kind: accuracy_gate`、`passed`、`metrics`、`failing`、`unverified`、`regressed`、`mismatched` を持ちます。

通常CI（`ci.yml`）は、合成ピッチ評価の結果を [定義](../python/tests/fixtures/accuracy_gate_pitch.json) と [baseline](../python/tests/fixtures/accuracy_gate_pitch_baseline.json) で判定し、判定JSONを artifact に保存します。baseline と閾値の更新は、差分と理由をPRで確認して行います。自動上書きはしません。これは合成音の回帰防止であり、実歌唱の品質合格ではありません。実モデルを使う精度CIと実データの閾値校正（#42）は未実施です。

## 1.0.0 Release Evaluation（未完了）

正式リリース前に以下を評価する:

- 実際の音源から歌詞/譜面を生成したときの精度と再現性
- 入力音質・ジャンル・歌手・合成歌唱による差
- マイク入力、再生と表示、音声同期、遅延補正
- USB機材抜き差し、長時間連続稼働、復旧
- Windows配布物の同梱ランタイム/モデル/ライセンス・NOTICE
- ユーザーによる手直しなしでの利用率

評価領域・指標・証拠・担当Issueの表とreport.json契約、実機評価手順は[Release Evaluation](release_evaluation.md)に定義する（定義のみで、合格の記録ではない）。

合格基準値は非公開の実評価セットで校正し、計測結果と判定根拠をリリースに紐付ける。
未評価項目を「合格」と記載しない。詳細は [Issue #19](https://github.com/tomiya7688/Open_karaoke/issues/19)。
