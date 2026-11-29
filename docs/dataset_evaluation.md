# 実歌唱評価データの manifest（#42）

この契約は非公開の実歌唱評価データをローカルで検査する入口です。音源・歌詞・注釈・同意書をリポジトリへ追加しません。`datasets/` は Git 管理から除外します。データごとの利用許諾と歌唱者の同意は、担当者が `rights_reference` の原本で確認します。manifest 検査は権利の法的確認を代行しません。

## version 1

UTF-8 JSON の最上位は `version: 1` と `samples`（1〜10000件）です。各 sample は次の項目をすべて持ちます。

| 項目 | 内容 |
|---|---|
| `id` | dataset 内で一意の識別子 |
| `split` | `development` または `holdout` |
| `source_group` | 同じ曲・歌唱者・録音セッションなど、分割をまたがせない元データの単位 |
| `provenance` | 収録元と作成経緯を追跡できるローカルの参照 |
| `rights_reference` | 録音・実演・歌詞・注釈の利用範囲と同意を確認できるローカルの記録への参照 |
| `strata` | 言語、歌声の由来、音質、歌唱現象を示す層別メタデータ |
| `audio`, `annotation` | manifest のディレクトリからの相対 `path` とファイル全体の小文字16進 `sha256` |

`path` は `/` 区切りで、親ディレクトリ移動・絶対パス・manifest ディレクトリ外へのシンボリックリンクを拒否します。同じ `source_group` または同一音源 hash を development と holdout に分けることも拒否します。

```json
{
  "version": 1,
  "samples": [
    {
      "id": "local-take-001",
      "split": "development",
      "source_group": "local-session-001",
      "provenance": "private capture log reference",
      "rights_reference": "private consent and license record reference",
      "strata": {
        "language": "ja",
        "vocal_source": "human",
        "audio_condition": "clean",
        "phenomena": ["long_vowel"]
      },
      "audio": {"path": "audio/take-001.wav", "sha256": "<64 lowercase hex characters>"},
      "annotation": {"path": "annotations/take-001.json", "sha256": "<64 lowercase hex characters>"}
    }
  ]
}
```

`strata.language` は `ja`、`en`、`other`、`mixed`、`none`、`vocal_source` は `human` または `synthetic`、`audio_condition` は `clean` または `degraded` です。`phenomena` は `long_vowel`、`legato`、`repetition` から重複なく選び、該当しなければ空配列にします。`language: none` と空でない歌詞参照は併用できません。検査 CLI は development/holdout ごとに各層の sample 件数を表示します。複数の現象を持つ sample は各現象に1件ずつ数えられ、現象なしは `none` に数えられます。層別値は人手の分類であり、音声から自動判定しません。

## 注釈の共通ヘッダー

`annotation.path` の JSON は 4 MiB 以下とし、`version: 1`、manifest と一致する `sample_id` と `audio_sha256`、`sample_rate: 48000`、正の `duration_samples`（最大4時間）、`kind`、空でない `payload` を持ちます。`kind` は `lyrics`、`alignment`、`pitch`、`events`、`notes`、`stems` のいずれかです。内部時刻は48 kHzの整数sample indexで表し、区間の終端は排他的です。
1つの sample は1種類の注釈を指します。同じ音声を複数種類で評価する場合は、同じ `source_group`・音源 hash と異なる `id` の sample を同じ split に置きます。表示される件数は音源数ではなく sample 件数です。

manifest と注釈の JSON は重複キーおよび `NaN`・`Infinity` を拒否します。

```json
{
  "version": 1,
  "sample_id": "local-take-001",
  "audio_sha256": "<audio file SHA-256 from manifest>",
  "sample_rate": 48000,
  "duration_samples": 96000,
  "kind": "lyrics",
  "payload": {"reference_segments": [{"id": "line-1", "text": "例", "start_sample": 0, "end_sample": 48000}]}
}
```

`kind: lyrics` の `payload` は `reference_segments` 配列を持ちます。各区間の `id` は一意、`text` は空白だけを除く1〜20000文字、`start_sample` と `end_sample` は整数で `0 <= start_sample < end_sample <= duration_samples` とします。配列は開始時刻順で、同時刻開始・区間の重なりは許容します。歌詞のない録音では空配列を使えます。歌詞参照の人手による正確さや文字正規化はこの検査の対象外です。

他の `kind` の `payload` 構造と区間境界、注釈精度は未検証です。`duration_samples` が音声の実フレーム数と一致するかも未検証です。これらは後続の種別別検査で扱います。

ローカルで `python -m open_karaoke_analysis.dataset_manifest datasets/manifest.json` を実行します。成功時は件数と hash 検査結果だけを表示します。公開 CI では private dataset を取得せず、検査結果や実データを公開 artifact にアップロードしません。実行済みモデルの実体確認、録音条件の固定、歌詞以外の指標との結合は #18 と #42 の後続単位です。

