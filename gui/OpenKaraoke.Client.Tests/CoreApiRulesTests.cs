using OpenKaraoke.Client;
using static OpenKaraoke.Client.Tests.Program;

namespace OpenKaraoke.Client.Tests;

/// {
///   責務: [CoreApiRulesTests: Core APIの純粋な部分(要求パスの組み立てと応答・引数の検査)をI/Oなしで確かめる]
///   フィールド: []
/// }
internal static class CoreApiRulesTests
{
    private static readonly Guid Id = Guid.Parse("11111111-2222-3333-4444-555555555555");
    private static readonly Guid Core = Guid.Parse("66666666-7777-8888-9999-000000000000");

    /// {
    ///   責務: [Session: 検査を通る歌唱セッションの状態を作る]
    ///   処理: [1: 指定のセッションIDと曲IDで既知の値だけを入れる]
    ///   引数: [sessionId: セッションID, songId: 曲ID]
    ///   戻り値: [状態]
    /// }
    private static KaraokeSessionSnapshot Session(Guid sessionId, Guid songId) => new(
        sessionId, Core, songId, "ready", 1, 1, 0, "none",
        new ClockQualityInfo("unknown"), 100, "practice", new ScoreEligibilityInfo("practice"), null, 0);

    /// {
    ///   責務: [Paths: 要求パスの組み立てと空IDの拒否を確かめる]
    ///   処理: [1: ジョブ・曲・セッションの各パスを比べる, 2: 空IDと不正なhashを拒否する]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static async Task Paths()
    {
        Check(CoreApiRules.JobPath(Id) == $"jobs/{Id:D}", "Job path changed.");
        Check(CoreApiRules.JobCancelPath(Id) == $"jobs/{Id:D}/cancel", "Job cancel path changed.");
        Check(CoreApiRules.SongPath(Id) == $"songs/{Id:D}", "Song path changed.");
        Check(CoreApiRules.QualityReportPath(Id) == $"songs/{Id:D}/quality-report", "Quality report path changed.");
        Check(CoreApiRules.KaraokeCommandPath(Id) == $"karaoke-sessions/{Id:D}/commands", "Command path changed.");
        Check(CoreApiRules.KaraokeEventsPath(Id) == $"karaoke-sessions/{Id:D}/events", "Events path changed.");
        Check(CoreApiRules.CurrentSessionPath() == "karaoke-sessions/current", "Current session path changed.");
        Check(CoreApiRules.KaraokeSessionsPath == "karaoke-sessions", "Session create path changed.");
        Check(CoreApiRules.IdentityPath == "session", "Identity path changed.");
        Check(CoreApiRules.LastEventIdValue(42) == "42", "Last-Event-ID format changed.");

        Check(CoreApiRules.SongListPath(null) == "songs?limit=100", "First song page path changed.");
        Check(CoreApiRules.SongListPath(Id) == $"songs?limit=100&after={Id:D}", "Next song page path changed.");
        var hash = new string('a', 64);
        Check(CoreApiRules.SongsBySourceAudioPath(hash) == $"songs?limit=100&source_audio_sha256={hash}", "Source audio path changed.");

        await Throws<ArgumentException>(() => { _ = CoreApiRules.JobPath(Guid.Empty); return Task.CompletedTask; });
        await Throws<ArgumentException>(() => { _ = CoreApiRules.JobCancelPath(Guid.Empty); return Task.CompletedTask; });
        await Throws<ArgumentException>(() => { _ = CoreApiRules.SongPath(Guid.Empty); return Task.CompletedTask; });
        await Throws<ArgumentException>(() => { _ = CoreApiRules.QualityReportPath(Guid.Empty); return Task.CompletedTask; });
        await Throws<ArgumentException>(() => { _ = CoreApiRules.KaraokeCommandPath(Guid.Empty); return Task.CompletedTask; });
        await Throws<ArgumentException>(() => { _ = CoreApiRules.KaraokeEventsPath(Guid.Empty); return Task.CompletedTask; });
        await Throws<ArgumentException>(() => { CoreApiRules.RequireSongId(Guid.Empty); return Task.CompletedTask; });
        foreach (var bad in new[] { new string('A', 64), new string('a', 63), new string('g', 64), null })
            await Throws<ArgumentException>(() => { _ = CoreApiRules.SongsBySourceAudioPath(bad!); return Task.CompletedTask; });
    }

