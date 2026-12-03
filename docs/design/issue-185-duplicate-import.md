# #185 同じ元音源の重複取込の検出 設計

> 状態: 185.1（hash計算とJob/要約への記録）・185.2（曲一覧の絞り込み）実装済み、185.3は未着手。最終確認日: 2026-12-02
> 親: [#36残り設計](issue-36-source-import-flow.md)。関連: [Audio Import](../audio_import.md)、[SongStore import](../song_import.md)

## 目的
同じ元音源を取り込み直すと別の曲として登録される（曲IDが解析Job由来のため）。解析（重い処理）を始める**前**に、取込済みの曲と同じ音源であることを検出し、利用者が続行か中止かを選べるようにする。

## 非目標
- 別の符号化（例: 同じ曲のmp3とwav）の同一視。ここで検出するのは、正規化後の音声が**バイト単位で同一**な場合だけ。
- 自動での重複排除・曲の統合。続行すれば従来どおり別の曲になる。

## 方式（決定）
照合キーは「正規化WAVのSHA-256」。理由は次のとおり。
- 元音源の再読込（最大4GiB）が不要。正規化WAVは決定的（`-bitexact`）で、同じ元ファイルからは同じバイト列になる見込み（実FFmpegでの確認は36.5）。
- 取込済みの曲側は、`song.import`が保存するreceiptに`audio/original_48k.wav`のSHA-256が既に入っている（解析が入力WAVをそのままコピーするため、`imports/<id>/original_48k.wav`と同一バイト）。新しい索引や再計算は要らない。

```mermaid
sequenceDiagram
    participant G as GUI
    participant C as Core
    G->>C: audio.import(source_path)
    C-->>G: Job完了(audio_sha256)
    G->>C: GET /songs?source_audio_sha256=…
    C-->>G: 一致する曲(0件以上)
    alt 一致あり
        G->>G: 確認(続行/中止)
    end
    G->>C: analysis.song … 以降は従来どおり
```

## 実装スライス
| # | 内容 | 検証 |
|---|---|---|
| 185.1 **実装済み** | `audio.import`が公開前の検査（NaN/Inf検査と同じ1回の読み取り。ファイル全体を対象）でSHA-256を計算し、`normalized.json`の`audio_sha256`と、Jobの`audio_sha256`（audio.importのみ・省略可）に載せる | 既知バイト列のhashが一致する／検査と同じ読み取りで1回だけ読む |
| 185.2 **実装済み** | 曲一覧を`source_audio_sha256`で絞れるようにする（receiptの`audio/original_48k.wav`のhashと照合。receiptの無い古い曲は対象外） | 一致/不一致/receiptなし |
| 185.3 | `SongIngestFlow`が正規化後に照合し、一致があれば`SongIngestOutcome`に「重複あり」を返して止まる。GUIは確認後に続行する | 一致で止まり、続行で解析へ進む／取消 |

## 一覧APIの絞り込み（185.2、決定）
`GET /songs?source_audio_sha256=<64桁の小文字16進>`。既存の`after`/`limit`と併用でき、UUID昇順・cursorの意味は変えない。
- 一致は、receiptの資産のうち曲の`files.original`（`audio/original_48k.wav`）の`sha256`が等しい曲。
- receiptが無い・検証に失敗する曲は一致対象外で、絞り込み時はエラー項目としても出さない（絞り込み無しの一覧は従来どおり理由付きで出す）。
- hashが64桁の小文字16進でなければ400。`limit`は1..100のまま。
- 一致が`limit`+1件に達した時点で走査を打ち切る（全曲の読込を避ける）。曲数の上限は従来と同じ1万件。

## 守る規則
- 照合のために取込元の曲名・パスなどを外部へ出さない（Coreはloopbackのみ）。
- hashの計算は公開（rename）前に行い、公開済みの成果物と`normalized.json`の値が一致する。
- 既存の曲（receiptに無い・検証に失敗する曲）は重複判定の対象外とし、判定できないことを理由に取込を止めない。

## 未決事項
- 実FFmpegの出力が本当に決定的か（同じ入力で同じhashになるか）は36.5で確認する（Unverified）。