## 歌詞の集計評価（#42.4）

予測は非公開 JSON に保存します。`version: 1`、自己申告の `model.name`・`model.version`、`predictions` 配列を持ち、各行は `sample_id` と `text` です。選択した split に属する歌詞注釈の sample ID を過不足なく指定します。異なる split の予測を混ぜると拒否します。空の予測文字列は許容します。

```json
{
  "version": 1,
  "model": {"name": "local-asr", "version": "snapshot-1"},
  "predictions": [{"sample_id": "local-take-001", "text": "例"}]
}
```

`python -m open_karaoke_analysis.lyric_dataset_report datasets/manifest.json datasets/predictions.json --split development` は既存の歌詞評価器で CER/WER を集計します。1 split あたり歌詞 sample は1000件までです。参照文字列は開始時刻順の segment を空白で連結します。CER は空白を除去し、WER は空白区切りで数えるため、日本語の形態素単位の誤り率とは見なしません。長い歌唱は評価器の編集距離上限に収まる区間へ分けます。

標準出力には manifest・予測ファイルの SHA-256、split、モデル名・版、評価器版、集計件数と指標だけを出し、歌詞本文・sample ID・個別結果は出しません。モデル名・版は予測ファイルの申告値で、実行済みモデルの実体を検証しません。結果も非公開データとして扱い、公開 CI artifact へ載せません。実録歌唱の品質判断には人手で権利・注釈・録音条件を確認する必要があります。

## 候補データ: PJSコーパス（#42の入手状況）

PJS（Koguchi & Takamichi, 2020）は、配布ページとコーパス同梱の README が「全データを CC BY-SA 4.0 で提供、非商用・商用とも利用可」と明記する日本語歌唱コーパスです（ライセンスの原文は配布ページと同梱 README で確認しました。法的な最終確認は担当者が行います）。

| 項目 | 内容 |
|---|---|
| 内容 | 100曲の歌声（48 kHz・モノラル・24 bit、合計約27分）と読み上げ100発話、各曲のMIDI・musicXML・音素ラベル（`.lab`、100 ns単位）。曲の主題は「key/BPM/ジャンル」程度のメモのみ |
| 取得 | `scripts/fetch_pjs.sh`（zipのSHA-256 `683c0025…c1ca` を固定。データはGit管理外の `datasets/` へ） |
| 義務 | CC BY-SA 4.0 の表示（出典）。派生した注釈も同じ条件で共有する前提なので、リポジトリへは追加しません。成果を公開したら作成者へ連絡するよう依頼されています |
| 限界 | 歌詞は musicxml の仮名（読み・長音は「ー」や母音）で、漢字かな交じりの原文は同梱されていません。伴奏はなく、実際のカラオケ音源（伴奏あり・混合音）とは条件が違います |

したがって、歌声のみの音質での整列・音符の評価には使えますが、伴奏つきの分離（stems）や漢字かな交じりの歌詞認識（ASR）の評価には単独では足りません。

### 音節参照への変換（`pjs_reference.py`）

楽譜（musicxml）の仮名の音節と、音素ラベル（`.lab`）を、全音素を過不足なく使う一意な対応で結び、音節ごとの48 kHz sample区間（半開）にします。対応が取れない曲は近似せず、理由付きで除外します（参照が誤っていると評価が無意味になるため）。

- 実行: `python -m open_karaoke_analysis.pjs_reference <展開先> <出力JSON>`（出力は`datasets/`配下など、Git管理外へ）。
- 結果（ver.1.1、ローカルで確認）: 100曲中97曲・3,790音節を変換。3曲（pjs008・pjs060・pjs064）は楽譜とラベルが一致せず除外（pjs060はラベルに`xx`が混じる。pjs064は楽譜に余分な音節がある。pjs008は未調査）。
- 長音は「同じ母音1つ」でも「2つ」でも対応します（ラベルの付け方が曲によって違うため）。単独の「ー」は直前の母音の延長として扱います。
- 区間は音素ラベルの境界で、実際の歌い出し・歌い終わりの人手確認はしていません（ラベル自体の精度は未検証）。
- 歌詞は仮名の読みです。整列モデルの評価に使う場合、入力歌詞もこの読みに揃えます（漢字かな交じりの認識評価には使えません）。

実モデルでの測定は次の節に記します。`alignment_evaluator.py`が受け取る形（`reference` に `start_sample`/`end_sample`）へ音節の区間を1件ずつ写す変換は、未実装です。

### 実モデルでの整列誤差の測定（PJS、1回、条件つき）

