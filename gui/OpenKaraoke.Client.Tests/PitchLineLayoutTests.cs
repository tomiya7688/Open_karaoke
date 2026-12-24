using OpenKaraoke.Client;
using static OpenKaraoke.Client.Tests.Program;

namespace OpenKaraoke.Client.Tests;

/// {
///   責務: [PitchLineLayoutTests: 歌唱線の縦位置への変換・不正点での区切り・空入力を検証する]
///   フィールド: []
/// }
internal static class PitchLineLayoutTests
{
    /// {
    ///   責務: [Anchors: 80Hzが下端、1000Hzが上端に写ることを確かめる]
    ///   処理: [1: 2点の線を変換し、Yと横位置を確かめる]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static Task Anchors()
    {
        var runs = new List<IReadOnlyList<PitchPoint>> { new[] { new PitchPoint(0.25, 80), new PitchPoint(0.5, 1000) } };
        var lines = PitchLineLayout.Layout(runs);
        Check(lines.Count == 1 && lines[0].Count == 2, "Both points should stay in one line.");
        Check(Math.Abs(lines[0][0].Y) < 1e-9 && Math.Abs(lines[0][0].X - 0.25) < 1e-9, "80Hz should map to Y=0.");
        Check(Math.Abs(lines[0][1].Y - 1.0) < 1e-6 && Math.Abs(lines[0][1].X - 0.5) < 1e-9, "1000Hz should map to Y=1.");
        return Task.CompletedTask;
    }

    /// {
    ///   責務: [Logarithmic: 幾何平均の周波数が縦位置0.5になり、帯域外の周波数が端にクランプされることを確かめる]
    ///   処理: [
    ///     1: 80Hzと1000Hzの幾何平均(約282.84Hz)の点を変換し、Yが0.5になることを確かめる,
    ///     2: 帯域外の40Hzと5000Hzの点を変換し、Yが0.0と1.0にクランプされることを確かめる
    ///   ]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static Task Logarithmic()
    {
        var geometricMiddle = Math.Sqrt(PitchAxis.LowHz * PitchAxis.HighHz);
        var runs = new List<IReadOnlyList<PitchPoint>>
        {
            new[] { new PitchPoint(0.1, geometricMiddle), new PitchPoint(0.2, 40), new PitchPoint(0.3, 5000) },
        };
        var lines = PitchLineLayout.Layout(runs);
        Check(lines.Count == 1 && lines[0].Count == 3, "Out-of-band points should stay in the line.");
        Check(Math.Abs(lines[0][0].Y - 0.5) < 1e-9, "The geometric middle should map to Y=0.5.");
        Check(lines[0][1].Y == 0.0, "Pitch below the band should clamp to Y=0.");
        Check(lines[0][2].Y == 1.0, "Pitch above the band should clamp to Y=1.");
        return Task.CompletedTask;
    }

    /// {
    ///   責務: [Unvoiced: 縦位置が決まらない点(0Hz・NaN)で線が区切られることを確かめる]
    ///   処理: [1: 有声・不正・有声の3点を変換し、2本に分かれることを確かめる]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static Task Unvoiced()
    {
        var runs = new List<IReadOnlyList<PitchPoint>>
        {
            new[] { new PitchPoint(0.1, 200), new PitchPoint(0.2, 0), new PitchPoint(0.3, 300), new PitchPoint(0.4, double.NaN) },
        };
        var lines = PitchLineLayout.Layout(runs);
        Check(lines.Count == 2 && lines[0].Count == 1 && lines[1].Count == 1, "Invalid points should split the line.");
        return Task.CompletedTask;
    }

    /// {
    ///   責務: [Empty: 空の入力が空の結果になることを確かめる]
    ///   処理: [1: 空の一覧と空の線を変換する]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static Task Empty()
    {
        Check(PitchLineLayout.Layout([]).Count == 0, "Empty input should give no lines.");
        var emptyRun = new List<IReadOnlyList<PitchPoint>> { Array.Empty<PitchPoint>() };
        Check(PitchLineLayout.Layout(emptyRun).Count == 0, "An empty run should give no lines.");
        return Task.CompletedTask;
    }
}
