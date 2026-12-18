using System.Text.Json;
using OpenKaraoke.Client;
using static OpenKaraoke.Client.Tests.Program;

namespace OpenKaraoke.Client.Tests;

/// {
///   責務: [SingerPitchTrackTests: 歌唱線の座標変換・無声での途切れ・epoch切替での破棄・live_score不在時の空化を、合成観測で検証する]
///   フィールド: []
///   補足: [音程の精度は主張しない。Core応答のJSON読取もここで確かめる]
/// }
internal static class SingerPitchTrackTests
{
    private const ulong Second = SongTimeline.SampleRate;

    /// {
    ///   責務: [Frame: 有声(またはnull=無声)の最新frameを作る]
    ///   処理: [1: F0Hzだけを持つLiveFrameInfoを作る]
    ///   引数: [f0: 基本周波数(Hz)。無声ならnull]
    ///   戻り値: [音程frame]
    /// }
    private static LiveScoreInfo Live(double? f0) =>
        new("active", true, null, new LiveFrameInfo("accepted", f0));

    /// {
    ///   責務: [Snapshot: 指定のepoch・位置・音程状態を持つセッション状態を作る]
    ///   処理: [1: 共通の状態を作り、live_scoreだけを差し替える]
    ///   引数: [epoch: transport_epoch, position: 曲内の位置(sample), live: 音程の現在値(無ければnull)]
    ///   戻り値: [セッション状態]
    /// }
    private static KaraokeSessionSnapshot Snapshot(ulong epoch, ulong position, LiveScoreInfo? live) =>
        PlaybackFollowerTests.Snap("playing", 1, epoch, position) with { LiveScore = live };

    /// {
    ///   責務: [Near: 浮動小数の比較を許容誤差つきで行う]
    ///   処理: [1: 差の絶対値が1e-9未満か確かめる]
    ///   引数: [actual: 実際の値, expected: 期待値]
    ///   戻り値: [近ければtrue]
    /// }
    private static bool Near(double actual, double expected) => Math.Abs(actual - expected) < 1e-9;

    /// {
    ///   責務: [Mapping: 表示窓の横位置への変換と、窓の外の観測の除外を確かめる]
    ///   処理: [
    ///     1: 現在位置10秒の窓(9秒から15秒)に対し、9秒は0、10秒は1/6、15秒は1になることを確かめる,
    ///     2: 窓の外の8秒と16秒が線に入らないことを確かめる
    ///   ]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static Task Mapping()
    {
        var track = new SingerPitchTrack();
        track.Add(8 * Second, 200);
        track.Add(9 * Second, 220);
        track.Add(10 * Second, 240);
        track.Add(15 * Second, 260);
        track.Add(16 * Second, 280);
        var runs = track.Render(10 * Second);
        Check(runs.Count == 1 && runs[0].Count == 3, "Window should hold exactly the three in-window points.");
        Check(Near(runs[0][0].X, 0.0) && Near(runs[0][0].F0Hz, 220), "Left edge should map to 0.");
        Check(Near(runs[0][1].X, 1.0 / 6.0) && Near(runs[0][1].F0Hz, 240), "Playhead should map to 1/6.");
        Check(Near(runs[0][2].X, 1.0) && Near(runs[0][2].F0Hz, 260), "Right edge should map to 1.");
        // 曲頭では窓の左側が曲の外になるため、0秒の現在位置は窓の左端-1秒から始まる。
        var head = new SingerPitchTrack();
        head.Add(0, 200);
        var headRuns = head.Render(0);
        Check(headRuns.Count == 1 && headRuns[0].Count == 1 && Near(headRuns[0][0].X, 1.0 / 6.0),
            "At the song head the playhead should still sit at 1/6.");
        return Task.CompletedTask;
    }

    /// {
    ///   責務: [Unvoiced: 無声(null・0・NaN・負)の観測で線が途切れ、有声の点は別の線へ分かれることを確かめる]
    ///   処理: [1: 有声・無声を混ぜた観測列を描き、線の数と各線の点数を確かめる]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static Task Unvoiced()
    {
        var track = new SingerPitchTrack();
        track.Add(9 * Second, 220);
        track.Add(9 * Second + Second / 2, 230);
        track.Add(9 * Second + 3 * Second / 4, null);
        track.Add(10 * Second, 240);
        track.Add(10 * Second + Second / 2, 0);
        track.Add(11 * Second, double.NaN);
        track.Add(12 * Second, -5);
        track.Add(13 * Second, 250);
        var runs = track.Render(10 * Second);
        Check(runs.Count == 3, "Unvoiced observations should split the line into three runs.");
        Check(runs[0].Count == 2 && runs[1].Count == 1 && runs[2].Count == 1, "Run sizes are wrong.");
        Check(Near(runs[2][0].F0Hz, 250), "The last voiced point lost its frequency.");
        return Task.CompletedTask;
    }

