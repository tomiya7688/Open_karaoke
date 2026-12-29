# PJS の実録歌声による音程評価（9曲、CPU、#42）

- 目的: PJS の実録歌声で音程段（`PitchAdapter`）の指標を測ります。
- 状態: 9曲を測定しました。残りは未測定です。精度の保証ではありません。
- 最終確認日: 2026-12-28

要約: 9曲すべてで評価が完了しました。オクターブを無視した音程誤差の中央値は 33.3 セント、生の音程誤差の中央値は 2211 セントです。

以前の5曲の測定は [pjs_pitch_notes_evaluation.md](pjs_pitch_notes_evaluation.md) にあります。指標の定義と参照の作り方は、その文書と同じです。

## 条件

```
PYTHONPATH=python/src python3 scripts/pjs_pitch_notes_eval.py <展開先> <reference.json> <出力JSON> --work <作業場所> --count 9
```

- 終了コードは 0 です。CPU だけで実行しました。
- 対象は `reference.json` の先頭から9曲（pjs001〜pjs007、pjs009、pjs010）です。
- スクリプトは譜面段も実行しますが、この文書は音程段だけを扱います。
- 音声・歌詞・出力 JSON は Git に含めません。

## 結果

測れた曲は9曲、失敗は0曲です。値は曲ごとの指標の中央値です。

| 指標 | 中央値 |
|---|---|
| `voiced_recall` | 0.907 |
| `unvoiced_false_positive_rate` | 0.585 |
| `median_abs_cents`（生） | 2211 |
| `p95_abs_cents`（生） | 2466 |
| `gross_pitch_error_rate`（生） | 0.912 |
| `octave_error_rate`（生） | 0.615 |
| `median_signed_offset_semitones` | 22.1 |
| `pitch_class_median_abs_cents` | 33.3 |
| `pitch_class_gross_error_rate` | 0.383 |

## 読み方と限界

- 生の指標は、オクターブ単位のずれを含みます。楽譜の記譜のオクターブが原因か、検出器の誤りが原因かは、切り分けていません。
- `pitch_class_*` はオクターブを無視した値です。実際の音高が合っていることは示しません。
- 参照は楽譜の音符を音素ラベル由来の音節区間へ写したもので、人手で確認していません。
- 伴奏つきの曲や実機の録音の精度は、この値から言えません。

## 未測定の曲と理由

- pjs008、pjs060、pjs064（3曲）: 音節と音素ラベルが一致せず、参照を作れません。
- 参照がある97曲のうち残り88曲: 今回の対象を9曲に限ったため、測定していません。
