# 評価の手順（実モデル・PJS参照）

整列の開始・終了のずれを、PJSの参照で測る手順。条件つきの測定であり、精度の保証ではない。
背景と結果の記録は `docs/dataset_evaluation.md` を正本とする。

## 1. 何を測るか

- 対象: PJS（歌声のみ、約96曲で測定できる。97曲のうち1曲は変換で除外）。
- 条件: 伴奏なし、自作伴奏（`--accompaniment-db` で歌声÷伴奏のdB）、製品オプション（`--onset-timing`、`--product-substitution`）。
- 指標: 行の整列数、開始・終了の中央値・p95・100 ms以内の割合、件数、失敗数。

## 2. 前提の配置（Git管理外に置く）

```bash
# 1) PJSの取得と展開（ハッシュ固定。展開先はdatasets/配下）
bash scripts/fetch_pjs.sh datasets/pjs
#    展開後のコーパス: datasets/pjs/extracted/PJS_corpus_ver1.1

# 2) 参照JSON（音節ごとの時刻）を作る
cd python && python3 -m open_karaoke_analysis.pjs_reference \
  ../datasets/pjs/extracted/PJS_corpus_ver1.1 ../datasets/pjs/reference.json

# 3) 整列モデルを固定リビジョンで配置（リビジョンと重みのハッシュはコードから読む）
bash ../scripts/fetch_alignment_model.sh ../datasets/pjs-work
```

- 依存: `pip install -e "./python[dev,eval,alignment]"`。`alignment` は整列モデルの実行（torch、transformers）、`eval` は自作伴奏の旋律を読む（mido）。入れていないと、曲ごとに `dependency_missing` で全曲が失敗する。
- CPUで動く。GPUが無い環境でも実行できる（測定時は約6分/条件、97曲）。
- 作業場所（`datasets/pjs-work`）と結果JSONはコミットしない。

## 3. 測定（1条件ずつ）

```bash
cd python
python3 -m open_karaoke_analysis.pjs_alignment_eval \
  ../datasets/pjs/extracted/PJS_corpus_ver1.1 ../datasets/pjs/reference.json \
  ../datasets/pjs/out/none.json --work ../datasets/pjs-work \
  --product-substitution --onset-timing

python3 -m open_karaoke_analysis.pjs_alignment_eval \
  ../datasets/pjs/extracted/PJS_corpus_ver1.1 ../datasets/pjs/reference.json \
  ../datasets/pjs/out/acc0.json --work ../datasets/pjs-work \
  --product-substitution --onset-timing --accompaniment-db 0
```

- 長いので `run_in_background` で実行し、完了通知を待つ。条件の数だけ直列に回す（同時に重い推論を起動しない）。
- 途中で失敗した曲は `failed` に数えられる。失敗の理由（`error`）も結果JSONに残る。

## 4. 表にする（測定はしない）

```bash
cd python
python3 -m open_karaoke_analysis.pjs_eval_report \
  "伴奏なし=../datasets/pjs/out/none.json" "歌声が0 dB=../datasets/pjs/out/acc0.json"
```

出力のMarkdown表を、設計書とPRの「Verified」に貼る。

## 5. 記録の決まり

- 残すもの: 条件（オプション・dB・モデルのrevision）、件数（整列行数、失敗数）、表の数値。
- 残さないもの: 音声、歌詞の全文、曲ごとの参照ファイル、結果JSON（曲名と時刻の対応を含むため）。
- 「未検証」に書くもの: 実音源の伴奏、別の歌手、認識した歌詞（Whisper）、歌声分離を通した条件。
- 測定で製品の既定（`onset_timing` や `substitute_unsupported` の既定値）は変えない。既定の変更は、別の単位と別の判断で行う。
- 数値の差は、件数と条件を添えて報告する。統計的な有意性は主張しない（順位相関などは、必要なら信頼区間を別に計算する）。
