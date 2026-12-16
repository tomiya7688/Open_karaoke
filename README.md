# Open_karaoke

ローカルの原曲から、カラオケ用伴奏・歌詞・譜面を生成し、マイク入力、音程表示、採点まで行うことを目標とするオープンソースカラオケソフトです。

**License: Open_karaoke Personal Use License（暫定）— 個人利用のみ。再配布は要相談**

## 現在どこまで使えるか

現在は**開発途中**です。Rust CoreのJob APIとSong Data、Pythonの各解析Adapter、
合成fixtureによる評価基盤に加え、認証付きCore起動・設定・Job進捗のGUIシェルがあります。
マイクを使うカラオケ再生・採点画面や、一般ユーザー向けのモデル同梱・インストーラーは未完成です。

機能別に「実装あり」「未実装」「実録歌唱精度未評価」を分けた
[現在の実装状況](docs/current_status.md) を参照してください。
今すぐ動かす開発手順は [Development](docs/development.md)、画面の使い方は
[Desktop client](docs/desktop_client.md) にあります。接続テストJobは楽曲解析ではありません。

## このリポジトリの構成

```text
Open_karaoke/
├─ core/                     Rust Core
│  ├─ src/                   Core実装・セッション認証
│  └─ tests/                 Coreのテスト
│
├─ python/                   Python Analysis Service
│  ├─ src/                   AI / オフライン解析実装
│  └─ tests/                 解析サービスのテスト
│
├─ gui/                      C# / Avalonia GUI
│  ├─ OpenKaraoke.Client/    Core接続・プロセス所有・ViewModel
│  ├─ OpenKaraoke.Client.Tests/ HTTP/状態遷移・実Core/Pythonテスト
│  ├─ OpenKaraoke.Gui/       GUI本体
│  ├─ OpenKaraoke.Gui.Smoke/ 実XAML描画・操作テスト
│  └─ OpenKaraoke.sln        Visual Studio solution
│
├─ scripts/                  開発・CI補助スクリプト
│  ├─ build.ps1              全体ビルド
│  ├─ check.ps1              lint / test / static check（CI・全体）
│  ├─ check_local.ps1        PR前の簡易検査（変更に応じて自動選択）
│  └─ dependency-inventory.ps1
│                            依存関係・ライセンス確認
│
├─ docs/                     要件・設計・機能仕様
├─ .github/                  GitHub Actions / GitHub設定
│
├─ Cargo.toml                Rust workspace
├─ AI_CONTEXT.md             AI開発時の入口
├─ AGENTS.md                 AI/Agent向けリポジトリ指示
├─ LICENSE                   Open_karaoke Personal Use License（暫定）
└─ THIRD_PARTY_NOTICES.md    公式配布物の第三者ライセンス台帳
```

## コンポーネントの役割

### `core/` — Rust Core

製品のリアルタイム処理と中核ロジックを担当します。

主な責務:

- CPAL / WASAPIによるAudio I/O
- マイク入力
- 伴奏再生
- Mixer
- Echo / Reverb
- リアルタイムDSP
- リアルタイムPitch Detection
- 採点
- Song Data管理
- Device Management
- Job Management
- GUI向けAPI
- Python Analysis Serviceの起動・監視

設計は [Architecture](docs/architecture.md)、APIは [Rust Core API](docs/core_api.md) を参照してください。

### `python/` — Python Analysis Service

リアルタイム性を要求しないAI / 楽曲解析を担当します。

主な責務:

- Stem Separation
- Whisperによる歌詞認識
- 歌詞Alignment
- F0 / Pitch解析
- Vocal Event / Boundary Detection
- 採点用譜面生成
- 将来の複数モデル合議 / Song Global Optimizer

全体は [Analysis Pipeline](docs/analysis_pipeline.md)、サービス仕様は [Python Analysis Service](docs/analysis_service.md) を参照してください。

### `gui/` — C# / Avalonia GUI

表示とユーザー操作を担当します。

GUIはRust CoreのAPIのみを利用し、Audio I/OやAI推論を直接担当しません。
現在のシェルは [Desktop client](docs/desktop_client.md)、認証は [Desktop session](docs/desktop_session.md)。

想定画面:

- 曲ライブラリ
- 楽曲解析進捗
- カラオケ再生
- 歌詞
- 音程バー
- 採点結果
- オーディオ / マイク設定
- モデル管理
- 将来の譜面・歌詞編集

### `scripts/`

ローカル開発とCIで共有する補助スクリプトです。

Windowsでのセットアップ・ビルド方法は [Development](docs/development.md) を参照してください。

## ドキュメント案内

### まず読むもの

