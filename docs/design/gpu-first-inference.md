# GPU優先推論（device=auto）設計

- 目的: 推論（stems・lyrics・alignment）をGPU（cuda）で最大限動かし、使えない環境だけCPUへ落とす。
- 状態: 実装済み（torchモックの単体テストのみ。実機GPU・実モデルは未確認）
- 最終確認日: 2026-12-14
- 関連: [Stem](../stem_separation.md)、[歌詞認識](../lyric_transcription.md)、[Alignment](../lyric_alignment.md)、[#43推論分離](issue-43-inference-isolation.md)

## 目的

推論（stems・lyrics・alignment）をGPU（cuda）で最大限動かし、使えない環境、またはVRAM不足の環境だけCPUへ落とします。

## 受入条件

| 条件 | 状態 |
|---|---|
| `device` 未指定（`auto`）が、cuda利用可なら `cuda`、不可・torch未導入なら `cpu` に解決される | 確認済み（torchモックの単体テスト） |
| 明示した `cpu`/`cuda` が尊重され、GPU無しの `cuda` 明示は `device_unavailable`（503） | 確認済み（単体テスト・既存実装） |
| 推論中のOOMでのみ縮小→fp32→CPUの順に落ち、OOM以外は即再送出される | 確認済み（単体テスト） |
| モデル転送中のOOMはCPUへ落として準備を完了し、重み破損等の非OOMは従来のServiceErrorになる | 確認済み（単体テスト） |
| 実機GPU・実モデルで推論でき、fp16精度差・VRAM・速度が許容範囲 | 未検証（実機GPUでの実行はこのブランチで未確認） |

## 非目標

- F0・MIDI等のCPU処理の変更。
- 精度・モデル・設定を落とすことによるOOM回避（段階はデバイス・精度・分割に限る）。
- Wav2Vec2整列の分割推論（CTC整列は全体文脈に依存するため）。

## 設計



| 項目 | 内容 |
|---|---|
| `device` の値 | `auto`（既定）・`cpu`・`cuda`。`auto` はOptions検証時に `cuda` 利用可なら `cuda`、不可・torch未導入なら `cpu` へ解決する。 |
| 明示指定 | `cpu`/`cuda` はそのまま尊重する。`cuda` 明示でGPUが無い場合は従来どおり `device_unavailable`（503）。 |
| 解決の位置 | Options検証（`validate_options`）。解決後の値がcache identityと完了artifactの `device` に入るため、記録は実際の値になる。 |
| 精度 | cudaではfp16。Whisperは重みを `half()`、OpenUnmixとWav2Vec2は `torch.autocast(cuda, float16)`（重みはfp32のまま）。GTX1080はbf16不可のためfp16固定。 |
| 推論モード | 全backendで `torch.inference_mode`。 |
| 転送 | モデルはCPUで検証済み重みを組み立て後、対象デバイスへ1回だけ転送する。入力はチャンクごとに1回転送し、出力のみCPUへ戻す。 |

### OOMフォールバック

`device.run_with_oom_fallback` が、OOM（`OutOfMemoryError` または文言 `out of memory` のRuntimeError）のときだけ次の段階へ進めます。OOM以外の例外は即再送出し、全段階OOMなら最後の例外を返します。段階が進むたびにCUDAキャッシュを解放します。

```mermaid
flowchart LR
    A[gpu fp16] -->|OOM| B[縮小]
    B -->|OOM| C[gpu fp32]
    C -->|OOM| D[cpu fp32]
```

| backend | 縮小の内容 |
|---|---|
| OpenUnmix | チャンクを前後1秒の文脈つきで二分割し、文脈分を捨てて連結（約2秒以上の半分が残るときだけ）。 |
| Whisper | `beam_size` を1へ。 |
| Wav2Vec2 | なし（CTC整列は全体文脈に依存し、分割で結果が変わるため）。fp16→fp32→CPUのみ。 |

一度落ちた段階は同一backendインスタンスで維持します（次のチャンクで再度OOMを繰り返さない）。`cpu` 指定・解決時は段階が1つだけで挙動は従来と同じです。


### 転送時のOOM

`device.to_device_or_cpu` が、モデルの対象デバイスへの転送でOOMになったときだけ、部分転送分ごとCPUへ戻して準備を完了します（Whisperはfp32へ戻す）。OOM以外の例外は再送出し、各backendの既存のServiceError（`model_load` 等）になります。

### fp16の注意

Whisperは `half()` の後にLayerNormだけfp32へ戻します（LayerNormはfp32入力のため）。CPUへ落とすときは `to("cpu")` の後に `float()` します（GPU上のfloat()でOOMしても移動できるように）。OOMで保持した例外はtracebackを捨て、失敗した推論のテンソルを次段階まで保持しません。段階の切替前にはキャンセル要求（checkpoint）を確認します（OpenUnmix）。

## 実装スライス

1. `device.py` 新設（解決・OOM判定・段階実行・転送フォールバック）。
2. 各Optionsの `device` を `auto` 既定へ。
3. 各backend（OpenUnmix・Whisper・Wav2Vec2）の段階遷移と転送フォールバック。

## 触るファイル

`python/src/open_karaoke_analysis/` の `device.py`、`stems.py`、`lyrics.py`、`alignment.py`、`stem_backend.py`、`whisper_backend.py`、`alignment_backend.py`、`python/tests/test_device_fallback.py`。

## 守る規則

- 重いtorchは関数内で遅延importする（未導入環境でも動く）。
- OOM以外の例外を握りつぶさない。
- 明示指定を勝手に変えない（GPU無しの `cuda` 明示は `device_unavailable`）。
- 重い実機推論は共通キュー `gpu-training` 経由で行う。

## 検証

`python/tests/test_device_fallback.py`（torchモック）で、auto解決、明示指定の尊重、OOM判定、各backendの段階遷移、二分割結果が一括推論と一致すること、CPUでは段階が1つであること、転送OOMのCPU退避を確認します。**実機GPU・実モデルの推論は未検証**です。fp16と二分割で出力が実モデルでどの程度変わるかは未測定です。

## 未決事項

- 実機（GTX1080）でのfp16精度差・VRAM使用量・速度の測定。
- 解決後の `device` がOOMでCPUへ落ちた場合に、完了artifactへ「実際に使ったデバイス」を再記録するか（現状はOptions解決時の値）。
