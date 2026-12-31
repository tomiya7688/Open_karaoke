using System.Net;
using System.Text.Json;
using OpenKaraoke.Client;
using static OpenKaraoke.Client.Tests.Program;

namespace OpenKaraoke.Client.Tests;

/// {
///   責務: [PlaybackFollowerTests: 歌唱セッションの取得・操作のAPI経路と、PlaybackFollowerの受理規則(stale破棄・シーク往復・Core切断表示)を検証する]
///   フィールド: []
/// }
internal static class PlaybackFollowerTests
{
    private const ulong Second = SongTimeline.SampleRate;
    internal static readonly Guid Instance = Guid.Parse("11111111-1111-1111-1111-111111111111");
    private static readonly Guid Session = Guid.Parse("22222222-2222-2222-2222-222222222222");
    internal static readonly Guid SongId = Guid.Parse("33333333-3333-3333-3333-333333333333");

    /// {
    ///   責務: [Snap: テスト用の状態を作る]
    ///   引数: [state, revision, epoch, position(sample), session, instance, duration]
    ///   戻り値: [状態]
    /// }
    internal static KaraokeSessionSnapshot Snap(
        string state, ulong revision, ulong epoch, ulong position, Guid? session = null, Guid? instance = null, ulong duration = 10 * Second) =>
        new(session ?? Session, instance ?? Instance, SongId, state, revision, epoch, position,
            state == "playing" ? "presented" : "committed", new ClockQualityInfo("unknown"), duration, "practice",
            new ScoreEligibilityInfo("practice"), null, 0);

    /// {
    ///   責務: [ClientRoutes: GET current / POST commands の経路・本文・404・不正値の拒否を確かめる]
    ///   処理: [1: currentの解析(measured/downgraded含む)と404のnull化, 2: コマンド本文の形(seekだけsong_sample), 3: 契約外の応答・不正な要求を拒否する]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static async Task ClientRoutes()
    {
        var calls = new List<string>();
        var body = $$"""
            {"session_id":"{{Session}}","core_instance_id":"{{Instance}}","song_id":"{{SongId}}","state":"playing",
            "state_revision":4,"transport_epoch":2,"position_song_sample":96000,"position_source":"presented",
            "clock_quality":{"kind":"measured","uncertainty_samples":240},"duration_samples":480000,"scoring_mode":"whole_song",
            "score_eligibility":{"kind":"downgraded","reason":"seek"},"error_code":null,"stale_rejections":1}
            """;
        using var client = SongTests.TestClient(async (request, _) =>
        {
            calls.Add($"{request.Method} {request.RequestUri!.PathAndQuery} {(request.Content is null ? "" : await request.Content.ReadAsStringAsync())}");
            return request.Method == HttpMethod.Get
                ? SongTests.Raw(body)
                : SongTests.Raw($$"""{"disposition":"applied","snapshot":{{body}}}""");
        });
        var current = await client.GetCurrentKaraokeSessionAsync();
        Check(current is { State: "playing", StateRevision: 4, TransportEpoch: 2, PositionSongSample: 96000 } &&
            current.ClockQuality is { Kind: "measured", UncertaintySamples: 240 } &&
            current.ScoreEligibility is { Kind: "downgraded", Reason: "seek" }, "The session snapshot was not parsed.");
        var seek = new KaraokeCommandRequest(Instance, Guid.Parse("44444444-4444-4444-4444-444444444444"), 4, new("seek", 48000));
        var result = await client.SendKaraokeCommandAsync(Session, seek);
        await client.SendKaraokeCommandAsync(Session, seek with { Command = new("pause") });
        Check(result.Disposition == "applied" && calls[0] == "GET /karaoke-sessions/current ", "Unexpected current request: " + calls[0]);
        Check(calls[1] == $"GET /karaoke-sessions/{Session:D} ", "Unexpected live read request: " + calls[1]);
        Check(calls[2].StartsWith($"POST /karaoke-sessions/{Session:D}/commands {{") && calls[2].Contains("\"expected_revision\":4") &&
            calls[2].Contains("\"command\":{\"type\":\"seek\",\"song_sample\":48000}") && calls[2].Contains("\"core_instance_id\""),
            "Unexpected seek request: " + calls[2]);
        Check(calls[3].Contains("\"command\":{\"type\":\"pause\"}"), "A pause carried a position: " + calls[3]);

        using var none = SongTests.TestClient((_, _) => Task.FromResult(new HttpResponseMessage(HttpStatusCode.NotFound)));
        Check(await none.GetCurrentKaraokeSessionAsync() is null, "404 was not shown as no session.");
        using var gone = SongTests.TestClient((request, _) => Task.FromResult(request.RequestUri!.PathAndQuery == "/karaoke-sessions/current"
            ? SongTests.Raw(body)
            : new HttpResponseMessage(HttpStatusCode.NotFound)));
        Check(await gone.GetCurrentKaraokeSessionAsync() is null, "A session that ended before the live read was not shown as no session.");
        using var broken = SongTests.TestClient((_, _) => Task.FromResult(new HttpResponseMessage(HttpStatusCode.InternalServerError)));
        await Throws<CoreApiException>(() => broken.GetCurrentKaraokeSessionAsync());
        using var badState = SongTests.TestClient((_, _) => Task.FromResult(SongTests.Raw(body.Replace("\"playing\"", "\"warp\""))));
        await Throws<InvalidDataException>(() => badState.GetCurrentKaraokeSessionAsync());
        using var beyond = SongTests.TestClient((_, _) => Task.FromResult(SongTests.Raw(body.Replace("96000", "999999"))));
        await Throws<InvalidDataException>(() => beyond.GetCurrentKaraokeSessionAsync());
        using var noSong = SongTests.TestClient((_, _) => Task.FromResult(SongTests.Raw(body.Replace(SongId.ToString(), Guid.Empty.ToString()))));
        await Throws<InvalidDataException>(() => noSong.GetCurrentKaraokeSessionAsync());
        using var other = SongTests.TestClient((_, _) => Task.FromResult(SongTests.Raw($$"""{"disposition":"applied","snapshot":{{body}}}""")));
        await Throws<InvalidDataException>(() => other.SendKaraokeCommandAsync(Guid.NewGuid(), seek));
        await Throws<ArgumentException>(() => client.SendKaraokeCommandAsync(Session, seek with { Command = new("seek") }));
        await Throws<ArgumentException>(() => client.SendKaraokeCommandAsync(Session, seek with { Command = new("play", 1) }));
        await Throws<ArgumentException>(() => client.SendKaraokeCommandAsync(Session, seek with { Command = new("reboot") }));
        await Throws<ArgumentException>(() => client.SendKaraokeCommandAsync(Guid.Empty, seek));
        var denied = SongTests.TestClient((_, _) => Task.FromResult(new HttpResponseMessage(HttpStatusCode.Conflict)));
        Check((await Throws<CoreApiException>(() => denied.SendKaraokeCommandAsync(Session, seek))).StatusCode == HttpStatusCode.Conflict,
            "A command conflict lost its status.");
    }

