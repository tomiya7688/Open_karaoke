# 現在の実装状況

> 目的: 製品の実装状況と未検証の範囲を、統合済みPRに合わせて一覧する。
> 状態: 文書のみ更新。成功と区別して未検証の項目は`Unverified`と書く。
> 最終確認日: 2026-12-28
>
> コード再確認: 2026-12-28 / `main` `a49a15a2dc916928b90955edd0d5b89ba3987084`（#254〜#285 の統合を反映）。以前の曲登録スナップショットを含む。
>
> ソースとテスト構成のスナップショット。最新の統合・CI結果は対象PRで確認する。
> 既存解析Adapterの項目は以前の監査を引き継ぐ。「実装あり」は実機・配布・実歌唱品質の
> 受け入れ完了とは異なり、今回実曲精度を再評価したという意味ではない。

## コンポーネント別

| 領域 | 現在の状態 | 実装・詳細 |
|---|---|---|
| Rust Core / Job API | メモリ内Job、同時16件・保持512件・JSON64KiB | `core/src/lib.rs`、[Core API](core_api.md) |
| Coreセッション認証 | 起動元stdinパイプから秘密を受け取りBearer認証。単一信頼セッション | `session.rs`、[Desktop session](desktop_session.md) |
| Python子プロセス監視 | 起動・復旧・Core終了時のworker停止あり | `analysis_service.rs`、[Analysis Service](analysis_service.md) |
| 曲データJSON / migration | 実装あり | `song_data.rs`、[Song Format](song_format.md) |
| 入力変換 / 48kHz正規化 | 実装あり。FFmpeg必要、全曲Jobへの接続は未完 | `audio_import.rs`、[Audio Import](audio_import.md) |
| ボーカル分離 | UMX-HQ Adapterあり / 実録評価未完 | `stems.py`、[Stem Separation](stem_separation.md) |
| 歌詞候補生成 | Whisper Adapterあり / 実録評価未完 | `lyrics.py`、[Lyric Transcription](lyric_transcription.md) |
| 歌詞整列・参照歌詞 | 日本語CTC Adapterあり。行末の終了を延ばす任意オプション（既定無効、#277）、根拠の無い末尾フレームを除く任意オプション（既定無効、#228、実データ未評価）と行末診断スクリプト（#255）あり / 実録評価未完 | `alignment.py`、[Lyric Alignment](lyric_alignment.md) |
| GPU優先推論 | `device=auto`（cuda可ならGPU）とOOM段階フォールバック（縮小→fp32→CPU）を追加 / torchモックの単体テストのみ、このブランチでの実機GPU実行は未確認 | `device.py`、[GPU優先推論](design/gpu-first-inference.md) |
| オフラインF0 | YIN・NACFの切替/合議あり / 実録評価未完 | `pitch.py`、[Pitch Analysis](pitch_analysis.md) |
| Vocal Event | 境界evidence/fusionあり / 未校正 | `vocal_events.py`、[Vocal Events](vocal_events.md) |
| 採点用譜面生成 | 候補生成・DP・観測窓区間変換あり / 実録評価未完 | `notes.py`、[Score Generation](score_generation.md) |
| 1.0.0 Release Evaluation | 評価表・report.json契約・集約判定・実機手順書・校正手順と台帳(未校正)・配布物hash対応検査・手動リリース判定ゲートworkflow(常にunverifiedで失敗)あり / 基準値未校正、実歌唱・実機・配布物の結果は全て未確認(`unverified`) | `release_evaluation.py`、`release-gate.yml`、[Release Evaluation](release_evaluation.md)、#19 |
| 楽曲全体の一括解析 | `audio.import`で原曲をFFmpeg正規化→6段解析→SongBundle/asset一覧。モデルを使わない6段の通し試験（#259）と、`audio.import`の成果物が`analysis.song`の入力になる連鎖の試験（#273）あり | `song.py`、[Full-song analysis](full_song_analysis.md)、#36 |
| 音声込み曲登録・一覧 | 完了済み解析Jobから検査・一括公開、再登録確認、永続化、一覧/詳細APIあり | `song_api.rs` / `song_library/`、[SongStore import](song_import.md)、#36 |
| Rust音声入出力 | 48kHz WASAPI shared・raw mic・bounded ring/WAV feederあり。PCMにepochとsample位置を付与。seek・再開後は旧epochのPCMを無音で出さない（#272） / 実機未検証 | [Audio engine](audio_engine.md)、#12 |
| Clock/latency契約 | 整数変換・不連続観測・旧epoch PCM除外・drift/遅延補正の合成テストあり。統一クロックの契約は設計書化済み（#279、実装は変更なし）。capture側anchorをUnknown遅延で結ぶ関数あり（#254、本番配線は実機ゲートまで未実施） / 物理校正未完 | [Audio clock](audio_clock.md)、#40 |
| Mixer / DSP | 音量・エコー・リバーブ・bypass・飽和制限のサンプル処理あり。エコー遅延変更はクロスフェード。出力callbackへの接続（`render_monitored`、専用マイクtap、lock-free設定）、`GET/PUT /mixer`、GUIの「ミキサー」タブあり。マイクモニタは既定オフ。物理遅延・実機の音は未測定/未検証。Core本体はまだデバイスを開かず、`MixerControl`を共有して接続する | `mixer.rs`、`mixer_control.rs`、`mixer_api.rs`、[Audio engine](audio_engine.md)、#13 |
| 曲の手編集 (#38) | 38.1: 歌詞/ノートの編集コマンド(`EditCommand`/`EditOp`)と検証・適用の純関数`apply_edit`(原子的・決定的、手編集の出自は歌詞`source="manual"`+ノートevidence`edit_origin`、`format_version`不変)。38.2: `SongLibrary::edit_song`が公開済み曲へ編集を原子的に保存(staging組立→ディレクトリ置換、資産はハードリンク共有)し、`base_generation`(=Evidence世代)競合を拒否、下流artifactをinvalidate(再生成されない派生artifactは`valid=false`のまま一覧/再生に残る)。38.3: `PATCH /songs/{id}`（本文`{base_generation,ops}`、409競合/422検証/413サイズ/429書込中、認証・版・no-store共通）。38.4: GUIの「歌詞編集」タブ（`SongEditorViewModel`: Undo/Redo、差分をopへ変換して`PATCH`、409は自動再試行せず競合表示、404/413/422/429を表示、422/413は画面を保存済みへ戻しRedoで復元）。38.5: 行の「試聴」で編集中の区間を#16/#107のCoreセッション経由で再生(`PreviewController`: 区間へseek→play、位置が終端に達したらpauseを1回送る。曲の不一致・セッション無し・シーク拒否では何も再生しない)。実機の音は`Unverified` | `song_edit.rs`、`gui/OpenKaraoke.Client.Tests/EditorTests.cs`、`PreviewTests.cs`、`song_edit.rs`、`core/tests/song_edit_contract.rs`、`song_library/edit.rs`、`core/tests/song_edit_save.rs`、[#38設計](design/issue-38-note-editor.md) |
| 歌唱Session (#107) | 107.1: デバイス非依存の状態機械(状態遷移・冪等性・revision/epoch・stale排除・加点重複除去・上限付きイベント)。107.2: 認証配下のtransport API(状態取得・play/pause/seek/stop・上限付きSSE、デバイス無し)。107.3: `KaraokeSessionController`(曲の読取・device leaseの抽象とfake合成、準備、stream error→interrupt、復旧。`karaoke_controller.rs`)。107.4: `ClockSession`のoutput anchor/遅延較正を提示済み位置の報告へ接続し、snapshotに`clock_quality`(unknown/estimated/measured)を追加(`report_presented_from_clock`、合成テストのみ)。107.3b: 実接続スライス(`karaoke_runtime.rs`): 実`SongLibrary`の伴奏検証(`LibrarySongSource`)、既定出力の排他貸出(`AudioDeviceLeaseProvider`、専用threadでCPAL streamを所有)、play/pause/seek/stopを`AudioIo`・`WavFeeder`・clock epochへ橋渡しする`sync_playback`と20ms周期の`KaraokePump`、`POST /karaoke-sessions`(本文`{song_id}`、409/404/503)、`main.rs`の本番組み立て(mock出力のテストのみ。出力デバイス選択は#110、マイク採点は実機ゲートまで未配線)。C# client（`PlaybackFollower`によるポーリング・transport操作、#16.2、mock Coreのみ）と、SSE購読クライアント（#265、ViewModelからは未接続）は実装済み。SSEに採点の途中値`live_score`を流す（#271）。実機(Windows/WASAPI)での再生・実機の提示timestamp・実GUIでの通し(作成APIのclient呼出し含む)は未実装/未検証 | `karaoke_runtime.rs`、`karaoke_session.rs`、`core/tests/karaoke_runtime.rs`、`karaoke_session_api.rs`、`core/tests/karaoke_session.rs`、`core/tests/karaoke_session_clock.rs`、`core/tests/karaoke_session_api.rs`、[#107設計](design/issue-107-karaoke-session.md) |
| リアルタイム採点 | 純Rustの採点エンジン（`scoring.rs`、cent誤差・ノート別指標・集計・結果JSON）とYIN F0推定器（`scoring/estimator.rs`）は実装あり（合成のみ・実歌唱の精度は未検証）。107.6: `live_scoring.rs`の`LiveScorer`が推定器→時刻写像→採点→加点台帳を束ね、練習・格下げは暫定/通しは確定を区別（合成正弦波のみ）。`pump`（`MicrophoneSource`をbounded読取）まで実装（fake源のみで検証）。`live_worker.rs`のworker thread（channelで時計・出所を差替え、fake源のみで検証）まで実装。未確定の遅延で採点した結果は確定にせず暫定とする（#284）。マイク音程の入力抽象`IPitchSource`あり（#264、実デバイス無し）。実マイク・CPAL・GUIフィードバックは未接続 | [Scoring](scoring.md)、[Karaoke session](karaoke_session_design.md)、#14 |
| MIDI/外部譜面変換 | PythonのSMF reader・score Importer API・合成fixtureテストあり。全曲解析は専用入力`reference_score_artifact`で参考譜面を音符推定のヒントにできる（合成fixtureのみ、精度への効果は未検証）。Core/GUIから譜面ファイルを渡す導線は別 | `midi_import.py`、`score_import.py`、[MIDI import](midi_import.md)、#37 |
| 解析品質レポート (#108) | 108.1: 版付き`quality_report`型・JSON（校正状態 hard_integrity/diagnostic/calibrated の分離、入力hash・48 kHz sample範囲・処理出典、不正hash/版はfail closed、再生可否は解析成功と別の`playable`/`playable_with_warnings`/`blocked`）と、合成flag（Whisper repeat/hallucination・alignment低coverage・境界不整合）から組む純関数。108.2: `song.py`が完了時に`quality_report.json`をworker artifactとして公開(歌詞区間の重なりのみ診断)。Core API(`GET /songs/{id}/quality-report`、108.5)で読取り可能。GUI（`QualityReportView`）が曲の表示時に再生可否と警告を示す（合成JSONでの契約テストのみ、実画面の目視は未実施）。bundle未接続。108.3: `repair_planner.py`で限定再解析の計画(段・区間・予算・下流無効化)を純関数で決める。108.4: `repair_executor.py`が計画を注入runnerへ委譲して上限内で実行し、結果をflagへ反映・repair出典付きレポートを組む（実Adapter/Job接続・実歌唱での有効性は未検証）。PJS(歌声のみ)での実モデルの整列測定(1回・条件つき)では、既定のscore閾値0.05で行が整列済みになった曲は96曲中0曲、語彙にない仮名で行全体が整列されない曲が45曲(同音の別表記へ置換する既定無効のオプション`substitute_unsupported`で解消、開始誤差は悪化せず)、score別の開始誤差はscoreが低くても大差なかった。音節自身の終了は95%が参照より早い(中央値-159 ms。単一歌手・条件つきの測定結果)。既定無効のオプション`onset_timing`(点数が低くても経路が取れた文字を採用し、終了を次の出だしへ延ばす)では、PJSで行が整列済みになる曲が0→96/96、終了の100 ms以内が約26%→約82%になった。伴奏つき・別の歌手・認識した歌詞は未確認([測定](dataset_evaluation.md#実モデルでの整列誤差の測定pjs1回条件つき))。108.4b: 整列段の`joint_realign`オプション(既定無効)が、重なる隣接行を共同再整列して悪化しない時だけ採用し、`alignment_repair.json`と親hash付き`kind=repair`レポートを公開する（scripted emissionでの契約テストのみ、実モデルの精度は未検証）。108.6a: `run_planned_realignment`が再解析計画のalignment区間だけを共同再整列へ渡す(偽の実行関数での試験のみ、Job接続は未実装)。repair availabilityの表示と、Whisper再実行などの再解析は未実装、実歌唱での有効性・校正は未検証 | [#108設計](design/issue-108-quality-report.md)、`quality_report.py` |
| Avalonia GUI | 認証付き起動・設定・接続・mock Job進捗/キャンセル/error | [Desktop client](desktop_client.md)、#15 |
| GUIの原曲取込・曲一覧操作 | 取込タブ・連鎖ロジック実装済み（36.4）。描画確認と実曲での通し確認は未実施 | #36/#15、[#36残り設計](design/issue-36-source-import-flow.md) |
| カラオケ再生・歌詞・音程バー画面 | 曲一覧・曲データ取得と、指定位置に同期した歌詞・目標音程バー表示あり。Core歌唱セッションへの追従と再生/一時停止/停止/シーク操作（mock Coreでの単体テストのみ、実Window・実音声は未確認）。歌唱線の縦軸変換と描画への接続（#250・#251、mock単体テスト）、キーボードのシークをCoreの送信経路に通す修正（#268）、再生操作の状態ゲートの試験（#263）。採点結果のノート別表示モデル（#261、画面未接続）。伴奏再生・マイク音程の実入力・採点結果の画面表示は未実装 | [Desktop client](desktop_client.md)、#16 |
| モデルパッケージ検出 | `models/<id>/manifest.json` を読むだけで検出し、利用可否・不正を一覧（`GET /model-packages`）。roleごとの選択を `model_selection.json` に保存・解除（`GET`/`POST /model-selection`、選べないIDは拒否）、GUIに更新・選択・保存の操作あり。保存した選択は、`model_id` 未指定のJobで反映（明示指定が優先、使えない選択は既定へ戻し `model_source` で報告、packageはmanifestの`backend`へ対応）。songの各段への反映は受付時pin＋provenance記録まで実装（#109.1、[設計](design/issue-109-model-plan.md)）。Core Job応答は`model_id`/`model_source`/`selected_model_id`/`selection_fallback_reason`/`model_plan`を検証して転送し、`Job::require_exact_model_plan`で比較モードはfallback・provenance欠落をfail closed（#109.2・109.4の比較部分）。完了した段の重みSHA-256・実行環境（runtime_versions/device）をAdapterが公開している場合だけprovenanceの`stages[].runtime`と`model_plan`へ記録し（公開しない段・不正値はnull、#109.4）、`Job::require_matching_model_digests`でdigest/runtime不一致も比較モードでfail closedにする。GUIは解析Jobの選択結果（出所・保存済み選択ID・fallback理由・weight digest/runtimeの有無・backend参照のみの注記）を表示（#109.3、数値精度は主張しない）。ZIPインポート・Registryは未実装 | `model_packages.py`、`model_selection.py`、[Model Plugins](model_plugins.md)、#17 |
| ランタイム同梱・モデル追加UI | 一般ユーザー向けの自動導入と初回セットアップは未実装。公式パッケージ導入のPython側（manifest検証・原子的公開、#262、偽ダウンローダーのテストのみ。実ネットワーク・Windows配布物・GUIからの導入は`Unverified`）と、導入状態の表示文言への変換（#267、画面未接続）は追加 | [Development](development.md)、[Model Plugins](model_plugins.md)、#39 |
| 評価データ・歌詞CER | manifest/権利参照/hash/split検証、歌詞CERの私有データ集計、合成CI回帰は実装あり。他タスクの実録精度ゲートは未完成。PJS実録5曲で音程・譜面段をCPU実行で評価（#266、5曲の中央値の集計のみ、全97曲は未実施、`Unverified`）。PJS参照テキストの語彙外文字の集計（#269）。権利確認済みコーパス候補の設計書（#278、利用条件は未確認を含む） | [Dataset evaluation](dataset_evaluation.md)、[Testing](testing.md)、#42/#18 |

`service.py` の既定roleはmock / stems / lyrics / alignment / pitch / events / notes / song。
全曲解析はsong-pipeline-v1で個別Adapterを同じworker内で実行する。
モデルが登録されていてもruntime・重みがなければ実解析は失敗する。

**解析Job完了、登録Job完了、実際に歌える製品の完成は別です。**
解析結果はworker artifact領域、登録曲は音声込みでsongs領域へ保存する。
登録曲は再起動後も読めるが、Job履歴は従来通り再起動で失われる。

## 検証の区別

通常CIはRust/Pythonの静的解析・テスト、Core–Python結合、Avaloniaビルドを行う。
desktop workflowはC#→実Core→実Pythonと、headless実XAML・操作イベント・描画を検査する。
モデル/合成回帰workflowも別にある。実行結果は各runで確認する。

Full-song regressionはpipelineの失敗・キャンセル・共有時刻/hash・実下流アルゴリズムを検査する。
SongStore import regressionはassetコピー/検査、キャンセル/確定境界、再登録、破損、一覧、保存復元と、
Python出力を本番Rust処理で音声込み登録する結合試験を行う。全モデル実歌唱評価とは別。

headless描画とOS実ウィンドウ/IME/物理入力、APIテストと物理音声/遅延/長時間稼働を混同しない。
正式配布物・ライセンスの受け入れ確認も別途必要。

Close済みIssueの完了条件から残る連結・実録評価・ペア原子性の契約は、[Close済みIssue監査](closed_issue_coverage.md)に整理する。

## 2026-12-28 横断設計上の残課題

- Core歌唱セッションは状態機械・transport API・Controller・clock quality接続・実接続（#107.1〜107.4、107.3b。作成は`POST /karaoke-sessions`）まで、合成テストとmock出力で実装済み。**実機(WASAPI)での再生、実機の提示timestamp、実GUIでの通しは未実装/未検証**（C# clientのポーリング・transport操作は#16.2で実装済み。SSE購読クライアントは#265で実装済みだがViewModelからは未接続）。[Karaoke session design](karaoke_session_design.md)、#107。
- 解析結果は構造的に検証するが、低信頼区間の**限定的な自動再解析・信頼度の校正・best-effort表示**は未完成。[Accuracy & UX design](quality_and_ux_design.md)、#108。
- 保存したrole別モデル選択は、受付時pinと`model_plan`/provenance記録、Core転送、比較モードのfail closed、GUI表示まで実装済み（#109.1〜109.4）。実録でのモデル差・数値精度は未評価で、別重みを実行している証明は各段のdigest/runtime公開に依存する。#109。
- 実機での音声遅延、デバイスの安定ID、初回起動時のモデル準備とマイクチェックは未完成。#40/#110。
- 語句・時刻・譜面の品質は実録歌唱ベースラインで未校正。通常のCIがgreenでも実歌唱精度を保証しない。
- PR [#95](https://github.com/tomiya7688/Open_karaoke/pull/95)（Core再接続/版）は2026-11-06に統合済み（#41）。[#77](https://github.com/tomiya7688/Open_karaoke/pull/77)（Evaluator集計）は**未マージ**（closedだが統合日時なし）のため、mainの既存機能として記載しない。

## 2026-12-28 時点の統合履歴（#254〜#285）

`gh api repos/tomiya7688/Open_karaoke/pulls?state=closed` の `merged_at` で確認した。#281・#282 は統合済みの一覧に無いため含めない。以下の多くは合成・mock・単体テストでの検証で、実機・実歌唱・配布物の結果は含まない。

- Core・Rust: #254（capture側anchorのUnknown遅延結合）、#271（SSE `live_score`）、#272（seek後の旧epoch PCM）、#284（Unknown遅延の採点は暫定）
- GUI: #250・#251（歌唱線の縦軸と描画）、#261（ノート別表示モデル）、#263（再生操作の試験）、#264（`IPitchSource`）、#265（SSE購読クライアント）、#267（導入状態の表示変換）、#268（キーボードシークの経路）、#276（縦軸の試験）
- 解析・評価: #277（行末終了の任意オプション、既定無効）、#255（行末の診断スクリプト）、#259・#273（通し試験）、#266（PJS 5曲の評価）、#269・#274（集計のみ）
- モデル導入: #262（公式パッケージ導入のPython側）
- 設計書: #278（#42 コーパス候補）、#279（#40 クロック契約）、#283（#14 名前を実装に合わせる）、#270（16.5 実機確認チェックリスト）
- CI・依存・運用: #280・#257（#66 Python依存の更新）、#285（Windows CIのClippy失敗を修正）、#253・#258・#260・#275・#252（作業規則。製品機能ではない）

## 次の入口

実装順序は [Implementation Plan](implementation_plan.md)。
#36のGUI取込、MIDI入力#37、採点#14、カラオケ画面#16、同梱配布#39をつなぐ。
#41ではクライアント別ACL、TCP接続総数・timeoutの制限などが残る（SSE・HTTP処理予算とJob上限は実装・試験済み）。
AI作業は [AI_CONTEXT.md](../AI_CONTEXT.md) から対象仕様・source・matching testsへ絞る。