    /// {
    ///   責務: [Responses: 応答の契約検査が正しい応答を通し、誤った応答を拒否することを確かめる]
    ///   処理: [1: 識別情報・ジョブ・一覧・曲・編集・セッションの正常例を通す, 2: 誤った例を拒否する]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static async Task Responses()
    {
        Check(CoreApiRules.ValidIdentity(new CoreIdentity("open-karaoke-core", 1, Core)).InstanceId == Core, "Valid identity rejected.");
        await Throws<InvalidDataException>(() => { CoreApiRules.ValidIdentity(new CoreIdentity("other", 1, Core)); return Task.CompletedTask; });
        await Throws<InvalidDataException>(() => { CoreApiRules.ValidIdentity(new CoreIdentity("open-karaoke-core", 2, Core)); return Task.CompletedTask; });
        await Throws<InvalidDataException>(() => { CoreApiRules.ValidIdentity(new CoreIdentity("open-karaoke-core", 1, Guid.Empty)); return Task.CompletedTask; });

        Check(CoreApiRules.ValidModelPackages(new ModelPackageList([new("demo", "available", null, null, null, null)])).Length == 1, "Valid packages rejected.");
        await Throws<InvalidDataException>(() => { CoreApiRules.ValidModelPackages(new ModelPackageList(null!)); return Task.CompletedTask; });
        await Throws<InvalidDataException>(() => { CoreApiRules.ValidModelPackages(new ModelPackageList([new("", "available", null, null, null, null)])); return Task.CompletedTask; });

        Check(CoreApiRules.ValidSelection(new ModelSelectionResponse(new() { ["asr"] = "demo" }))["asr"] == "demo", "Valid selection rejected.");
        await Throws<InvalidDataException>(() => { CoreApiRules.ValidSelection(new ModelSelectionResponse(null!)); return Task.CompletedTask; });
        await Throws<InvalidDataException>(() => { CoreApiRules.ValidSelection(new ModelSelectionResponse(new() { [""] = "demo" })); return Task.CompletedTask; });
        var tooMany = Enumerable.Range(0, 17).ToDictionary(i => $"role{i}", i => "m");
        await Throws<InvalidDataException>(() => { CoreApiRules.ValidSelection(new ModelSelectionResponse(tooMany)); return Task.CompletedTask; });

        Check(CoreApiRules.ValidModels(System.Text.Json.JsonSerializer.SerializeToElement(new { models = Array.Empty<int>() })).ValueKind == System.Text.Json.JsonValueKind.Object, "Valid models rejected.");
        await Throws<InvalidDataException>(() => { CoreApiRules.ValidModels(System.Text.Json.JsonSerializer.SerializeToElement(new[] { 1 })); return Task.CompletedTask; });
        await Throws<InvalidDataException>(() => { CoreApiRules.ValidModels(System.Text.Json.JsonSerializer.SerializeToElement(new { models = 1 })); return Task.CompletedTask; });

        Check(CoreApiRules.ValidJob(new JobSnapshot(Id, "test", "running", 0.5, "analysis", null, [])).Id == Id, "Valid job rejected.");
        await Throws<InvalidDataException>(() => { CoreApiRules.ValidJob(new JobSnapshot(Id, "test", "paused", 0.5, "analysis", null, [])); return Task.CompletedTask; });
        await Throws<InvalidDataException>(() => { CoreApiRules.ValidJob(new JobSnapshot(Id, "test", "running", 1.5, "analysis", null, [])); return Task.CompletedTask; });
        await Throws<InvalidDataException>(() => { CoreApiRules.ValidJob(new JobSnapshot(Id, "test", "running", double.NaN, "analysis", null, [])); return Task.CompletedTask; });
        var other = Guid.NewGuid();
        await Throws<InvalidDataException>(() => { CoreApiRules.RequireJobId(new JobSnapshot(other, "test", "running", 0, "s", null, []), Id); return Task.CompletedTask; });

        var songs = new SongListItem(Id, "t", "a", 10, null);
        Check(CoreApiRules.ValidSongList(new SongPage([songs], null)).Songs.Length == 1, "Valid song list rejected.");
        await Throws<InvalidDataException>(() => { CoreApiRules.ValidSongList(new SongPage([new SongListItem(Guid.Empty, null, null, null, null)], null)); return Task.CompletedTask; });
        await Throws<InvalidDataException>(() => { CoreApiRules.ValidSongList(new SongPage(Enumerable.Repeat(songs, 101).ToArray(), null)); return Task.CompletedTask; });
        Check(CoreApiRules.ValidSongPage(new SongPage([songs], Id)).NextAfter == Id, "Valid cursor page rejected.");
        await Throws<InvalidDataException>(() => { CoreApiRules.ValidSongPage(new SongPage([songs], Guid.NewGuid())); return Task.CompletedTask; });
        await Throws<InvalidDataException>(() => { CoreApiRules.ValidSongPage(new SongPage([], Id)); return Task.CompletedTask; });

        var manifest = new SongManifest(1, Id.ToString("D"), null, null, 48000, 100);
        var bundle = new SongBundle(manifest, new LyricsDocument([]), new NotesDocument([]));
        Check(CoreApiRules.ValidSong(bundle, Id).Song.SongId == Id.ToString("D"), "Valid song rejected.");
        await Throws<InvalidDataException>(() => { CoreApiRules.ValidSong(bundle, Guid.NewGuid()); return Task.CompletedTask; });

        Check(CoreApiRules.ValidEdit(new EditedSongResult(Id, 2, []), Id).Generation == 2, "Valid edit rejected.");
        await Throws<InvalidDataException>(() => { CoreApiRules.ValidEdit(new EditedSongResult(Guid.NewGuid(), 2, []), Id); return Task.CompletedTask; });
        await Throws<InvalidDataException>(() => { CoreApiRules.ValidEdit(new EditedSongResult(Id, 2, null!), Id); return Task.CompletedTask; });

        Check(CoreApiRules.KaraokeSessionPath(Id) == $"karaoke-sessions/{Id:D}", "Session read path changed.");
        await Throws<ArgumentException>(() => { _ = CoreApiRules.KaraokeSessionPath(Guid.Empty); return Task.CompletedTask; });

        var score = new LiveScoreInfo("active", true, null, new LiveFrameInfo("accepted", 440.0, 69, 0.0, 1024), null);
        var withScore = Session(Id, Id) with { LiveScore = score };
        Check(CoreApiRules.ValidLiveSession(Id, withScore).LiveScore == score, "Valid live session rejected.");
        Check(CoreApiRules.ValidLiveSession(Id, Session(Id, Id)).LiveScore is null, "Session without live_score rejected.");
        var finished = new LiveScoreInfo("finished", true, null, null,
            new LiveResultInfo("final", new ScoreResultInfo(new ScoreAggregateInfo(null, null, 1.0, null, 80.0, 0, 0, 0))));
        Check(CoreApiRules.ValidLiveSession(Id, Session(Id, Id) with { LiveScore = finished }).LiveScore == finished, "Final result rejected.");
        await Throws<InvalidDataException>(() => { CoreApiRules.ValidLiveSession(Guid.NewGuid(), withScore); return Task.CompletedTask; });
        await Throws<InvalidDataException>(() => { CoreApiRules.ValidLiveSession(Id, Session(Id, Id) with { LiveScore = new LiveScoreInfo("lost", true) }); return Task.CompletedTask; });
        await Throws<InvalidDataException>(() => { CoreApiRules.ValidLiveSession(Id, Session(Id, Id) with { LiveScore = new LiveScoreInfo("active", true, null, new LiveFrameInfo("weird")) }); return Task.CompletedTask; });
        await Throws<InvalidDataException>(() => { CoreApiRules.ValidLiveSession(Id, Session(Id, Id) with { LiveScore = new LiveScoreInfo("active", true, null, new LiveFrameInfo("accepted", double.NaN)) }); return Task.CompletedTask; });
        await Throws<InvalidDataException>(() => { CoreApiRules.ValidLiveSession(Id, Session(Id, Id) with { LiveScore = new LiveScoreInfo("finished", true, null, null, new LiveResultInfo("maybe", new ScoreResultInfo(new ScoreAggregateInfo(null, null, 1.0, null, 80.0, 0, 0, 0)))) }); return Task.CompletedTask; });
        await Throws<InvalidDataException>(() => { CoreApiRules.ValidLiveSession(Id, Session(Id, Id) with { LiveScore = new LiveScoreInfo("finished", true, null, null, new LiveResultInfo("final", null!)) }); return Task.CompletedTask; });

        Check(CoreApiRules.ValidCreatedSession(Session(Id, Id), Id).SongId == Id, "Valid session rejected.");
        await Throws<InvalidDataException>(() => { CoreApiRules.ValidCreatedSession(Session(Id, Guid.NewGuid()), Id); return Task.CompletedTask; });

        Check(CoreApiRules.ValidKaraokeCommandResult(new KaraokeCommandResult("applied", Session(Id, Id)), Id).Disposition == "applied", "Valid result rejected.");
        await Throws<InvalidDataException>(() => { CoreApiRules.ValidKaraokeCommandResult(new KaraokeCommandResult("lost", Session(Id, Id)), Id); return Task.CompletedTask; });
        await Throws<InvalidDataException>(() => { CoreApiRules.ValidKaraokeCommandResult(new KaraokeCommandResult("applied", Session(Guid.NewGuid(), Id)), Id); return Task.CompletedTask; });
        await Throws<InvalidDataException>(() => { CoreApiRules.ValidKaraokeCommandResult(new KaraokeCommandResult("applied", null!), Id); return Task.CompletedTask; });
    }