    /// {
    ///   責務: [StaleRules: 古いrevision/epoch・後退・別Core・別セッションの更新を捨て、新epochを受理して通知することを確かめる]
    ///   処理: [
    ///     1: 最初の状態で位置が表示へ出る,
    ///     2: revisionが古い更新(StaleRevision)とepochが古い更新(StaleEpoch)を、版が新しくても捨てる,
    ///     3: 同じ版での再生位置の後退を捨て、別Core世代は捨てる,
    ///     4: 新しいepochは受理して現行epochを更新しEpochChangedを出す,
    ///     5: 別セッションはコマンド応答では捨て、取得では乗り換える,
    ///     6: 表示中の曲と別の曲では位置を動かさない
    ///   ]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static void StaleRules()
    {
        var karaoke = new KaraokeViewModel();
        karaoke.Load(new SongTimeline(SongTests.Song(10 * Second, [], [])), SongId);
        var follower = new PlaybackFollower(karaoke, autoPoll: false);
        var api = new FakeSessionApi();
        follower.Attach(api, Instance, new CancellationTokenSource().Token);
        var epochEvents = 0;
        follower.EpochChanged += (_, _) => epochEvents++;

        Check(follower.Apply(Snap("playing", 3, 2, 2 * Second), true) == ApplyResult.NewSession && karaoke.PositionSamples == 2 * Second,
            "The first snapshot was not shown.");
        Check(follower.Apply(Snap("playing", 3, 2, 3 * Second), true) == ApplyResult.Applied && karaoke.PositionSamples == 3 * Second,
            "A position update at the same revision was refused.");
        Check(follower.Apply(Snap("paused", 2, 2, 9 * Second), true) == ApplyResult.StaleRevision, "An old revision was accepted.");
        Check(follower.Apply(Snap("playing", 5, 1, 9 * Second), true) == ApplyResult.StaleEpoch, "An old epoch was accepted.");
        Check(follower.Apply(Snap("playing", 3, 2, Second), true) == ApplyResult.Regressed, "A same-revision regression was accepted.");
        Check(follower.Apply(Snap("playing", 9, 9, 9 * Second, instance: Guid.NewGuid()), true) == ApplyResult.WrongInstance,
            "Another Core generation was accepted.");
        Check(karaoke.PositionSamples == 3 * Second && follower.Revision == 3 && follower.Epoch == 2 && follower.Discarded == 4,
            $"Discarded updates changed the display: {karaoke.PositionSamples} rev {follower.Revision} epoch {follower.Epoch} dropped {follower.Discarded}.");
        Check(epochEvents == 1, "The first session should have announced a fresh epoch once.");

        Check(follower.Apply(Snap("playing", 4, 3, 7 * Second), true) == ApplyResult.EpochAdvanced && follower.Epoch == 3 &&
            karaoke.PositionSamples == 7 * Second && epochEvents == 2 && follower.EpochResets == 2,
            "A newer epoch was not accepted and announced.");
        Check(follower.Apply(Snap("paused", 5, 3, 7 * Second), true) == ApplyResult.Applied && epochEvents == 2,
            "A same-epoch update announced a reset.");

        var other = Guid.NewGuid();
        Check(follower.Apply(Snap("playing", 1, 1, Second, session: other), false) == ApplyResult.WrongSession && follower.Session!.SessionId == Session,
            "A command result for another session replaced the current one.");
        Check(follower.Apply(Snap("ready", 1, 1, 0, session: other), true) == ApplyResult.NewSession && follower.Revision == 1 && epochEvents == 3,
            "A new session was not adopted by polling.");

        var foreign = new KaraokeViewModel();
        foreign.Load(new SongTimeline(SongTests.Song(10 * Second, [], [])), Guid.NewGuid());
        var guarded = new PlaybackFollower(foreign, autoPoll: false);
        guarded.Attach(api, Instance, new CancellationTokenSource().Token);
        guarded.Apply(Snap("playing", 1, 1, 5 * Second), true);
        Check(foreign.PositionSamples == 0 && guarded.StatusText.Contains("表示中の曲"), "A different song's position moved the display.");
    }

