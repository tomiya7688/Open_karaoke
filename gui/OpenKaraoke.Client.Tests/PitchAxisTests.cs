using OpenKaraoke.Client;
using static OpenKaraoke.Client.Tests.Program;

namespace OpenKaraoke.Client.Tests;

/// {
///   責務: [PitchAxisTests: 歌唱線の縦軸変換(対数比例・無声のnull・帯域外のクランプ)を、既知の周波数で検証する]
///   フィールド: []
///   補足: [音程の精度は主張しない。写像の端点・中間・境界だけを確かめる]
/// }
internal static class PitchAxisTests
{
    /// {
    ///   責務: [Near: 浮動小数の比較を許容誤差つきで行う]
    ///   処理: [1: 差の絶対値が1e-9未満か確かめる]
    ///   引数: [actual: 実際の値, expected: 期待値]
    ///   戻り値: [近ければtrue]
    /// }
    private static bool Near(double actual, double expected) => Math.Abs(actual - expected) < 1e-9;

    /// {
    ///   責務: [NearValue: nullableの戻り値が期待値に近いかを確かめる]
    ///   処理: [1: 値があり期待値に近ければtrueを返す。nullならfalse]
    ///   引数: [actual: 実際の値(nullable), expected: 期待値]
    ///   戻り値: [値があり近ければtrue]
    /// }
    private static bool NearValue(double? actual, double expected) => actual is double value && Near(value, expected);

    /// {
    ///   責務: [Anchors: 下端・上端・幾何平均が0.0・1.0・0.5へ写ることを確かめる]
    ///   処理: [
    ///     1: LowHzが0.0になることを確かめる,
    ///     2: HighHzが1.0になることを確かめる,
    ///     3: 幾何平均sqrt(LowHz*HighHz)が0.5になることを確かめる
    ///   ]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static Task Anchors()
    {
        Check(NearValue(PitchAxis.ToNormalizedY(PitchAxis.LowHz), 0.0), "LowHz should map to 0.0.");
        Check(NearValue(PitchAxis.ToNormalizedY(PitchAxis.HighHz), 1.0), "HighHz should map to 1.0.");
        var middle = Math.Sqrt(PitchAxis.LowHz * PitchAxis.HighHz);
        Check(NearValue(PitchAxis.ToNormalizedY(middle), 0.5), "The geometric mean of LowHz and HighHz should map to 0.5.");
        return Task.CompletedTask;
    }

    /// {
    ///   責務: [Invalid: null・NaN・Infinity・0・負値が無声としてnullになることを確かめる]
    ///   処理: [1: 各の不正入力を渡し、いずれもnullが返ることを確かめる]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static Task Invalid()
    {
        Check(PitchAxis.ToNormalizedY(null) is null, "null should map to null (unvoiced).");
        Check(PitchAxis.ToNormalizedY(double.NaN) is null, "NaN should map to null.");
        Check(PitchAxis.ToNormalizedY(double.PositiveInfinity) is null, "Infinity should map to null.");
        Check(PitchAxis.ToNormalizedY(0.0) is null, "0 Hz should map to null.");
        Check(PitchAxis.ToNormalizedY(-220.0) is null, "A negative frequency should map to null.");
        return Task.CompletedTask;
    }

    /// {
    ///   責務: [Clamp: 帯域外の周波数が端の0.0・1.0へクランプされ、線が途切れないことを確かめる]
    ///   処理: [
    ///     1: LowHz未満(10Hz)が0.0になることを確かめる,
    ///     2: HighHz超(5000Hz)が1.0になることを確かめる
    ///   ]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static Task Clamp()
    {
        Check(NearValue(PitchAxis.ToNormalizedY(10.0), 0.0), "A frequency below LowHz should clamp to 0.0.");
        Check(NearValue(PitchAxis.ToNormalizedY(5000.0), 1.0), "A frequency above HighHz should clamp to 1.0.");
        return Task.CompletedTask;
    }

    /// {
    ///   責務: [Extremes: 極端に小さい・大きい有限値が端に収まり、負の無限大がnullになることを確かめる]
    ///   処理: [
    ///     1: double.Epsilonが0.0、double.MaxValueが1.0になることを確かめる,
    ///     2: 負の無限大がnullになることを確かめる
    ///   ]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static Task Extremes()
    {
        Check(PitchAxis.ToNormalizedY(double.Epsilon) == 0.0, "The smallest positive value should clamp to 0.0.");
        Check(PitchAxis.ToNormalizedY(double.MaxValue) == 1.0, "The largest finite value should clamp to 1.0.");
        Check(PitchAxis.ToNormalizedY(double.NegativeInfinity) is null, "Negative infinity should map to null.");
        return Task.CompletedTask;
    }
}
