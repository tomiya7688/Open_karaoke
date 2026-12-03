# #185 同じ元音源の重複取込の検出 設計

> 状態: 185.1（hash計算とJob/要約への記録）・185.2（曲一覧の絞り込み）・185.3（取込フローの確認とGUI）実装済み。実画面の目視と実FFmpegでの決定性は未確認。最終確認日: 2026-12-02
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
| 185.3 **実装済み** | `SongIngestFlow`が正規化後・解析前に照合し、一致があれば確認の返答を待つ。返答が無い・中止なら`SongIngestOutcome`の`duplicate`で止まり、続行なら解析へ進む。GUIは確認文と「続行する/中止する」を出す | 一致で止まり、続行で解析へ進む／取消 |

## 一覧APIの絞り込み（185.2、決定）
`GET /songs?source_audio_sha256=<64桁の小文字16進>`。既存の`after`/`limit`と併用でき、UUID昇順・cursorの意味は変えない。
- 一致は、receiptの資産のうち曲の`files.original`（`audio/original_48k.wav`）の`sha256`が等しい曲。
- receiptが無い・検証に失敗する曲は一致対象外で、絞り込み時はエラー項目としても出さない（絞り込み無しの一覧は従来どおり理由付きで出す）。
- hashが64桁の小文字16進でなければ400。`limit`は1..100のまま。
- 一致が`limit`+1件に達した時点で走査を打ち切る（全曲の読込を避ける）。曲数の上限は従来と同じ1万件。

## 取込フローの確認（185.3、決定）
- `JobSnapshot.AudioSha256`（Coreの`audio_sha256`）を読み、64桁のhashがあれば`ICoreApi.ListSongsBySourceAudioAsync`で照合する。hashが無い（古いCore）・照合が失敗した場合は判定できないので止めずに進める。破損した曲（`error`あり）は候補にしない。
- `SongIngestFlow.RunAsync`は省略可能な`confirmDuplicate`を受け取る。一致があり返答が`true`なら解析へ進む。`confirmDuplicate`が無い・`false`なら`duplicate`（段名`checking`）で止まり、一致した曲を`Duplicates`に載せる。作られたJobは正規化の1件だけ。
- 確認待ちの間の取消は`cancelled`（段名`checking`）で終わり、後続Jobは作らない。
- `SongImportViewModel`は確認文（先頭3曲の曲名＋残り件数）を`DuplicateMessage`に出し、`ResolveDuplicate(bool)`で返答する。GUIは「続行する/中止する」ボタンを確認中だけ表示する。

## 守る規則
- 照合のために取込元の曲名・パスなどを外部へ出さない（Coreはloopbackのみ）。
- hashの計算は公開（rename）前に行い、公開済みの成果物と`normalized.json`の値が一致する。
- 既存の曲（receiptに無い・検証に失敗する曲）は重複判定の対象外とし、判定できないことを理由に取込を止めない。

## 未決事項
- 実FFmpegの出力の決定性は、合成音声での限定的な実測だけ済み（下記）。実曲・LGPL版FFmpeg・Core経由は36.5で確認する（Unverified）。

## 実測: FFmpegの正規化出力の決定性（2026-12-03、限定条件）
`ffmpeg_arguments`と同じ引数（`-ar 48000 -ac 2 -c:a pcm_f32le -map_metadata -1 -fflags +bitexact -flags:a +bitexact`）をFFmpeg 8.0（gyan.dev full build）で直接実行し、出力WAVのSHA-256を比べた。入力は同一の5秒・2ch・44.1 kHzの合成サイン波（440/660 Hz）。
| 入力 | 結果 |
|---|---|
| 同じmp3を2回 | 同じhash |
| 同じmp3を別のパスへ複製 | 同じhash（パスに依存しない） |
| 同じ音源のFLAC | **別のhash**（符号化が違うため。非目標どおり同一視しない） |

- 条件の限界: 合成波1種のみ・1台・GPL版のfull build（Coreの配布方針検査は通らないためCore経由ではない）。実曲、他の入力形式・長さ、LGPL版では未確認。
- 意味: 同じファイルの取り直しは重複と判定できる見込みが得られた。別形式の同一曲を同一視しない設計と整合する。