    /// {
    ///   責務: [SeekRoundTrip: シーク往復(依頼→新epoch受理→遅れて届く旧状態の破棄)と、競合・範囲外の扱いを確かめる]
    ///   処理: [
    ///     1: 再生中の状態を取得する,
    ///     2: 曲の終端を超えるシークは終端直前へ収めて送り、最新revisionと宛先Core世代が付く,
    ///     3: 応答の新epochが反映され、遅れて届いた旧epochの状態は捨てられる,
    ///     4: 再生/一時停止/停止が順に送られ、IDが毎回違う,
    ///     5: 409は再送せず、取得し直して知らせる, 6: 422は範囲外として知らせる
    ///   ]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static async Task SeekRoundTrip()
    {
        var karaoke = new KaraokeViewModel();
        karaoke.Load(new SongTimeline(SongTests.Song(10 * Second, [], [])), SongId);
        var ids = new Queue<Guid>(Enumerable.Range(1, 20).Select(_ => Guid.NewGuid()));
        var follower = new PlaybackFollower(karaoke, ids.Dequeue, autoPoll: false);
        var api = new FakeSessionApi { Current = Snap("playing", 3, 1, 2 * Second) };
        follower.Attach(api, Instance, new CancellationTokenSource().Token);
        follower.PollInterval = TimeSpan.FromHours(1);
        await follower.PollOnceAsync();
        Check(follower.IsPlaying && follower.CanSeek && follower.CanPause && !follower.CanPlay && karaoke.PositionSamples == 2 * Second,
            "A playing session was not followed.");

        api.OnCommand = request => Snap("playing", request.ExpectedRevision + 1, 2, request.Command.SongSample!.Value);
        await follower.SeekAsync(99 * Second);
        var sent = api.Sent.Single();
        Check(sent.Command.Type == "seek" && sent.Command.SongSample == 10 * Second - 1 && sent.ExpectedRevision == 3 && sent.CoreInstanceId == Instance,
            "The seek request was wrong.");
        Check(follower.Epoch == 2 && follower.Revision == 4 && karaoke.PositionSamples == 10 * Second - 1, "The seek result was not shown.");

        api.Current = Snap("playing", 3, 1, 2 * Second);
        await follower.PollOnceAsync();
        Check(follower.Epoch == 2 && karaoke.PositionSamples == 10 * Second - 1 && follower.Discarded == 1,
            "A late snapshot from before the seek replaced the new position.");

        api.OnCommand = request => Snap("paused", request.ExpectedRevision + 1, request.Command.Type == "pause" ? 3UL : 2UL, 5 * Second);
        await follower.PauseAsync();
        Check(follower.State == "paused" && follower.CanPlay && !follower.IsPlaying, "Pause was not reflected.");
        api.OnCommand = request => Snap("playing", request.ExpectedRevision + 1, 4, 5 * Second);
        await follower.PlayAsync();
        api.OnCommand = request => Snap("stopped", request.ExpectedRevision + 1, 5, 5 * Second);
        await follower.StopAsync();
        Check(api.Sent.Select(r => r.Command.Type).SequenceEqual(["seek", "pause", "play", "stop"]) &&
            api.Sent.Select(r => r.CommandId).Distinct().Count() == 4 && follower.State == "stopped" && !follower.CanStop,
            "Pause/play/stop did not reach Core in order.");
        await follower.PlayAsync();
        Check(api.Sent.Count == 4 && follower.Notice.Length > 0, "A command was sent after the session ended.");

        // 409: 再送せず、状態を取得し直す。
        var live = new FakeSessionApi { Current = Snap("playing", 3, 1, 2 * Second) };
        var again = new PlaybackFollower(new KaraokeViewModel(), autoPoll: false);
        again.Attach(live, Instance, new CancellationTokenSource().Token);
        again.PollInterval = TimeSpan.FromHours(1);
        await again.PollOnceAsync();
        live.Current = Snap("paused", 7, 2, 4 * Second);
        live.Fail = HttpStatusCode.Conflict;
        await again.SeekAsync(Second);
        Check(live.Sent.Count == 1 && again.Revision == 7 && again.State == "paused" && again.Notice.Contains("もう一度"),
            "A conflict was retried or the state was not refreshed.");
        live.Fail = HttpStatusCode.UnprocessableEntity;
        await again.SeekAsync(Second);
        Check(live.Sent.Count == 2 && again.Notice.Contains("シークできません") && again.Link == FollowerLink.Following, "A rejected seek was not explained.");
        live.Fail = HttpStatusCode.ServiceUnavailable;
        await again.PlayAsync();
        Check(again.Link == FollowerLink.CoreLost && !again.CanPlay, "A failed command did not show the lost Core.");
    }

