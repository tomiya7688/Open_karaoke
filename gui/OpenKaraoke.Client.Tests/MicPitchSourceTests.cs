using OpenKaraoke.Client;
using static OpenKaraoke.Client.Tests.Program;

namespace OpenKaraoke.Client.Tests;

/// {
///   責務: [MicPitchSourceTests: 音程の入力の抽象から歌唱線への流し込みと線への変換を、偽の入力で検証する]
///   フィールド: []
///   補足: [実マイクは使わない。実機の入力・遅延・採点は未検証として残す]
/// }
internal static class MicPitchSourceTests
{
    private const double Tolerance = 1e-9;

    /// {
    ///   責務: [FakePitchSource: テスト用の偽の入力。押し込まれたフレームを一度だけ返す]
    ///   フィールド: [_pending: 未読のフレーム]
    ///   補足: [実デバイスには触れない]
    /// }
    private sealed class FakePitchSource : IPitchSource
    {
        private readonly List<PitchFrame> _pending = [];

        /// {
        ///   責務: [Push: 未読のフレームを末尾へ加える]
        ///   処理: [1: 引数のフレームを未読へ追加する]
        ///   引数: [frames: 追加するフレーム]
        ///   戻り値: [自身(連鎖用)]
        ///   副作用: [未読一覧を変更する]
        /// }
        public FakePitchSource Push(params PitchFrame[] frames)
        {
            _pending.AddRange(frames);
            return this;
        }

        /// {
        ///   責務: [ReadFrames: 未読のフレームを返し、未読を空にする]
        ///   処理: [1: 未読を複製して返す, 2: 未読を空にする]
        ///   引数: []
        ///   戻り値: [未読フレームの一覧(無ければ空)]
        ///   副作用: [未読一覧を空にする]
        /// }
        public IReadOnlyList<PitchFrame> ReadFrames()
        {
            var result = _pending.ToArray();
            _pending.Clear();
            return result;
        }
    }

    /// {
    ///   責務: [Feed: 偽の入力の有声・無声フレームが歌唱線へ流れ、再読込で二重に加わらないことを確かめる]
    ///   処理: [
    ///     1: 有声・無声・有声のフレームを押し込み、3件が受理されることを確かめる,
    ///     2: 同じ入力を再度読むと0件になることを確かめる,
    ///     3: 表示窓の位置で線に変換し、無声で線が区切られることを確かめる
    ///   ]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static Task Feed()
    {
        var track = new SingerPitchTrack();
        var source = new FakePitchSource().Push(
            new PitchFrame(0, 200),
            new PitchFrame(48_000, 1000),
            new PitchFrame(96_000, null),
            new PitchFrame(144_000, 80));
        Check(MicPitchFeed.Feed(track, source) == 4, "All four frames should be accepted.");
        Check(MicPitchFeed.Feed(track, source) == 0, "Read frames should not be returned twice.");

        // 表示窓の左端を0にする(現在位置=LeadSamples)。0・48000・96000・144000は窓内の 0, 1/6, 1/3, 1/2。
        var lines = MicPitchFeed.Lines(track, KaraokeViewModel.LeadSamples);
        Check(lines.Count == 2, "The unvoiced frame should split the line into two.");
        Check(lines[0].Count == 2 && lines[1].Count == 1, "Run sizes should be 2 and 1.");
        Check(Math.Abs(lines[0][0].X - 0.0) < Tolerance && Math.Abs(lines[0][1].X - 1.0 / 6.0) < Tolerance, "Window X positions should match.");
        Check(Math.Abs(lines[0][0].Y - PitchAxis.ToNormalizedY(200.0)!.Value) < Tolerance, "200Hz should map to the same Y as PitchAxis.");
        Check(Math.Abs(lines[1][0].X - 0.5) < Tolerance && Math.Abs(lines[1][0].Y - 0.0) < Tolerance, "80Hz after the gap should map to X=0.5, Y=0.");
        return Task.CompletedTask;
    }

    /// {
    ///   責務: [OutOfOrder: 時刻が戻るフレームと同じ時刻の重複が捨てられることを確かめる]
    ///   処理: [1: 乱れた時刻のフレームを流し込み、受理件数が2件になることを確かめる]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static Task OutOfOrder()
    {
        var track = new SingerPitchTrack();
        var source = new FakePitchSource().Push(
            new PitchFrame(100, 200),
            new PitchFrame(50, 300),
            new PitchFrame(100, 400),
            new PitchFrame(200, 250));
        Check(MicPitchFeed.Feed(track, source) == 2, "Only the increasing samples should be accepted.");
        Check(track.Count == 2, "The track should keep two observations.");
        return Task.CompletedTask;
    }

    /// {
    ///   責務: [InvalidPitch: NaN・0・負数・無限大の周波数が有声として描かれないことを確かめる]
    ///   処理: [1: 不正値だけのフレームを流し込み、線が1本も出ないことを確かめる]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static Task InvalidPitch()
    {
        var track = new SingerPitchTrack();
        var source = new FakePitchSource().Push(
            new PitchFrame(1_000, double.NaN),
            new PitchFrame(2_000, 0),
            new PitchFrame(3_000, -5),
            new PitchFrame(4_000, double.PositiveInfinity));
        Check(MicPitchFeed.Feed(track, source) == 4, "Invalid frames are accepted as unvoiced observations.");
        Check(MicPitchFeed.Lines(track, 0).Count == 0, "Invalid pitch should produce no line points.");
        return Task.CompletedTask;
    }

    /// {
    ///   責務: [OutsideWindow: 表示窓の外のフレームが線に含まれないことを確かめる]
    ///   処理: [1: 窓の外(6秒より後)の点を含めて線を作り、窓内の1点だけになることを確かめる]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static Task OutsideWindow()
    {
        var track = new SingerPitchTrack();
        var source = new FakePitchSource().Push(
            new PitchFrame(0, 200),
            new PitchFrame(KaraokeViewModel.WindowSamples * 2, 300));
        MicPitchFeed.Feed(track, source);
        var lines = MicPitchFeed.Lines(track, KaraokeViewModel.LeadSamples);
        Check(lines.Count == 1 && lines[0].Count == 1, "Only the in-window point should remain.");
        return Task.CompletedTask;
    }

    /// {
    ///   責務: [EmptyAndNull: 空の入力は線を生まず、null引数は例外になることを確かめる]
    ///   処理: [
    ///     1: 空の入力を流し込み0件と空の線を確かめる,
    ///     2: nullの引数で ArgumentNullException になることを確かめる
    ///   ]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static Task EmptyAndNull()
    {
        var track = new SingerPitchTrack();
        Check(MicPitchFeed.Feed(track, new FakePitchSource()) == 0, "An empty source should accept nothing.");
        Check(MicPitchFeed.Lines(track, 0).Count == 0, "An empty track should give no lines.");
        var error = Throws<ArgumentNullException>(() => { MicPitchFeed.Feed(track, null!); return Task.CompletedTask; });
        return error;
    }
}
