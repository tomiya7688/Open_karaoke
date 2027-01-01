# Lyric alignment and imported lyrics (Issue #8)

## Boundary

`wav2vec2-ja-alignment` accepts normalized vocals plus the version-1 `lyrics.json`
produced by Issue #7. Imported UTF-8 plain text is optional. Without imported text,
the ASR lines are aligned; with it, reference lines and their differences are also
mapped onto the measured character timeline. Neither ASR nor imported text is truth.

The pipeline uses a WhisperX-style acoustic-model/CTC forced-alignment boundary.
Our bounded Viterbi implementation is independent, with explicit blank states and
mandatory blank separation between repeated labels. We do not import the entire
WhisperX stack, its ASR/diarization dependencies, or its default model downloaders.

Initial acoustic language: **Japanese only**. Other language codes are rejected,
not silently aligned using the wrong model. Backend replacement is through
`AlignmentAdapter(backend_factory=...)`: `prepare`, `emissions`, `identity`, `close`,
plus `vocabulary` and `blank_id`. No heavy framework import or download at startup.

## Input / output

From Core's existing `POST /jobs`:

```json
{
  "kind": "analysis.alignment",
  "analysis": {
    "model_id": "wav2vec2-ja-alignment",
    "input_artifact": "jobs/your-stem-instance/your-stem-job/vocals.wav",
    "options": {
      "lyrics_artifact": "jobs/your-asr-instance/your-asr-job/lyrics.json",
      "reference_lyrics_artifact": "imports/reference.txt",
      "language": "ja",
      "device": "cpu",
      "allow_model_download": true,
      "unit_kind": "character",
      "min_token_score": 0.05,
      "analysis_version": 1
    }
  }
}
```

Omit `reference_lyrics_artifact` when no reference exists. Paths are relative to the
existing artifact root, never arbitrary absolute paths or URLs. Existing Core
progress/cancel/error endpoints apply. Cancelling native inference is cooperative
between calls; the process supervisor remains the final stop boundary.

- `lyrics.json`: backward-compatible `LyricsDocument`. Preserve ASR IDs/text and
  refine line timing only when every normalized character has an accepted CTC span.
  Otherwise preserve the original coarse ASR span and label that fallback in evidence.
- `alignment.json`: original ASR document, line/character/unit observations, imported
  original text/hash, monotonic reference mapping, edit operations and reference lines.
- `alignment_evidence.json`: `EvidenceDocument`, including model/version/hash,
  runtime versions, original source, confidence interpretation and coverage.

Input documents are never overwritten. JobManager advertises the three artifacts
only after successful completion and cleans failed/cancelled private output folders.

## Timing, confidence and mismatch policy

All saved times use integer 48 kHz samples, with end-exclusive spans. Audio is
resampled to 16 kHz for inference. CTC frame edges map by integer rational rounding
(ties upward) to the original ASR interval. This **does not imply sample-accurate
acoustic precision**: resolution is limited by the model frames and ASR window.

Japanese `unit_kind=character` follows the non-space-delimited alignment convention;
`words` entries explicitly say `unit_kind=character`. They are not morphological
Japanese words. `whitespace_word` aggregates complete non-whitespace runs, useful
when an input transcript already supplies word boundaries. No morphological parser,
phoneme timing or equal-duration interpolation is claimed.

Normalization is NFKC/casefold with original codepoint offsets, including combining
marks and halfwidth kana. Punctuation/whitespace do not create artificial timed
characters. Repeated labels use distinct CTC states. Out-of-vocabulary letters do
not disappear: the line remains unaligned rather than forcing partial text across
unknown audio. Silence and too-short intervals similarly have no invented unit times.
Low-score observed spans stay in evidence but are not published as accepted unit times.
Canonical timing confidence remains null; CTC emission scores are diagnostic values,
not calibrated probabilities of accurate timing. The 0.05 threshold is a heuristic,
not a singing-quality calibration.