    /// {
    ///   責務: [CoreLoss: Core切断・中断・セッション消滅・再接続を、旧位置で再生中に見せず、自動再開もしないことを確かめる]
    ///   処理: [
    ///     1: 取得失敗でCoreLostになり、再生中・操作可でなくなる,
    ///     2: 次の取得成功で復帰する,
    ///     3: interruptedは再生中と見せず位置も動かさない,
    ///     4: 404(null)でセッション無しになり、その後の取得は拒否理由の表示を消さない,
    ///     5: Detachで未接続になり、再接続(新Core世代)では旧世代の状態を捨て、コマンドを自動で送らない
    ///   ]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static async Task CoreLoss()
    {
        var karaoke = new KaraokeViewModel();
        karaoke.Load(new SongTimeline(SongTests.Song(10 * Second, [], [])), SongId);
        var follower = new PlaybackFollower(karaoke, autoPoll: false);
        var api = new FakeSessionApi { Current = Snap("playing", 3, 1, 2 * Second) };
        Check(follower.Link == FollowerLink.Detached && follower.StatusText.Contains("接続すると"), "A detached follower claimed a state.");
        follower.Attach(api, Instance, new CancellationTokenSource().Token);
        follower.PollInterval = TimeSpan.FromHours(1);
        await follower.PollOnceAsync();
        Check(follower.IsPlaying, "Setup failed.");

        api.ThrowOnPoll = new HttpRequestException("down");
        await follower.PollOnceAsync();
        Check(follower.Link == FollowerLink.CoreLost && !follower.IsPlaying && !follower.CanPause && !follower.CanStop &&
            follower.StatusText.Contains("通信できません") && follower.ClockQualityText == "—", "A lost Core still looked playing.");
        api.ThrowOnPoll = null;
        await follower.PollOnceAsync();
        Check(follower.IsPlaying, "The follower did not recover.");

        api.Current = Snap("interrupted", 4, 2, 2 * Second);
        await follower.PollOnceAsync();
        Check(!follower.IsPlaying && !follower.CanPlay && !follower.CanSeek && follower.CanStop && follower.StatusText.Contains("中断") &&
            karaoke.PositionSamples == 2 * Second, "An interrupted session looked playing.");

        // 中断中でも停止は送れる(再開は自動でしない)。
        api.OnCommand = request => Snap("stopped", request.ExpectedRevision + 1, 3, 2 * Second);
        await follower.StopAsync();
        Check(api.Sent.Count == 1 && api.Sent[0].Command.Type == "stop" && follower.State == "stopped", "Stop was refused while interrupted.");
        api.Sent.Clear();

        api.Current = null;
        await follower.PollOnceAsync();
        Check(follower.Link == FollowerLink.NoSession && follower.Session is null && !follower.IsPlaying, "A vanished session was kept.");

        // セッションが無いままの取得は状態の変化ではないため、操作の拒否理由を消さない。
        await follower.PlayAsync();
        await follower.PollOnceAsync();
        Check(follower.Notice == "今は操作できません", "Polling without a session erased the refusal notice: " + follower.Notice);

        api.Current = Snap("playing", 5, 2, 2 * Second);
        await follower.PollOnceAsync();
        follower.Detach();
        Check(follower.Link == FollowerLink.Detached && follower.Session is null && !follower.CanStop, "Detach kept the session.");

        // 再接続は新しいCore世代。旧世代のセッションは受理せず、何も自動送信しない。
        var restarted = Guid.NewGuid();
        follower.Attach(api, restarted, new CancellationTokenSource().Token);
        follower.PollInterval = TimeSpan.FromHours(1);
        await follower.PollOnceAsync();
        Check(follower.Link == FollowerLink.NoSession && follower.Discarded == 1 && api.Sent.Count == 0 && !follower.IsPlaying,
            "A stale-generation session was resumed after reconnecting.");
    }

    /// {
    ///   責務: [CommandRaces: 待機中のセッション切替と、切断後に遅れて失敗する操作を安全に扱うことを確かめる]
    ///   処理: [
    ///     1: 操作の応答待ちの間に別セッションへ切り替わっても、待機していた旧セッション宛の操作は新セッションへ送らない,
    ///     2: 切断後に遅れて失敗した操作は例外を出さず、表示も変えない
    ///   ]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static async Task CommandRaces()
    {
        var karaoke = new KaraokeViewModel();
        karaoke.Load(new SongTimeline(SongTests.Song(10 * Second, [], [])), SongId);
        var follower = new PlaybackFollower(karaoke, autoPoll: false);
        var api = new FakeSessionApi { Current = Snap("playing", 3, 1, 2 * Second) };
        follower.Attach(api, Instance, new CancellationTokenSource().Token);
        await follower.PollOnceAsync();
        api.Hold = new TaskCompletionSource();
        api.OnCommand = request => Snap("playing", request.ExpectedRevision + 1, 2, 4 * Second);
        var first = follower.SeekAsync(4 * Second);
        await api.Entered.Task;
        var queued = follower.StopAsync();
        var other = Guid.NewGuid();
        api.Current = Snap("ready", 1, 1, 0, session: other);
        await follower.PollOnceAsync();
        api.Hold.SetResult();
        await first;
        await queued;
        Check(api.Sent.Count == 1 && follower.Session!.SessionId == other && follower.Notice.Contains("切り替わった"),
            "A command queued for the old session was sent to the new one.");

        var late = new FakeSessionApi { Current = Snap("playing", 3, 1, 2 * Second), Hold = new TaskCompletionSource(), Fail = HttpStatusCode.ServiceUnavailable };
        var detached = new PlaybackFollower(new KaraokeViewModel(), autoPoll: false);
        detached.Attach(late, Instance, new CancellationTokenSource().Token);
        await detached.PollOnceAsync();
        var pending = detached.PauseAsync();
        await late.Entered.Task;
        detached.Detach();
        late.Hold.SetResult();
        await pending;
        Check(detached.Link == FollowerLink.Detached, "A late failure changed a detached follower.");
    }

