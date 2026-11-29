"""
#42 PJSの歌声へ重ねる、自作の伴奏(手動評価用)。

実音源の伴奏は権利と入手が難しいので、PJSのMIDI旋律から和音の伴奏を合成し、歌声と混ぜる。
旋律と同じ音域・同じ音高の成分を含むため、整列にとっては厳しい側の条件になる(本物の伴奏の代わりではない)。
製品は歌声を分離してから整列するので、分離なしで混ぜた音を直接整列する測定は、製品より厳しい。
"""

from __future__ import annotations

import math
from collections import Counter
from pathlib import Path

import numpy as np


def _melody_notes(midi_path: Path) -> list[tuple[float, float, int]]:
    """
    {
      責務: [_melody_notes: MIDIの旋律を(開始秒, 終了秒, 音高)の列にする]
      処理: [1: テンポを反映して経過秒を積算, 2: note_on/offを対にする]
      引数: [midi_path: MIDIファイル]
      戻り値: [開始秒の昇順の音符]
      副作用: [ファイル読込のみ]
      エラー: [mido未導入ならImportError]
    }
    """
    import mido

    midi = mido.MidiFile(str(midi_path))
    notes: list[tuple[float, float, int]] = []
    opened: dict[int, float] = {}
    now = 0.0
    for message in midi:  # 反復するとtimeは直前からの経過秒になる
        now += message.time
        if message.type == "note_on" and message.velocity > 0:
            opened[message.note] = now
        elif message.type in ("note_off", "note_on") and message.note in opened:
            notes.append((opened.pop(message.note), now, message.note))
    return sorted(notes)


def synthesize(midi_path: Path, samples: int, rate: int) -> np.ndarray:
    """
    {
      責務: [synthesize: 旋律の音高から、2拍ごとの長三和音とリズムの伴奏を合成する]
      処理: [
        1: 旋律を窓(2秒)ごとに分け、最頻の音名を根音にする,
        2: 根音の1オクターブ下から長三和音をのこぎり波で鳴らす,
        3: 0.5秒ごとにノイズの打音を足す
      ]
      引数: [midi_path: 旋律のMIDI, samples: 出力の長さ, rate: サンプリング周波数]
      戻り値: [最大振幅1以下の単声float32]
      副作用: [なし]
    }
    """
    notes = _melody_notes(midi_path)
    out = np.zeros(samples, dtype=np.float64)
    time = np.arange(samples) / rate
    window = 2.0
    for index in range(int(samples / rate / window) + 1):
        begin, end = index * window, (index + 1) * window
        pitches = [n[2] % 12 for n in notes if begin <= n[0] < end]
        if not pitches:
            continue
        root = Counter(pitches).most_common(1)[0][0] + 48  # C3付近
        a, b = int(begin * rate), min(int(end * rate), samples)
        local = time[a:b] - begin
        envelope = np.minimum(1.0, local * 20) * np.exp(-local * 0.8)
        for step in (0, 4, 7):
            frequency = 440.0 * 2 ** ((root + step - 69) / 12)
            out[a:b] += envelope * (2 * ((local * frequency) % 1.0) - 1.0)
    beat = np.zeros(samples)
    generator = np.random.default_rng(0)
    for k in range(int(samples / rate / 0.5)):
        a = int(k * 0.5 * rate)
        length = min(int(0.05 * rate), samples - a)
        beat[a : a + length] = generator.standard_normal(length) * np.exp(
            -np.arange(length) / (0.01 * rate)
        )
    out += 0.5 * beat
    peak = float(np.max(np.abs(out))) or 1.0
    return (out / peak).astype(np.float32)


def mix(vocal: np.ndarray, accompaniment: np.ndarray, snr_db: float) -> np.ndarray:
    """
    {
      責務: [mix: 歌声と伴奏を、歌声対伴奏のRMS比が指定dBになるよう混ぜる]
      処理: [1: 伴奏のRMSを目標に合わせて拡縮, 2: 加算, 3: 振幅が1を超えるなら全体を縮める]
      引数: [vocal: 歌声, accompaniment: 同じ長さの伴奏, snr_db: 歌声がどれだけ大きいか(dB)]
      戻り値: [混合音のfloat32]
      副作用: [なし]
    }
    """
    vocal_rms = math.sqrt(float(np.mean(vocal.astype(np.float64) ** 2))) or 1e-9
    accompaniment_rms = math.sqrt(float(np.mean(accompaniment.astype(np.float64) ** 2))) or 1e-9
    scale = vocal_rms / (accompaniment_rms * 10 ** (snr_db / 20))
    mixed = vocal + accompaniment * scale
    peak = float(np.max(np.abs(mixed)))
    return (mixed / peak if peak > 1.0 else mixed).astype(np.float32)