Optional `substitute_unsupported` (default off; when off the key is dropped so
artifacts and fingerprints stay byte-identical): a character missing from the
vocabulary may be looked up as the **same sound in another notation** only — the
hiragana/katakana counterpart (e.g. `ぷ`→`プ`, `ゔ`→`ヴ`), tried first, and only
then a small table of modern homophones (`ぢ`→`じ`, `づ`→`ず`, `ゐ`→`い`, `ゑ`→`え`,
`ゎ`→`わ`, and the katakana forms). A different sound (e.g. `ぷ`→`ぶ`) is never
substituted. The canonical text, `char`, offsets and `words` keep the original
character; the character records `substituted_as` and the line gets the flag
`unsupported_characters_substituted`. The initial alignment and the joint
re-alignment (#108.4b) share one helper, so they cannot disagree. Substitution
does not claim the alignment is correct; characters still unresolved keep the
`out_of_vocabulary` rejection.

Optional `onset_timing` (default off; dropped from the options when off so artifacts
stay byte-identical): every character that received a CTC path is published as
aligned, regardless of its emission score, and each character's end is extended to
the next character's start when the gap is at most 1.5 s (`HOLD_MAX_SAMPLES`). A
longer gap (a rest or breath) is left as the character's own short span, the
last character of a line keeps its own end, and characters that already touch or
overlap are not trimmed (only a positive gap is closed). Rationale (measured on PJS, one singer,
see `dataset_evaluation.md`): onset times stay close even for low-score characters,
and CTC spans end early. The extended end is an estimate, not an observed offset.
Under this option `aligned` no longer implies that every character met
`min_token_score`; consumers that need that (quality flags) must read the line flag
`onset_timing` and the per-character `score`. The line gets the flag `onset_timing`; `observed_span` and `score` keep the raw
values. The joint re-alignment (#108.4b) applies the same rules.
Under `onset_timing`, the last character of a line is left unaligned (no time published) when its CTC span is a single frame at the segment end and no frame of that span has probability >= 0.05 for the character or the blank; with the option off this rule does not apply and the output is unchanged.

Reference mapping is bounded monotonic character matching, not phonetic matching.
The unmodified reference and ASR are preserved along with equal/replace/insert/delete
spans. Reference lines receive timing only when all normalized characters map to
accepted, contiguous ASR characters. Missing/extra/alternate-version words remain
untimed; repeated reference lines are retained and flagged for review. A correct
reference that differs from ASR is a review candidate, **not silently substituted**.
This initial implementation does not recover omitted verses or force-align a whole
untimed song from reference text alone: it requires coarse ASR windows from Issue #7.

### 末尾の根拠が無いフレームの除外（既定は無効、#228）

**要約**: 区間の末尾でモデルが単語区切り `|` だけを出すと、最後の文字が区間の終わりに張り付くことがあります。`AlignmentOptions.trim_silent_tail`（既定 `false`）を有効にすると、そのフレームを除いてから経路を解きます。既定の出力は変わりません。

#### 末尾フレームの挙動

CTC の経路は、全フレームに blank か文字を割り当てます。`|` の確率が約 1 のフレームでは、blank と最後の文字の確率はどちらもほぼ 0 です。それでも経路は両者の比で決まります。末尾での「文字／blank」の比が、本来の位置での比より大きいと、最後の文字が末尾へ移ります。確率がどれほど小さくても結果は変わりません。この挙動は、合成の emission を使った試験で固定しています。

#### 除外の規則

- 末尾から連続するフレームのうち、blank と最後の文字の確率がどちらも 0.05（`TAIL_TRIM_MIN_PROBABILITY`）未満のものを除きます。途中のフレームは除きません。
- 時刻への写像には、元のフレーム数を使います。残る文字の時刻の尺度は変わりません。
- 除いた行には `silent_tail_trimmed` を付けます。共同再整列にも同じ規則を適用し、末尾を含む最後の行に付けます。
- 全フレームが対象の場合と、除くと経路が無くなる場合は、従来どおり全フレームで解きます。
- `onset_timing` と併用できます。併用時は、末尾を除いた経路を先に解くため、下の「時刻を出さない」規則が働く場面が減ります。

#### 選んだ案と理由

| 案 | 利点 | 欠点 | 判断 |
|---|---|---|---|
| 根拠の無い末尾フレームを除いて解く | 行を整列済みのまま保てます | `\|` より前に blank が残る張り付きには効きません | **採用（任意設定）** |
| 時刻を出さない（PR #222） | 誤った時刻を公開しません | 行全体が未整列になります（PJS で 96 行が 87 行） | `onset_timing` 時の扱いとして維持 |
| 前の文字の終わりで止める | 行を保てます | 最後の文字の時刻を作ることになります | 不採用 |
| 文字と blank の差が最大の位置を終了にする | 実装が単純です | PJS 97 曲で誤差が悪化しました（#228） | 不採用 |

既定を無効にする理由は、実データでの効果を測っていないためです。既定では設定のキーを除くので、成果物と指紋は従来と同じです。

### 行末の延長（既定は無効）

`AlignmentOptions.line_end_extension_ms`（0〜5000 ms、既定 0）を指定すると、整列済みの行の最後の文字と行の終了を延ばす。延ばす先は、後続行の公開開始の最小値と音声の長さまでに制限する。すでに次の行と重なる行は延ばさず、縮めもしない。未整列の行は延ばさない。`observed_span` は変えず、延長した単位には `line_end_extended` を付ける。既定の 0 では従来の出力と一致する（設定と指紋を含む）。実データでの適正値は、未測定。

#### 延長の方針（#228）

**既定は無効（0）のままにします。** 延ばす場合は、次の文字の開始（後続行の公開開始）を上限にします。これは現在の実装と同じ動作なので、実装は変えません。

ここでの「次の文字」は、行の最後の文字の次、つまり後続行の最初の文字です。後続行が未整列なら ASR 区間の開始を使い、後続行がなければ音声の長さを上限にします。

| 案 | 利点 | 欠点 | 判断 |
|---|---|---|---|
| 一定量を上限なしで延ばす | 処理が単純です | 次の行と重なる時刻を作ります | 不採用 |
| 一定量を、次の文字の開始を上限にして延ばす | 延長による重なりを新しく作りません | 延長量は一律で、曲ごとの差は直りません | **採用** |
| 次の文字の開始まで延ばす（量を指定しない） | 延長量を決めなくて済みます | 間奏や長い休符まで表示が伸びます。最後の行には次の文字がありません | 不採用 |

採用の理由は次のとおりです。

- [PJS の校正の判断材料](pjs_timing_calibration.md#案2-行末の終了だけを後ろへ延ばす約650-ms)では、曲の最後の音節の終了は一律に早く出ます（符号つき中央値 −646 ms）。約 650 ms の延長で、誤差の中央値は 646 ms から 353 ms、p95 は 2,234 ms から 1,568 ms になります。
- 上限があれば、延長量が実際の発声より大きくても、次の行の開始を越えません。
- 補正後も中央値 353 ms の誤差が残り、歌手は 1 名で、条件は `onset_timing` だけです。既定を有効にする根拠には足りません。

次の点に注意してください。

- 約 650 ms は測定上の参考値で、推奨値でも既定値でもありません。
- PJS の測定は曲の最後の音節だけなので、次の行の開始で上限を切る効果と、曲の途中の行末の誤差は未測定です。
- 根拠のない末尾の文字に時刻を出さない扱い（PR #222、`onset_timing` 有効時）は別の仕組みで、この方針では変えません。未整列になった行は延ばしません。

## Bounds / reproducibility

Audio: 48 kHz float32 mono/stereo WAV, <=1 h, with a private hashed snapshot.
ASR windows: <=30 seconds, within audio, ordered starts and unique IDs; overlaps
are retained and flagged. Maximum 2048 segments and 16,000 source characters.
Reference: <=64 KiB UTF-8 plain text. Mapping budget: 16 million character-pair cells.
CTC: <=2000 frames, <=8192 classes, <=512 target characters per window and a
4-million-state-cell trellis. Invalid audio, spans, model files and excessive inputs
return structured errors. Digital silence bypasses model loading.

## Model / license provenance

WhisperX's Japanese default points to
https://github.com/m-bain/whisperX/blob/main/whisperx/alignment.py
and the selected publisher model is
https://huggingface.co/jonatasgrosman/wav2vec2-large-xlsr-53-japanese .

Pinned revision: `cf031e020336460d15a417eba710bbc5bb43be9a`.
Pinned `pytorch_model.bin` SHA-256:
`4f6821dcd79770fcd4c11487c4ee5c040b3a7e1863425224014ba5ea8fbc1b67`.
The publisher declares **Apache-2.0** for this model; this is a speech model, not a
singing-trained accuracy claim. Transformers code is Apache-2.0. Keep upstream
licenses/notices in any redistributed runtime/model package; release packaging and
input-music rights are separate reviews. See `licenses/alignment-provenance.json`.

Only fixed filenames at the pinned revision are downloaded. Weight SHA-256 is
verified before restricted `weights_only=True` loading; learned-parameter mismatches
are rejected. Config/preprocessor/vocabulary hashes are recorded on initial HTTPS
fetch and rechecked against the snapshot manifest when reused. These small files are
revision-pinned, not independently pre-pinned by hash in source. Cache directories
must be private to the OS account, like all other analysis artifacts.

Primary algorithm/API references:
- https://docs.pytorch.org/audio/stable/tutorials/forced_alignment_tutorial.html
- https://huggingface.co/docs/transformers/v4.57.1/en/model_doc/wav2vec2
- https://github.com/huggingface/transformers/blob/v4.57.1/LICENSE

## Developer validation

Install a matching torch runtime, then `python -m pip install -e './python[dev,alignment]'`.
Run targeted checks with `python -m pytest python/tests -q -k alignment`.
The dedicated read-only workflow also runs the real Japanese checkpoint explicitly:

```powershell
$env:OPEN_KARAOKE_REAL_ALIGNMENT = '1'
python -m pytest python/tests/test_alignment_real_model.py -q
```

The real-model smoke uses generated tone input and a forced Japanese target. It
checks loading/inference/CTC/publication, **not singing alignment accuracy**.

`open-karaoke-alignment-evaluator pairs.json metrics.json --max-mean-ms 50 --max-p95-ms 100`
evaluates rows `{id, reference:{start_sample,end_sample}, hypothesis:{...}|null}`
in `{dataset_version, items}`. It reports mean/p95 absolute boundary error in ms,
coverage and missing IDs. Missing timings never count as zero error. Error thresholds
require full coverage by default; override only explicitly with `--min-coverage`.
No threshold means `quality_gate_applied=false`. Exit: 0 success, 1 quality failure,
2 invalid input. A licensed, manually timed Japanese singing set and calibrated
mean/p95/coverage thresholds remain open acceptance work; do not close #8 on smoke
results alone. SongStore attachment, GUI interaction and CUDA validation are not
established by this feature's synthetic fixtures.

## Device

`device` defaults to `auto` (CUDA when available, otherwise CPU); `cpu` and `cuda` are honored as given. On CUDA inference uses fp16 and falls back on OOM. Details: [GPU-first inference](design/gpu-first-inference.md).