    /// {
    ///   責務: [PollingLoop: 取得ループが一定間隔で動き、Detachで止まることを確かめる]
    ///   処理: [1: 10ms間隔で数回取得される, 2: Detach後は取得が増えない, 3: 切断中の取得失敗でも停止しない]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static async Task PollingLoop()
    {
        var api = new FakeSessionApi { Current = Snap("ready", 1, 1, 0), ThrowOnPoll = new HttpRequestException("down") };
        var follower = new PlaybackFollower(new KaraokeViewModel()) { PollInterval = TimeSpan.FromMilliseconds(10) };
        follower.Attach(api, Instance, CancellationToken.None);
        await WaitFor(() => api.Polls >= 3);
        Check(follower.Link == FollowerLink.CoreLost, "A failing poll stopped the loop or hid the loss.");
        api.ThrowOnPoll = null;
        await WaitFor(() => follower.Link == FollowerLink.Following);
        follower.Detach();
        await follower.Idle.WaitAsync(TimeSpan.FromSeconds(5));
        var polls = api.Polls;
        await Task.Delay(80);
        Check(api.Polls == polls, "The loop kept polling after Detach.");
    }

    /// {
    ///   責務: [ShellLifecycle: 画面の接続でPlaybackが始まり、切断で未接続へ戻ることを確かめる]
    ///   処理: [1: 接続後に状態を取得して追従する, 2: 切断でPlaybackが未接続になる]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static async Task ShellLifecycle()
    {
        var api = new FakeSessionApi { Current = Snap("ready", 1, 1, 0) };
        await using var shell = new ShellViewModel((_, _, _, _) => Task.FromResult<ICoreConnection>(new FakeSessionConnection(api)));
        await shell.ConnectAsync();
        await WaitFor(() => shell.Playback.Link == FollowerLink.Following);
        Check(shell.Playback.CanPlay, "The shell did not attach the follower.");
        await shell.DisconnectAsync();
        Check(shell.Playback.Link == FollowerLink.Detached && !shell.Playback.CanPlay, "The shell kept the session after disconnect.");
    }

    /// {
    ///   責務: [CreateRoutes: 歌唱セッション作成のHTTP経路を、成功(201 ready)・failed(device_unavailable)・409・404で確かめる]
    ///   処理: [1: POST karaoke-sessions と song_id だけの本文, 2: failedも201の状態として返す, 3: 409/404はCoreApiExceptionで状態を保つ]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static async Task CreateRoutes()
    {
        var calls = new List<string>();
        string Body(string state, string? error) => $$"""
            {"session_id":"{{Session}}","core_instance_id":"{{Instance}}","song_id":"{{SongId}}","state":"{{state}}",
            "state_revision":1,"transport_epoch":1,"position_song_sample":0,"position_source":"none",
            "clock_quality":{"kind":"unknown"},"duration_samples":480000,"scoring_mode":"practice",
            "score_eligibility":{"kind":"practice"},"error_code":{{(error is null ? "null" : $"\"{error}\"")}},"stale_rejections":0}
            """;
        HttpResponseMessage Created(string json) => new(HttpStatusCode.Created) { Content = new StringContent(json, System.Text.Encoding.UTF8, "application/json") };
        using var ok = SongTests.TestClient(async (request, _) =>
        {
            calls.Add($"{request.Method} {request.RequestUri!.PathAndQuery} {await request.Content!.ReadAsStringAsync()}");
            return Created(Body("ready", null));
        });
        var ready = await ok.CreateKaraokeSessionAsync(SongId);
        Check(ready.State == "ready" && ready.SongId == SongId, "The created session was not returned.");
        Check(calls[0] == $"POST /karaoke-sessions {{\"song_id\":\"{SongId:D}\"}}", "Unexpected create request: " + calls[0]);

        using var failed = SongTests.TestClient((_, _) => Task.FromResult(Created(Body("failed", "device_unavailable"))));
        var lost = await failed.CreateKaraokeSessionAsync(SongId);
        Check(lost.State == "failed" && lost.ErrorCode == "device_unavailable" && lost.IsTerminal, "A failed creation was not returned as a state.");

        using var busy = SongTests.TestClient((_, _) => Task.FromResult(new HttpResponseMessage(HttpStatusCode.Conflict)));
        Check((await Throws<CoreApiException>(() => busy.CreateKaraokeSessionAsync(SongId))).StatusCode == HttpStatusCode.Conflict, "409 lost its status.");
        using var missing = SongTests.TestClient((_, _) => Task.FromResult(new HttpResponseMessage(HttpStatusCode.NotFound)));
        Check((await Throws<CoreApiException>(() => missing.CreateKaraokeSessionAsync(SongId))).StatusCode == HttpStatusCode.NotFound, "404 lost its status.");
        await Throws<ArgumentException>(() => ok.CreateKaraokeSessionAsync(Guid.Empty));
        await Throws<InvalidDataException>(() => ok.CreateKaraokeSessionAsync(Guid.NewGuid()));
    }

