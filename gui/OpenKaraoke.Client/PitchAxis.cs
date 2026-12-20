namespace OpenKaraoke.Client;

/// {
///   責務: [PitchAxis: 基本周波数(Hz)を歌唱線の縦方向の位置(0..1)へ写す。UIに依存しない純粋な計算]
///   フィールド: [
///     LowHz: 縦軸の下端の周波数(80Hz)。歌唱の一般的な帯域の下限,
///     HighHz: 縦軸の上端の周波数(1000Hz)。歌唱の一般的な帯域の上限
///   ]
///   補足: [
///     対数(log2)の比例で写す(音程は周波数の比で知覚されるため)。
///     帯域外の値は端にクランプし、線を途切れさせない。無声・不正値はnullで返す。
///     UIはこの値を縦位置へ変換する(0.0が下端、1.0が上端)
///   ]
/// }
public static class PitchAxis
{
    /// {
    ///   責務: [LowHz: 縦軸の下端に対応する基本周波数(Hz)。歌唱の一般的な帯域の下限]
    ///   処理: [なし(定数)]
    ///   引数: [なし]
    ///   戻り値: [なし(定数)]
    /// }
    public const double LowHz = 80.0;

    /// {
    ///   責務: [HighHz: 縦軸の上端に対応する基本周波数(Hz)。歌唱の一般的な帯域の上限]
    ///   処理: [なし(定数)]
    ///   引数: [なし]
    ///   戻り値: [なし(定数)]
    /// }
    public const double HighHz = 1000.0;

    /// {
    ///   責務: [ToNormalizedY: 基本周波数を縦軸の正規化位置(0.0=下端LowHz、1.0=上端HighHz)へ写す]
    ///   処理: [
    ///     1: null・NaN・Infinity・0以下は無声扱いでnullを返す,
    ///     2: LowHz以下は0.0、HighHz以上は1.0にクランプする,
    ///     3: 帯域内はlog2の比例で(log2(f0)-log2(LowHz))/(log2(HighHz)-log2(LowHz))を返す
    ///   ]
    ///   引数: [f0Hz: 基本周波数(Hz)。無声・不明ならnull]
    ///   戻り値: [0.0から1.0の正規化位置。無声・不正値ならnull]
    ///   副作用: [なし]
    /// }
    public static double? ToNormalizedY(double? f0Hz)
    {
        // 無声・不明・不正値は線の区切りとして扱うためnullを返す。
        if (!f0Hz.HasValue) return null;
        var hz = f0Hz.Value;
        if (!double.IsFinite(hz) || hz <= 0) return null;
        // 帯域の外側は端に固定して、線を途切れさせない。
        if (hz <= LowHz) return 0.0;
        if (hz >= HighHz) return 1.0;
        var low = Math.Log2(LowHz);
        var high = Math.Log2(HighHz);
        return (Math.Log2(hz) - low) / (high - low);
    }
}