- [Current status](docs/current_status.md) — 現在の実装と未検証範囲
- [Requirements](docs/requirements.md) — 製品として何を作るか
- [Architecture](docs/architecture.md) — Rust / Python / Avaloniaの責務と全体構成
- [Karaoke Session Design](docs/karaoke_session_design.md) — 再生・マイク・採点を一元管理するCoreセッション設計（提案）
- [Accuracy & UX Design](docs/quality_and_ux_design.md) — AI精度の検証・再解析と歌唱までのUX設計（提案）
- [実装者向け編集マップ](docs/implementation_navigation.md) — 全体の流れとIssue別に編集するファイル・型・テスト・触らない境界
- [Implementation Plan](docs/implementation_plan.md) — 実装順序とIssue分割方針
- [Development](docs/development.md) — 開発環境・ビルド・テスト

### データ・API・デスクトップ

- [Song Data Format](docs/song_format.md) — 曲データのJSON形式、48kHz sample timeline
- [Rust Core API](docs/core_api.md) — Core API / Job API
- [Desktop session](docs/desktop_session.md) — 認証と起動元のプロセス所有
- [Desktop client](docs/desktop_client.md) — 設定・接続・Job画面
- [Desktop UI validation](docs/desktop_ui_validation.md) — 実XAML・Core結合と描画検証
- [Python Analysis Service](docs/analysis_service.md) — Python側REST API

### AI / 楽曲解析

- [Analysis Pipeline](docs/analysis_pipeline.md) — 楽曲解析全体
- [AI Workflow](docs/ai_workflow.md) — AI開発の参照先・差分確認・検証手順
- [Code Design Review](docs/code_design_review.md) — 命名・委譲・継承の監査結果と後続改善
- [宣言コメント準拠監査](docs/comment_coverage.md) — コメント不足の実例と差分自動検査の範囲
- [Closed Issue Coverage](docs/closed_issue_coverage.md) — 完了済みIssueの設計引き継ぎ・未検証条件と後続Issue
- [Stem Separation](docs/stem_separation.md) — vocals / accompaniment分離
- [Lyric Transcription](docs/lyric_transcription.md) — Whisperによる歌詞生成
- [Lyric Alignment](docs/lyric_alignment.md) — 既存歌詞 / ASRと時間軸の整列
- [Pitch / F0 Analysis](docs/pitch_analysis.md) — 複数F0 detectorとensemble
- [Vocal Event / Boundary Fusion](docs/vocal_events.md) — 音符・歌詞境界の共通evidenceとfusion
- [Score Generation](docs/score_generation.md) — F0 / Vocal Eventから採点用notes.jsonを生成
- [Model Plugins](docs/model_plugins.md) — AIモデルの差し替え・追加

### カラオケ・採点

- [Scoring](docs/scoring.md) — Pitch / Timing / Coverage / Stabilityによる採点
- [Audio Import](docs/audio_import.md) — WAV / AAC / MP3 / MP4と48kHz正規化
- [Audio clock / Latency](docs/audio_clock.md) — 48kHzサンプル時刻・seek/epoch・入出力遅延と校正の契約
- [Rust Audio Engine](docs/audio_engine.md) — 48 kHz CPAL/WASAPI再生・録音・sample clock・回帰検証

### 品質・ライセンス・調査

- [Testing / CI](docs/testing.md) — 機能ごとのEvaluatorと回帰検出
- [Licensing Policy](docs/licensing.md) — 暫定の個人利用ライセンス、公式配布物、MOD/モデルの扱い
- [Research](docs/research.md) — 既存プロジェクト・既存手法の調査
- [Third-Party Notices](THIRD_PARTY_NOTICES.md) — 公式配布物の第三者依存ライセンス

## AI / Agentで開発する場合

[AI_CONTEXT.md](AI_CONTEXT.md) を入口にしてください。
対象Issueに必要なドキュメントと検証範囲だけを読み、不要なコンテキストを増やさない方針です。
Agent固有のルールは [AGENTS.md](AGENTS.md) にあります。

## 開発の進め方

実装タスクはGitHub Issuesで管理しています。
基本的には、基盤 → 解析サービス → 歌詞/F0/Boundary → 譜面生成 → 音声/採点 → GUI統合 → 評価の順で進めます。
各機能は、実装と同時にEvaluator / 自動テストを用意し、CIで精度・品質の回帰を検出します。

## ライセンス

Open_karaoke本体は **Open_karaoke Personal Use License（暫定）** です。個人利用は可能です。製品版の完成を宣言するまでの間、再配布と商用利用には、事前の協議と書面による許可が必要です。ライセンスは今後変わる可能性が大きいです。
公式配布物に含めるライブラリ・モデル・重みは、商用利用および必要な再配布条件を確認したものだけを採用します。
ユーザーが後から追加するMOD / Plugin / AIモデルは公式ライセンス審査の対象外です。
詳細は [Licensing Policy](docs/licensing.md) を参照してください。

## コンテンツの権利

Open_karaokeのライセンスは、ユーザーが読み込む楽曲・録音物・歌詞・譜面等の利用権を付与するものではありません。
利用するコンテンツと利用形態に応じて、必要な権利処理は別途必要です。