    /// {
    ///   責務: [ShellSing: 画面の「歌う」操作が、作成した状態で追従を始め、failed・409・404をエラー文言にすることを確かめる]
    ///   処理: [1: 曲を選んで作成しready追従, 2: failedはdevice_unavailable文言, 3: 409と404は別々の文言]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static async Task ShellSing()
    {
        var api = new FakeSessionApi { Songs = [new SongListItem(SongId, "t", "a", 10 * Second, null)] };
        await using var shell = new ShellViewModel((_, _, _, _) => Task.FromResult<ICoreConnection>(new FakeSessionConnection(api)));
        await shell.ConnectAsync();
        await shell.RefreshSongsAsync();
        shell.SelectedSong = shell.Songs[0];
        Check(shell.CanSing, "Singing was not allowed for a selected song.");

        api.Create = _ => Snap("ready", 1, 1, 0);
        await shell.SingSelectedSongAsync();
        Check(api.Created.Count == 1 && api.Created[0] == SongId && shell.Error.Length == 0 && shell.Playback.CanPlay, "The created session was not followed.");

        api.Create = _ => Snap("failed", 2, 1, 0, session: Guid.NewGuid()) with { ErrorCode = "device_unavailable" };
        await shell.SingSelectedSongAsync();
        Check(shell.Error.Contains("デバイス") && !shell.Playback.CanPlay, "A failed session was not shown as an error: " + shell.Error);

        api.Create = _ => throw new CoreApiException(HttpStatusCode.Conflict);
        await shell.SingSelectedSongAsync();
        var busy = shell.Error;
        Check(busy.Contains("稼働中"), "409 was not shown: " + busy);
        api.Create = _ => throw new CoreApiException(HttpStatusCode.NotFound);
        await shell.SingSelectedSongAsync();
        Check(shell.Error.Contains("伴奏") && shell.Error != busy, "404 was not shown: " + shell.Error);
        Check(shell.CanSing, "Singing stayed locked after a failure.");
    }

    private static async Task WaitFor(Func<bool> condition)
    {
        for (var i = 0; i < 500 && !condition(); i++) await Task.Delay(10);
        Check(condition(), "The expected state did not appear in time.");
    }

    /// {
    ///   責務: [FakeSessionApi: 歌唱セッションの取得・コマンドをテストから操作できるFake]
    ///   フィールド: [Current: 取得で返す状態, ThrowOnPoll: 取得を失敗させる, Fail: コマンドをこのHTTP状態で拒否する, OnCommand: コマンドから結果の状態を作る, Sent: 受け取ったコマンド, Polls: 取得回数]
    /// }
    /// {
    ///   責務: [KeySeek: キー操作のシークがボタンと同じくCoreへseekコマンドとして送られ、対象外のキーは送らないことを確かめる]
    ///   処理: [
    ///     1: 再生中の状態を取得する,
    ///     2: Rightキーは現在位置から5秒先の移動先でseekを1件送り、応答を反映する,
    ///     3: 対象外のキー(Space)は何も送らずfalseを返す
    ///   ]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static async Task KeySeek()
    {
        var karaoke = new KaraokeViewModel();
        karaoke.Load(new SongTimeline(SongTests.Song(20 * Second, [], [])), SongId);
        var follower = new PlaybackFollower(karaoke, autoPoll: false);
        var api = new FakeSessionApi { Current = Snap("playing", 3, 1, 2 * Second, duration: 20 * Second) };
        follower.Attach(api, Instance, new CancellationTokenSource().Token);
        await follower.PollOnceAsync();
        api.OnCommand = request => Snap("playing", request.ExpectedRevision + 1, 2, request.Command.SongSample!.Value, duration: 20 * Second);

        var handled = await follower.SeekByKeyAsync("Right", 2 * Second, 20 * Second);
        var sent = api.Sent.Single();
        Check(handled && sent.Command.Type == "seek" && sent.Command.SongSample == 7 * Second && sent.ExpectedRevision == 3 && sent.CoreInstanceId == Instance,
            "The key seek did not go through Core as a seek command.");
        Check(follower.Revision == 4 && karaoke.PositionSamples == 7 * Second, "The key seek result was not shown.");

        var ignored = await follower.SeekByKeyAsync("Space", 2 * Second, 20 * Second);
        Check(!ignored && api.Sent.Count == 1, "A non-seek key was sent to Core.");
    }