    /// {
    ///   責務: [Epoch: epoch切替で保持点を全て捨て、古いepochの観測を受け付けないことを確かめる]
    ///   処理: [
    ///     1: epoch 1で観測を2件取り込む,
    ///     2: epoch 1より古い応答は捨てる,
    ///     3: epoch 2へ切り替わると、旧epochの点が消えて新しい点だけ残る
    ///   ]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static Task Epoch()
    {
        var track = new SingerPitchTrack();
        Check(track.Observe(Snapshot(1, 9 * Second, Live(220))), "First observation should be accepted.");
        Check(track.Observe(Snapshot(1, 10 * Second, Live(230))), "Second observation should be accepted.");
        Check(track.Count == 2, "Two observations should be held in epoch 1.");
        Check(!track.Observe(Snapshot(0, 10 * Second, Live(999))) && track.Count == 2, "Older epoch must be dropped.");
        Check(track.Observe(Snapshot(2, 10 * Second + Second / 2, Live(250))), "New epoch should be accepted.");
        Check(track.Count == 1, "Epoch change should discard every held point.");
        var runs = track.Render(10 * Second + Second / 2);
        Check(runs.Count == 1 && runs[0].Count == 1 && Near(runs[0][0].F0Hz, 250), "Only the new epoch's point should remain.");
        return Task.CompletedTask;
    }

    /// {
    ///   責務: [NullScore: live_scoreが無い・セッションが無いとき、線が空になることを確かめる]
    ///   処理: [1: 観測のある線をlive_score null・セッション無しで空にする, 2: 新しい線に取り込まず空のままにする]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static Task NullScore()
    {
        var track = new SingerPitchTrack();
        track.Observe(Snapshot(1, 10 * Second, Live(230)));
        Check(track.Render(10 * Second).Count == 1, "Setup should hold one visible point.");
        track.Observe(Snapshot(1, 10 * Second, null));
        Check(track.Count == 0 && track.Render(10 * Second).Count == 0, "A null live_score should leave the track empty.");
        track.Observe(null);
        Check(track.Render(10 * Second).Count == 0, "No session should leave the track empty.");
        var fresh = new SingerPitchTrack();
        fresh.Observe(Snapshot(1, 10 * Second, null));
        Check(fresh.Render(10 * Second).Count == 0, "A fresh track with a null live_score should be empty.");
        return Task.CompletedTask;
    }

    /// {
    ///   責務: [LiveScoreJson: Core応答のlive_scoreを契約どおり読み、省略時はnullになることを確かめる]
    ///   処理: [1: live_scoreありの応答を読む, 2: live_scoreを省略した応答はLiveScoreがnullになることを確かめる]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static Task LiveScoreJson()
    {
        const string Head = """
            "session_id":"22222222-2222-2222-2222-222222222222","core_instance_id":"11111111-1111-1111-1111-111111111111",
            "song_id":"33333333-3333-3333-3333-333333333333","state":"playing","state_revision":4,"transport_epoch":2,
            "position_song_sample":96000,"position_source":"presented","clock_quality":{"kind":"unknown"},
            "duration_samples":480000,"scoring_mode":"practice","score_eligibility":{"kind":"practice"},
            "error_code":null,"stale_rejections":0
            """;
        var withScore = Parse(Head, ""","live_score":{"status":"active","eligible":true,"reason":null,"latest_frame":{"outcome":"accepted","f0_hz":220.5,"target_midi_note":57,"cent_error":-3.2,"latency":{"kind":"unknown"},"fresh_samples":480},"result":null}}""");
        Check(withScore is { LiveScore: { Status: "active", Eligible: true, Reason: null } }, "live_score was not read.");
        var frame = withScore!.LiveScore!.LatestFrame;
        Check(frame is { Outcome: "accepted", TargetMidiNote: 57, FreshSamples: 480 } && frame.F0Hz == 220.5 && frame.CentError == -3.2,
            "latest_frame fields were not read.");

        var withoutScore = Parse(Head, "");
        Check(withoutScore is not null && withoutScore.LiveScore is null, "An omitted live_score must read as null.");

        var unvoiced = Parse(Head, ""","live_score":{"status":"active","eligible":true,"latest_frame":{"outcome":"accepted","f0_hz":null}}""");
        Check(unvoiced?.LiveScore?.LatestFrame is { F0Hz: null }, "A null f0_hz must read as unvoiced.");
        return Task.CompletedTask;
    }

    /// {
    ///   責務: [Parse: 共通の応答の前半に続きを足し、契約の読取(CoreApiClient.JsonOptions)で読む]
    ///   処理: [1: 前半・続き・閉じ括弧をつなぐ, 2: スネークケースの規則で逆直列化する]
    ///   引数: [head: 共通の前半(改行を含む), tail: 続きの値(先頭のカンマを含む。無ければ空)]
    ///   戻り値: [読めた状態(JSONがnullなら null)]
    /// }
    private static KaraokeSessionSnapshot? Parse(string head, string tail) =>
        JsonSerializer.Deserialize<KaraokeSessionSnapshot>("{" + head + tail + "}", CoreApiClient.JsonOptions);
}
