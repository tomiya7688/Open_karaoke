# Licensing Policy

## Project license

Open_karaoke のプロジェクト本体は **Open_karaoke Personal Use License（暫定）** で提供する。全文は [LICENSE](../LICENSE) を参照する。 `python/LICENSE` は同じ本文の複製で、Python配布物（wheel/sdist）に同梱する。LICENSEを変更したら両方を同じ内容にする。

対象には、原則としてこのリポジトリで開発する以下を含む。

- Rust Core
- C# / Avalonia GUI
- Python Analysis Service
- 公開SDK / Plugin API
- プロジェクト独自の補助ツール

個人利用（非商用）での閲覧・実行・改変を許可する。再配布、公開配布、商用利用、店舗利用、サブライセンスは、事前の協議と書面による許可が必要であり、許可を得るまで行わない。製品版の完成を宣言した時点で、ライセンスを改めて定める。

## Scope of this policy

この文書の第三者ライセンス方針は、**Open_karaoke開発チームが公式に配布・推奨するバイナリ、モデル、Plugin、Model Registryの内容**に適用する。

ユーザーが後から導入するMOD、Plugin、AIモデル、外部ツールはOpen_karaokeによるライセンス審査の対象外とする。

Open_karaokeは、ユーザー導入コンポーネントをライセンス種別だけを理由に技術的に一律拒否しない。

ユーザー導入コンポーネントには、それぞれのコンポーネントに付随するライセンスがそのまま適用される。

## Third-party dependencies

公式配布物へ含める第三者コンポーネントは、商用利用可能であることを最低条件とする。

確認対象はコードのライセンスだけではない。

- source code
- compiled binary
- AI model weights
- tokenizer / vocabulary
- runtime
- media codec
- bundled data
- redistribution terms
- attribution / NOTICE requirements

### 公式配布では原則として採用しないもの

- Non-Commercial (NC) 条項を含むもの
- 商用利用可否が不明なもの
- 学習済み重みの利用条件が不明なもの
- 公式配布物として再配布できないもの
- プロジェクト全体の配布条件と両立できないもの

GPL / AGPL 等は、プロジェクト全体へのライセンス波及や配布条件を個別評価し、公式配布物では原則回避する。

LGPL等は動的リンク、再リンク可能性、ソース提供等の条件を満たせる場合のみ採用を検討する。

これらは公式配布方針であり、ローカルMODの読み込み可否とは分離する。

## AI models

### Official models

公式Model Registry / 公式配布物へ含めるモデルは、コードだけでなく学習済み重みの利用条件も確認済みでなければならない。

公式モデルのmanifestではライセンス情報を必須とする。

最低限:

```json
{
  "license": "MIT",
  "license_url": "https://example.invalid/license",
  "commercial_use": true,
  "redistribution": true
}
```

### User-supplied models / MODs

ユーザー導入モデルは公式審査対象外とする。

ライセンス情報が取得できる場合はUIへ表示し、公式検証済みモデルとユーザー導入モデルを区別する。

ライセンス情報が不明なローカルモデルについても、技術的互換性がある限り読み込み自体を一律禁止しない。

## Third-party notices and inventory

Open_karaokeが公式に配布する第三者依存関係は `THIRD_PARTY_NOTICES.md` または生成されたSBOM / license inventoryへ記録する。

ユーザーが後から追加したMODやモデルは、公式配布物のSBOM対象外とする。

CI / Release Evaluationで少なくとも以下を確認する。

- dependency license inventory
- unknown license detection
- prohibited license detection for official distribution
- bundled AI weight license metadata
- FFmpeg等のビルド設定
- redistribution obligations

## FFmpeg and codecs

FFmpeg等を同梱する場合、実際のビルド構成によって適用ライセンスが変わるため、バイナリ単位で構成を記録する。

公式配布では、GPL / nonfree 構成を無意識に混入させない。

Core（`core/src/ffmpeg_bundle.rs`、Issue #39 slice 39.3）は同梱 `tools/ffmpeg/` を次の条件で検査する。

- `buildconf.txt`（`ffmpeg -buildconf` 全文）に `--enable-gpl` / `--enable-nonfree` が無い
- `runtime-manifest.json` の `ffmpeg` 台帳の license が LGPL 系で、sha256 が実バイナリと一致する
- `NOTICE.txt` が台帳の版・sha256・license を含む
- 取り込み時は `verify_ffmpeg_distribution` が実行バイナリの `-buildconf` を再検査する

この検査は構成の機械チェックであり、**ライセンスの法的判断ではない**。具体的なFFmpegビルドの入手元、有効なコーデックごとの特許・ライセンス、LGPLのソース提供/再リンク義務の履行は **Unverified**（バイナリ選定時に確認する）。

## Music, lyrics, and user content

Open_karaoke本体の暫定ライセンスは、ユーザーが読み込む楽曲、録音物、歌詞、譜面等の権利を許諾するものではない。

店舗利用、複製、加工、保存、公衆送信、演奏等に必要な権利処理は、使用するコンテンツと利用形態に応じて別途必要になる。

そのため、製品説明では「特定の管理団体との契約だけで全利用形態が許諾される」とは保証しない。

## Release gate

商用利用・再配布条件を確認できない依存物は、1.0.0の**公式配布物**へ含めない。

このRelease gateはユーザーがローカル環境へ導入するMOD / Plugin / AI modelを対象としない。