    /// {
    ///   責務: [SseSubscription: SSE購読でsnapshot/stateのlive_scoreと位置をリアルタイムに反映することを確かめる]
    ///   処理: [1: SSEでplaying(live_score付き)とfinishedを流す, 2: ポーリングを増やさず状態と位置とLiveScoreが反映されることを確認する]
    ///   引数: []
    ///   戻り値: [完了するTask]
    /// }
    internal static async Task SseSubscription()
    {
        var snake = new JsonSerializerOptions { PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower };
        var karaoke = new KaraokeViewModel();
        karaoke.Load(new SongTimeline(SongTests.Song(20 * Second, [], [])), SongId);
        var follower = new PlaybackFollower(karaoke) { PollInterval = TimeSpan.FromMilliseconds(20) };
        var initial = Snap("ready", 1, 0, 0, duration: 20 * Second);
        var playing = Snap("playing", 2, 0, 3 * Second, duration: 20 * Second) with
        {
            LiveScore = new LiveScoreInfo("active", true, null, new LiveFrameInfo("accepted", 440.0, 69, 0.0, 1024), null)
        };
        var finished = Snap("finished", 3, 0, 20 * Second, duration: 20 * Second);
        string sseBody =
            "event: snapshot\ndata: " + JsonSerializer.Serialize(new
            {
                event_seq = 1,
                core_instance_id = Instance,
                session_id = Session,
                state_revision = 2,
                transport_epoch = 0,
                snapshot = playing,
            }, snake) + "\n\n" +
            "event: state\ndata: " + JsonSerializer.Serialize(new
            {
                event_seq = 2,
                core_instance_id = Instance,
                session_id = Session,
                state_revision = 3,
                transport_epoch = 0,
                snapshot = finished,
            }, snake) + "\n\n";
        var sseOpened = 0;
        FakeSessionApi? api = null;
        api = new FakeSessionApi
        {
            Current = initial,
            OnEvents = (_, _, _) =>
            {
                Interlocked.Increment(ref sseOpened);
                if (sseOpened == 1) api!.Current = finished;
                return Task.FromResult(new HttpResponseMessage(HttpStatusCode.OK)
                {
                    Content = new StringContent(sseBody, System.Text.Encoding.UTF8, "text/event-stream"),
                });
            },
        };

        using var cts = new CancellationTokenSource();
        follower.Attach(api, Instance, cts.Token);
        var deadline = DateTime.UtcNow.AddSeconds(3);
        while (follower.State != "finished" && DateTime.UtcNow < deadline) await Task.Delay(10);
        cts.Cancel();
        await follower.Idle;
        Check(follower.State == "finished" && karaoke.PositionSamples == 20 * Second, "SSE subscription did not drive follower to finished.");
        Check(sseOpened == 1, $"Expected SSE to open once, opened={sseOpened}");
    }

    /// {
    ///   責務: [SseGapResync: SSEのgapイベント受信時にGetCurrentKaraokeSessionAsyncで再同期することを確かめる]
    ///   処理: [1: gapとfinishedを順に返す, 2: gap受信時にポーリング再取得が走ることを確認する]
    ///   引数: []
    ///   戻り値: [完了するTask]
    /// }
    internal static async Task SseGapResync()
    {
        var snake = new JsonSerializerOptions { PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower };
        var karaoke = new KaraokeViewModel();
        karaoke.Load(new SongTimeline(SongTests.Song(20 * Second, [], [])), SongId);
        var follower = new PlaybackFollower(karaoke) { PollInterval = TimeSpan.FromMilliseconds(20) };
        var initial = Snap("ready", 1, 0, 0, duration: 20 * Second);
        var synced = Snap("playing", 5, 1, 8 * Second, duration: 20 * Second);
        var finished = Snap("finished", 6, 1, 20 * Second, duration: 20 * Second);
        string sseBody =
            "event: gap\ndata: " + JsonSerializer.Serialize(new
            {
                oldest_event_seq = 1,
                event_seq = 10,
                core_instance_id = Instance,
                session_id = Session,
                state_revision = 5,
                transport_epoch = 1,
                snapshot = synced,
            }, snake) + "\n\n" +
            "event: state\ndata: " + JsonSerializer.Serialize(new
            {
                event_seq = 11,
                core_instance_id = Instance,
                session_id = Session,
                state_revision = 6,
                transport_epoch = 1,
                snapshot = finished,
            }, snake) + "\n\n";
        FakeSessionApi? api = null;
        api = new FakeSessionApi
        {
            Current = initial,
            OnEvents = (_, _, _) =>
            {
                api!.Current = synced;
                return Task.FromResult(new HttpResponseMessage(HttpStatusCode.OK)
                {
                    Content = new StringContent(sseBody, System.Text.Encoding.UTF8, "text/event-stream"),
                });
            },
        };
        using var cts = new CancellationTokenSource();
        follower.Attach(api, Instance, cts.Token);
        var deadline = DateTime.UtcNow.AddSeconds(3);
        while (follower.State != "finished" && DateTime.UtcNow < deadline) await Task.Delay(10);
        cts.Cancel();
        await follower.Idle;
        Check(follower.State == "finished" && api.Polls >= 2, $"Expected gap resync poll, polls={api.Polls}, state={follower.State}");
    }

