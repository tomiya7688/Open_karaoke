using OpenKaraoke.Client;
using static OpenKaraoke.Client.Tests.Program;
using static OpenKaraoke.Client.Tests.PlaybackFollowerTests;

namespace OpenKaraoke.Client.Tests;

/// {
///   責務: [TransportCommandTests: 再生・一時停止・停止・シークの操作が、状態ごとに正しくCoreへ届くか、画面のシーク先ボタンと表示位置の追従が正しいかを確かめる。FakeのCoreだけを使う]
///   フィールド: [
///     Second: 1秒のsample数,
///     Allowed: 状態ごとに送ってよい操作の一覧(仕様の表。PlaybackFollowerの判定と同じ内容)
///   ]
///   補足: [実Coreと実音声は使わない。合成の曲とFakeSessionApiのみを使う]
/// }
internal static class TransportCommandTests
{
    private const ulong Second = SongTimeline.SampleRate;
    private const string Refused = "今は操作できません";
    private static readonly string[] Commands = ["play", "pause", "seek", "stop"];
    private static readonly Dictionary<string, string[]> Allowed = new()
    {
        ["preparing"] = ["stop"],
        ["ready"] = ["play", "seek", "stop"],
        ["playing"] = ["pause", "seek", "stop"],
        ["paused"] = ["play", "seek", "stop"],
        ["interrupted"] = ["stop"],
        ["finished"] = [],
        ["stopped"] = [],
        ["failed"] = [],
    };

    /// {
    ///   責務: [NewFollower: 合成の曲を表示し、指定の状態を1回取得した追従を作る]
    ///   処理: [
    ///     1: 10秒の曲を表示対象にする(曲のIDはテストの曲と同じ),
    ///     2: 追従をAttachして手動で1回取得し、指定の状態を受け取らせる
    ///   ]
    ///   引数: [api: Fakeの歌唱セッション, karaoke: 位置の反映先(曲を読み込んでから渡す)]
    ///   戻り値: [取得済みの追従]
    /// }
    private static async Task<PlaybackFollower> Following(FakeSessionApi api, KaraokeViewModel karaoke)
    {
        var follower = new PlaybackFollower(karaoke, autoPoll: false);
        follower.Attach(api, Instance, CancellationToken.None);
        follower.PollInterval = TimeSpan.FromHours(1);
        await follower.PollOnceAsync();
        return follower;
    }

    /// {
    ///   責務: [LoadSong: 10秒の合成の曲を、テストの曲のIDで表示に読み込む]
    ///   処理: [1: 曲を読み込む]
    ///   引数: [songId: 曲のID]
    ///   戻り値: [読み込んだ表示]
    /// }
    private static KaraokeViewModel LoadSong(Guid songId)
    {
        var karaoke = new KaraokeViewModel();
        karaoke.Load(new SongTimeline(SongTests.Song(10 * Second, [], [])), songId);
        return karaoke;
    }

    /// {
    ///   責務: [CanOf: 画面のボタンの有効判定(CanPlay等)を操作名で引く]
    ///   処理: [1: 操作名に対応する判定を返す]
    ///   引数: [follower: 追従, command: play | pause | seek | stop]
    ///   戻り値: [有効ならtrue]
    /// }
    private static bool CanOf(PlaybackFollower follower, string command) => command switch
    {
        "play" => follower.CanPlay,
        "pause" => follower.CanPause,
        "seek" => follower.CanSeek,
        _ => follower.CanStop,
    };

    /// {
    ///   責務: [StateGating: 状態ごとに、画面のボタンの有効判定が仕様どおりか、終了・中断の状態では操作がCoreへ届かず理由が出ることを確かめる]
    ///   処理: [
    ///     1: 状態ごとに追従を作って取得し、CanPlay/CanPause/CanSeek/CanStopが表の値と一致することを確かめる,
    ///     2: 終了・失敗・停止・中断の状態では、停止以外を送らず、中断では停止だけが届くことを確かめる,
    ///     3: 送らなかった操作は「今は操作できません」と表示されることを確かめる
    ///   ]
    ///   引数: []
    ///   戻り値: []
    ///   エラー: [InvalidOperationException: 有効判定・送信の有無が仕様と違う]
    ///   補足: [準備中・再生可能な状態で表に無い操作(例: readyでのpause)は、PlaybackFollowerの現行仕様では送られCoreが判定する。画面のボタンは無効のため届かないので、ここでは確かめない]
    /// }
    internal static async Task StateGating()
    {
        foreach (var (state, allowed) in Allowed)
        {
            var karaoke = LoadSong(SongId);
            var api = new FakeSessionApi { Current = Snap(state, 3, 1, 2 * Second) };
            var follower = await Following(api, karaoke);
            foreach (var command in Commands)
                Check(CanOf(follower, command) == allowed.Contains(command),
                    $"{state}: the button for {command} was {CanOf(follower, command)}.");
        }

        foreach (var state in new[] { "interrupted", "finished", "stopped", "failed" })
        {
            foreach (var command in Commands)
            {
                var karaoke = LoadSong(SongId);
                var api = new FakeSessionApi { Current = Snap(state, 3, 1, 2 * Second) };
                var follower = await Following(api, karaoke);
                api.OnCommand = request => Snap(state, request.ExpectedRevision + 1, 1, 2 * Second);
                var before = api.Sent.Count;
                await (command switch
                {
                    "play" => follower.PlayAsync(),
                    "pause" => follower.PauseAsync(),
                    "stop" => follower.StopAsync(),
                    _ => follower.SeekAsync(5 * Second),
                });
                var expectSend = command == "stop" && state == "interrupted";
                Check(api.Sent.Count - before == (expectSend ? 1 : 0), $"{state} + {command}: unexpected send count.");
                if (expectSend)
                    Check(api.Sent[^1].Command.Type == "stop", $"{state} + {command}: a stop was not sent.");
                else
                    Check(follower.Notice == Refused, $"{state} + {command}: the refusal was not shown.");
            }
        }
    }