`python -m open_karaoke_analysis.pjs_alignment_eval <展開先> <参照JSON> <出力JSON> --work <作業場所>` で、各曲の仮名の歌詞を1行として `AlignmentAdapter`（`jonatasgrosman/wav2vec2-large-xlsr-53-japanese`、固定リビジョン、重みのSHA-256はコード固定値と一致、CPU、`min_token_score=0.05`）で整列し、音節の開始・終了を参照と比べました。

| 項目 | 結果 |
|---|---|
| 対象 | 参照を作れた97曲のうち、30秒超の1曲（pjs022）は入力検査で失敗。残り96曲 |
| 行の整列成功（全文字がscore閾値以上） | 96曲中0曲 |
| 閾値を超えた文字 | 4,446文字中388（約9%） |
| 開始の誤差（絶対値、観測区間が得られた1,976音節） | 中央値36 ms、平均64 ms、p90 115 ms、p95 229 ms、100 ms以内 87.6%、300 ms以内 96.7% |
| 終了の誤差（同） | 中央値164 ms、平均226 ms、p90 399 ms、p95 560 ms、100 ms以内 25.8%、300 ms以内 80.4% |

**再現条件**: コード＝main `0dda8bb`（PR #177）時点の `pjs_reference.py` と `AlignmentAdapter`、PJS ver.1.1（zipのSHA-256 `683c0025…c1ca`）、モデルのリビジョン `cf031e020336460d15a417eba710bbc5bb43be9a`（重みSHA-256 `4f6821dc…1b67`）、torch 2.15.0（CPU実行）、transformers 4.57.1。出力JSON（曲ごとの結果）はリポジトリへ置いていません（実データ由来のため）。

**読み方と限界**
- 上の誤差の割合は「観測区間が得られた音節の中での割合」です。観測区間が無い音節（全体の約半数）は含まれないため、全音節に対する精度ではありません。語彙内の仮名の曲だけに偏った、易しい側の値です。
- 誤差は、閾値を満たさない文字の観測区間（`observed_span`）も含めて測っています。製品が「整列済み」として採用する区間ではありません。
- 96曲中45曲は、語彙にない仮名（ぃ・ぇ・ぉ・ぷ など）を含み、行全体が `out_of_vocabulary` で整列されませんでした。残りも多くが `low_acoustic_score` です。誤差の集計は、観測区間が得られた約半数の音節だけが対象です。
- 終了の誤差が大きいのは、CTCの区間が音の出だしに寄り、延ばした母音の終わりを短く見積もるためと考えられます（原因の切り分けは未実施）。開始のほうが信頼できます。
- 歌手1名・PJSの歌声のみ・仮名の読みを入力・Whisperの認識結果ではなく正解の歌詞、という条件です。実際の曲（伴奏つき、認識した歌詞）の精度は、この数値から言えません。
- 参照自体（音素ラベル）の人手確認はしていません。

**文字のscoreと開始誤差の関係**（音節の最小文字scoreごと。観測区間があった1,976音節の開始誤差。同じ条件）

| 最小文字score | 音節数 | 中央値(ms) | 100 ms以内 | 300 ms以内 |
|---|---|---|---|---|
| 0〜0.01 | 1,586 | 37 | 86.1% | 96.2% |
| 0.01〜0.05 | 87 | 36 | 95.4% | 100% |
| 0.05〜0.2（閾値を超える） | 67 | 37 | 92.5% | 97.0% |
| 0.2〜0.5 | 45 | 35 | 93.3% | 100% |
| 0.5〜1 | 191 | 29 | 93.2% | 98.4% |

この標本では、scoreが低くても開始時刻はおおむね近く（閾値未満の1,673音節でも100 ms以内が約86〜95%）、scoreが高い音節との差は数ポイントでした。つまり0.05の閾値は、開始時刻の正しさを選り分ける指標としては強く働いておらず、歌声の時刻の多くを不採用にしています。ただし、これは「単一の歌手・仮名の歌詞・観測区間があった音節だけ・開始のみ」の標本での傾向で、閾値を下げてよい根拠にはまだなりません（終了時刻・他の歌手・認識した歌詞・語彙外の仮名を含む曲では未確認）。

**この測定から言えること**
- 既定のscore閾値（0.05）では、歌声の文字はほとんど「整列済み」にならず、製品は粗いASR区間へ戻ります。閾値と誤差の関係は上の表のとおりで、scoreは開始誤差をあまり区別しませんでした。終了誤差でのscore別集計と、別の歌手・認識した歌詞での確認が次の単位です。
- 語彙にない仮名で行全体が整列されない点は、近い仮名への置換（理由つきで記録）を検討する価値があります。ただし置換は整列結果の意味を変えるため、別の設計判断です。