    /// {
    ///   責務: [SseFallbackToPolling: SSEが429で失敗した時にCoreLostにせずポーリングで追従継続することを確かめる]
    ///   処理: [1: SSEで429を返す, 2: ポーリングが継続してplayingを受理しCoreLostにならないことを確認する]
    ///   引数: []
    ///   戻り値: [完了するTask]
    /// }
    internal static async Task SseFallbackToPolling()
    {
        var karaoke = new KaraokeViewModel();
        karaoke.Load(new SongTimeline(SongTests.Song(20 * Second, [], [])), SongId);
        var follower = new PlaybackFollower(karaoke) { PollInterval = TimeSpan.FromMilliseconds(15) };
        var api = new FakeSessionApi
        {
            Current = Snap("ready", 1, 0, 0, duration: 20 * Second),
            OnEvents = (_, _, _) => throw new CoreApiException(HttpStatusCode.TooManyRequests),
        };
        using var cts = new CancellationTokenSource();
        follower.Attach(api, Instance, cts.Token);
        var deadline = DateTime.UtcNow.AddSeconds(3);
        while (api.Polls < 3 && DateTime.UtcNow < deadline) await Task.Delay(10);
        api.Current = Snap("playing", 2, 0, 4 * Second, duration: 20 * Second);
        deadline = DateTime.UtcNow.AddSeconds(3);
        while (follower.State != "playing" && DateTime.UtcNow < deadline) await Task.Delay(10);
        cts.Cancel();
        await follower.Idle;
        Check(follower.Link == FollowerLink.Following && follower.State == "playing" && karaoke.PositionSamples == 4 * Second,
            $"Fallback polling did not follow playing state: link={follower.Link} state={follower.State}");
    }

    internal sealed class FakeSessionApi : ICoreApi
    {
        public KaraokeSessionSnapshot? Current { get; set; }
        public Exception? ThrowOnPoll { get; set; }
        public HttpStatusCode? Fail { get; set; }
        public Func<KaraokeCommandRequest, KaraokeSessionSnapshot>? OnCommand { get; set; }
        public List<KaraokeCommandRequest> Sent { get; } = [];
        public int Polls;
        public TaskCompletionSource? Hold { get; set; }
        public SongListItem[] Songs { get; set; } = [];
        public Func<Guid, KaraokeSessionSnapshot>? Create { get; set; }
        public List<Guid> Created { get; } = [];
        public Func<Guid, ulong?, CancellationToken, Task<HttpResponseMessage>>? OnEvents { get; set; }
        public bool SupportsSessionEvents => OnEvents is not null;
        public Task<HttpResponseMessage> OpenSessionEventsAsync(Guid sessionId, ulong? after, CancellationToken cancellationToken = default) =>
            OnEvents!(sessionId, after, cancellationToken);

        public Task<KaraokeSessionSnapshot> CreateKaraokeSessionAsync(Guid songId, CancellationToken cancellationToken = default)
        {
            Created.Add(songId);
            try { return Task.FromResult(Create!(songId)); }
            catch (Exception error) { return Task.FromException<KaraokeSessionSnapshot>(error); }
        }
        public TaskCompletionSource Entered { get; } = new(TaskCreationOptions.RunContinuationsAsynchronously);

        public Task<KaraokeSessionSnapshot?> GetCurrentKaraokeSessionAsync(CancellationToken cancellationToken = default)
        {
            Interlocked.Increment(ref Polls);
            return ThrowOnPoll is { } error ? Task.FromException<KaraokeSessionSnapshot?>(error) : Task.FromResult(Current);
        }

        public async Task<KaraokeCommandResult> SendKaraokeCommandAsync(Guid sessionId, KaraokeCommandRequest request, CancellationToken cancellationToken = default)
        {
            Sent.Add(request);
            if (Hold is { } hold)
            {
                Entered.TrySetResult();
                await hold.Task;
            }
            if (Fail is { } status) throw new CoreApiException(status);
            var snapshot = OnCommand!(request);
            Current = snapshot;
            return new KaraokeCommandResult("applied", snapshot);
        }

        public Task<CoreIdentity> GetIdentityAsync(CancellationToken cancellationToken = default) => Task.FromResult(new CoreIdentity("open-karaoke-core", 1, Instance));
        public Task<JsonElement> GetModelsAsync(CancellationToken cancellationToken = default) => Task.FromResult(JsonSerializer.SerializeToElement(new { models = Array.Empty<object>() }));
        public Task<ModelPackageItem[]> GetModelPackagesAsync(CancellationToken cancellationToken = default) => Task.FromResult<ModelPackageItem[]>([]);
        public Task<JobSnapshot> CreateJobAsync(CreateJobRequest job, CancellationToken cancellationToken = default) => throw new NotSupportedException();
        public Task<JobSnapshot> GetJobAsync(Guid id, CancellationToken cancellationToken = default) => throw new NotSupportedException();
        public Task<JobSnapshot> CancelJobAsync(Guid id, CancellationToken cancellationToken = default) => throw new NotSupportedException();
        public IAsyncEnumerable<JobSnapshot> WatchJobAsync(Guid id, CancellationToken cancellationToken = default) => throw new NotSupportedException();
        public Task<SongPage> ListSongsAsync(Guid? after = null, CancellationToken cancellationToken = default) => Task.FromResult(new SongPage(Songs, null));
        public Task<SongBundle> GetSongAsync(Guid id, CancellationToken cancellationToken = default) => throw new NotSupportedException();
    }

    /// {
    ///   責務: [FakeSessionConnection: FakeSessionApiを持つ接続]
    ///   フィールド: [api: 共有するFakeSessionApi]
    /// }
    private sealed class FakeSessionConnection(FakeSessionApi api) : ICoreConnection
    {
        public ICoreApi Api => api;
        public Guid InstanceId => Instance;
        public ValueTask DisposeAsync() => ValueTask.CompletedTask;
    }
}