    /// {
    ///   責務: [Requests: 送る前の引数検査が不正な値を拒否し、正しい値を通すことを確かめる]
    ///   処理: [1: モデル選択・ミキサー・コマンド・編集・ジョブの要求を検査する]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static async Task Requests()
    {
        CoreApiRules.ValidModelSelectionRequest("asr", null);
        CoreApiRules.ValidModelSelectionRequest("asr", "demo");
        await Throws<ArgumentException>(() => { CoreApiRules.ValidModelSelectionRequest(" ", null); return Task.CompletedTask; });
        await Throws<ArgumentException>(() => { CoreApiRules.ValidModelSelectionRequest(new string('r', 33), null); return Task.CompletedTask; });
        await Throws<ArgumentException>(() => { CoreApiRules.ValidModelSelectionRequest("asr", ""); return Task.CompletedTask; });

        await Throws<ArgumentException>(() => { CoreApiRules.RequireFiniteMixer(new MixerSettings(double.NaN, 1, 0, 0, 0, 0, false, false)); return Task.CompletedTask; });

        CoreApiRules.ValidKaraokeCommand(new KaraokeCommandRequest(Core, Id, 1, new KaraokeCommandBody("play")));
        CoreApiRules.ValidKaraokeCommand(new KaraokeCommandRequest(Core, Id, 1, new KaraokeCommandBody("seek", 480)));
        await Throws<ArgumentException>(() => { CoreApiRules.ValidKaraokeCommand(new KaraokeCommandRequest(Core, Id, 1, new KaraokeCommandBody("seek"))); return Task.CompletedTask; });
        await Throws<ArgumentException>(() => { CoreApiRules.ValidKaraokeCommand(new KaraokeCommandRequest(Core, Id, 1, new KaraokeCommandBody("play", 1))); return Task.CompletedTask; });
        await Throws<ArgumentException>(() => { CoreApiRules.ValidKaraokeCommand(new KaraokeCommandRequest(Core, Id, 1, new KaraokeCommandBody("rewind"))); return Task.CompletedTask; });
        await Throws<ArgumentException>(() => { CoreApiRules.ValidKaraokeCommand(new KaraokeCommandRequest(Guid.Empty, Id, 1, new KaraokeCommandBody("play"))); return Task.CompletedTask; });

        await Throws<ArgumentNullException>(() => { CoreApiRules.ValidEditRequest(null!); return Task.CompletedTask; });
        await Throws<ArgumentException>(() => { CoreApiRules.ValidEditRequest(new EditSongRequest(1, Array.Empty<SongEditOp>())); return Task.CompletedTask; });

        await Throws<ArgumentException>(() => { CoreApiRules.RequireJobKind(new CreateJobRequest(" ")); return Task.CompletedTask; });
        CoreApiRules.RequireJobKind(new CreateJobRequest("analysis"));
    }
}
