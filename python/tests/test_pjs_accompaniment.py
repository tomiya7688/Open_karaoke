"""自作の伴奏の混合(`pjs_accompaniment.mix`)の検査。"""

import numpy as np

from open_karaoke_analysis.pjs_accompaniment import mix


def _rms(values: np.ndarray) -> float:
    """
    {
      責務: [_rms: 二乗平均平方根を返す]
      引数: [values: 信号]
      戻り値: [RMS]
    }
    """
    return float(np.sqrt(np.mean(values.astype(np.float64) ** 2)))


def test_mix_sets_the_requested_ratio() -> None:
    """
    {
      責務: [test_mix_sets_the_requested_ratio: 歌声÷伴奏のRMS比が指定のdBになること]
      処理: [1: 一定の歌声と伴奏を混ぜる, 2: 差を取り伴奏分のRMSを比べる]
    }
    """
    rng = np.random.default_rng(1)
    vocal = (0.1 * rng.standard_normal(48000)).astype(np.float32)
    accompaniment = rng.standard_normal(48000).astype(np.float32)
    mixed = mix(vocal, accompaniment, 10.0)
    assert abs(20 * np.log10(_rms(vocal) / _rms(mixed - vocal)) - 10.0) < 0.1


def test_mix_never_clips() -> None:
    """
    {
      責務: [test_mix_never_clips: 混合音の最大振幅が1を超えないこと]
      処理: [1: 大きな信号を0 dBで混ぜる]
    }
    """
    loud = np.ones(1000, dtype=np.float32)
    assert float(np.max(np.abs(mix(loud, loud, 0.0)))) <= 1.0