    /// {
    ///   責務: [SeekTargetButton: 画面のシーク先(秒)がCoreへ正しいsampleで届き、表示が追従し、範囲外や不正値は収めることを確かめる]
    ///   処理: [
    ///     1: 3.5秒をシーク先にして実行し、seekのsampleと表示位置を確かめる,
    ///     2: 10秒を超える値は曲の長さに収め、曲末の直前のsampleで送ることを確かめる,
    ///     3: NaNは0にすることを確かめる,
    ///     4: 通常の状態の取得ではシーク先を上書きしないことを確かめる
    ///   ]
    ///   引数: []
    ///   戻り値: []
    ///   エラー: [InvalidOperationException: 送信内容・表示位置・シーク先の値が仕様と違う]
    /// }
    internal static async Task SeekTargetButton()
    {
        var karaoke = LoadSong(SongId);
        var api = new FakeSessionApi { Current = Snap("ready", 1, 1, 0) };
        var follower = await Following(api, karaoke);
        Check(follower.DurationSeconds == 10, "The duration was not read from the session.");

        follower.SeekTargetSeconds = 3.5;
        api.OnCommand = request => Snap("playing", request.ExpectedRevision + 1, 2, request.Command.SongSample!.Value);
        await follower.SeekToTargetAsync();
        var first = api.Sent.Single();
        Check(first.Command.Type == "seek" && first.Command.SongSample == Second * 7 / 2,
            "The seek target was not sent as 3.5 seconds.");
        Check(karaoke.PositionSamples == Second * 7 / 2 && follower.State == "playing", "The seek result was not shown.");

        follower.SeekTargetSeconds = 99;
        Check(follower.SeekTargetSeconds == 10, "The seek target was not clamped to the song length.");
        await follower.SeekToTargetAsync();
        var second = api.Sent[1];
        Check(second.Command.SongSample == 10 * Second - 1 && karaoke.PositionSamples == 10 * Second - 1,
            "The seek past the end was not kept before the end.");

        follower.SeekTargetSeconds = double.NaN;
        Check(follower.SeekTargetSeconds == 0, "A non-finite seek target was not treated as 0.");

        follower.SeekTargetSeconds = 2;
        api.Current = Snap("playing", 9, 2, 0);
        await follower.PollOnceAsync();
        Check(follower.SeekTargetSeconds == 2, "A status poll overwrote the seek target.");
    }

    /// {
    ///   責務: [SongMismatch: 表示中の曲と別の曲のセッションでは、操作結果の位置を表示へ反映しないことを確かめる]
    ///   処理: [
    ///     1: 別の曲のIDで表示を読み込み、再生中のセッションを取得する,
    ///     2: 表示位置は動かず、状態欄に不一致と出ることを確かめる,
    ///     3: 一時停止の結果でも位置は動かず、状態だけ反映されることを確かめる
    ///   ]
    ///   引数: []
    ///   戻り値: []
    ///   エラー: [InvalidOperationException: 別の曲の位置が表示された]
    /// }
    internal static async Task SongMismatch()
    {
        var karaoke = LoadSong(Guid.NewGuid());
        var api = new FakeSessionApi { Current = Snap("playing", 3, 1, 2 * Second) };
        var follower = await Following(api, karaoke);
        Check(karaoke.PositionSamples == 0 && follower.StatusText.Contains("一致しない"),
            "A session of another song moved the display or was not flagged.");

        api.OnCommand = request => Snap("paused", request.ExpectedRevision + 1, 1, 4 * Second);
        await follower.PauseAsync();
        Check(api.Sent.Count == 1 && follower.State == "paused" && karaoke.PositionSamples == 0,
            "A pause of another song moved the display.");
    }
}
