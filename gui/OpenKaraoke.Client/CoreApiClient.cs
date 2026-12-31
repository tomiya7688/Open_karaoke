using System.Net;
using System.Net.Http.Headers;
using System.Runtime.CompilerServices;
using System.Text.Json;
using System.Text.Json.Serialization;

[assembly: InternalsVisibleTo("OpenKaraoke.Client.Tests")]

namespace OpenKaraoke.Client;

public sealed record CoreIdentity(string Service, int ApiVersion, Guid InstanceId);
/// {
///   責務: [CreateJobRequest: Core Jobの作成要求。kindに応じてanalysis/audio_import/song_importのどれか1つだけを付ける]
///   フィールド: [Kind: Job種別, Analysis: 解析の入力(analysis.*), AudioImport: 元音源の取り込み(audio.import), SongImport: 曲の登録(song.import)]
/// }
public sealed record CreateJobRequest(string Kind, object? Analysis = null, object? AudioImport = null, object? SongImport = null);

/// {
///   責務: [ImportedSongInfo: 完了したsong.import Jobが返す、登録済みの曲]
///   フィールド: [SongId: 曲ID, Reused: 既に同じ曲があり再利用したか]
/// }
public sealed record ImportedSongInfo(Guid SongId, bool Reused);
public sealed record JobSnapshot(
    Guid Id, string Kind, string Status, double Progress, string Stage,
    string? Error, string[] Artifacts,
    string? ModelId = null, string? ModelSource = null, string? SelectedModelId = null,
    string? SelectionFallbackReason = null, System.Text.Json.JsonElement? ModelPlan = null,
    ImportedSongInfo? ImportedSong = null, string? AudioSha256 = null)
{
    public bool IsTerminal => Status is "completed" or "failed" or "cancelled";
}

/// {
///   責務: [ModelPackageItem: 利用者が置いたモデルパッケージ1件の検出結果。利用不可でも理由つきで返る]
///   フィールド: [Id: パッケージID, Status: available等の利用可否, Name: 表示名, Version: 版, Role: 役割, Error: 利用できない理由]
/// }
public sealed record ModelPackageItem(string Id, string Status, string? Name, string? Version, string? Role, string? Error);

/// {
///   責務: [ModelPackageList: GET /model-packages の応答]
///   フィールド: [Packages: 検出したパッケージ一覧]
/// }
public sealed record ModelPackageList(ModelPackageItem[] Packages);

/// {
///   責務: [ModelSelectionResponse: GET/POST /model-selection の応答]
///   フィールド: [Selection: role名から選択中のモデルIDへの対応(選べなくなったものは含まれない)]
/// }
public sealed record ModelSelectionResponse(Dictionary<string, string> Selection);

/// {
///   責務: [ModelSelectionRequest: POST /model-selection の本文]
///   フィールド: [Role: 対象role, ModelId: 選ぶモデルID。nullで解除]
/// }
public sealed record ModelSelectionRequest(string Role, string? ModelId);

/// {
///   責務: [MixerSettings: GET/PUT /mixer の本文。カラオケのモニタ音量とエコー・リバーブ・bypassの設定]
///   フィールド: [
///     MusicGain / MicGain: 伴奏・マイクの音量(0..2),
///     EchoLevel / ReverbLevel: エコー・リバーブの音量(0..1),
///     EchoDelayMs: エコーの遅延(1..1000ミリ秒),
///     EchoFeedback: エコーの繰り返し量(0..0.9),
///     EffectsBypass: エコー・リバーブを通さない,
///     MicMonitor: マイクを自分のスピーカーへ戻す(既定はオフ。採点用の生信号には影響しない)
///   ]
/// }
public sealed record MixerSettings(
    double MusicGain, double MicGain, double EchoLevel, int EchoDelayMs,
    double EchoFeedback, double ReverbLevel, bool EffectsBypass, bool MicMonitor)
{
    /// {
    ///   責務: [Validate: 全項目が有限で、Coreが受け付ける範囲内か確認する]
    ///   引数: []
    ///   戻り値: [範囲内なら何も返さない。外れていればInvalidDataException]
    /// }
    internal MixerSettings Validate()
    {
        static bool In(double value, double max) => double.IsFinite(value) && value >= 0 && value <= max;
        if (!In(MusicGain, 2) || !In(MicGain, 2) || !In(EchoLevel, 1) || !In(ReverbLevel, 1) ||
            !In(EchoFeedback, 0.9) || EchoDelayMs is < 1 or > 1000)
            throw new InvalidDataException("Invalid Core mixer settings.");
        return this;
    }
}

/// {
///   責務: [SongListItem: 曲一覧の1件。破損した曲も隠さずErrorを付けて返る]
///   フィールド: [SongId: 曲ID, Title: 曲名, Artist: 歌手, DurationSamples: 48kHzでの長さ, Error: 読めない理由]
/// }
public sealed record SongListItem(Guid SongId, string? Title, string? Artist, ulong? DurationSamples, string? Error);

/// {
///   責務: [SongPage: 曲一覧の1ページ]
///   フィールド: [Songs: 曲ID順の一覧, NextAfter: 続きがあるときの次ページ開始ID]
/// }
public sealed record SongPage(SongListItem[] Songs, Guid? NextAfter);

/// {
///   責務: [ArtifactInfo: 曲の成果物1種の世代と有効性。手編集の競合検出(base_generation)に使う]
///   フィールド: [Generation: 世代(編集成功ごとに増える), Valid: falseなら再生成待ち]
/// }
public sealed record ArtifactInfo(ulong Generation, bool Valid);

/// {
///   責務: [SongManifest: 再生・表示に使う曲の基本情報]
///   フィールド: [
///     FormatVersion: 形式の版, SongId: 曲ID, Title: 曲名, Artist: 歌手, SampleRate: 内部sample rate,
///     DurationSamples: 長さ, Artifacts: 成果物名(evidence等)ごとの世代(古いCoreや省略時はnull)
///   ]
/// }
public sealed record SongManifest(
    int FormatVersion, string SongId, string? Title, string? Artist, int SampleRate, ulong DurationSamples,
    Dictionary<string, ArtifactInfo>? Artifacts = null);

/// {
///   責務: [LyricSegment: 歌詞の1区間。時刻は48kHz sampleの[開始, 終了)]
///   フィールド: [Id: segment ID, Text: 歌詞, StartSample: 開始, EndSample: 終了(含まない)]
/// }
public sealed record LyricSegment(string Id, string Text, ulong StartSample, ulong EndSample);

/// {
///   責務: [LyricsDocument: 曲の歌詞一覧]
///   フィールド: [Segments: 歌詞segment(並び順は保証されない)]
/// }
public sealed record LyricsDocument(LyricSegment[] Segments);

/// {
///   責務: [ScoringNote: 採点・音程バー用の目標ノート]
///   フィールド: [Id: ノートID, StartSample: 開始, EndSample: 終了(含まない), MidiNote: 音高(MIDIノート番号), LyricSegmentId: 対応する歌詞]
/// }
public sealed record ScoringNote(string Id, ulong StartSample, ulong EndSample, int MidiNote, string? LyricSegmentId);

/// {
///   責務: [NotesDocument: 曲の目標ノート一覧]
///   フィールド: [Notes: ノート(並び順は保証されない)]
/// }
public sealed record NotesDocument(ScoringNote[] Notes);

/// {
///   責務: [SongBundle: GET /songs/{id} のうちGUIが使う部分。evidenceは読み飛ばす]
///   フィールド: [Song: 基本情報, Lyrics: 歌詞, Notes: 目標ノート]
/// }
public sealed record SongBundle(SongManifest Song, LyricsDocument Lyrics, NotesDocument Notes)
{
    /// <summary>手編集の base_generation に使う evidence の世代。Coreが返さない場合は null。</summary>
    public ulong? EvidenceGeneration =>
        Song?.Artifacts is { } artifacts && artifacts.TryGetValue("evidence", out var evidence) && evidence is not null
            ? evidence.Generation
            : null;
}

public interface ICoreApi
{
    Task<CoreIdentity> GetIdentityAsync(CancellationToken cancellationToken = default);
    Task<JsonElement> GetModelsAsync(CancellationToken cancellationToken = default);
    Task<ModelPackageItem[]> GetModelPackagesAsync(CancellationToken cancellationToken = default);
    /// {
    ///   責務: [GetModelSelectionAsync: 保存済みの、roleごとのモデル選択を読む]
    ///   引数: [cancellationToken: 中断]
    ///   戻り値: [role名 -> モデルID]
    /// }
    Task<IReadOnlyDictionary<string, string>> GetModelSelectionAsync(CancellationToken cancellationToken = default) =>
        throw new NotSupportedException();

    /// {
    ///   責務: [SetModelSelectionAsync: 1 roleのモデル選択を保存する。modelIdがnullなら解除]
    ///   引数: [role: 対象role, modelId: 選ぶID(解除はnull), cancellationToken: 中断]
    ///   戻り値: [保存後の選択(role名 -> モデルID)]
    /// }
    Task<IReadOnlyDictionary<string, string>> SetModelSelectionAsync(string role, string? modelId, CancellationToken cancellationToken = default) =>
        throw new NotSupportedException();

    /// {
    ///   責務: [GetMixerAsync: 現在のミキサー設定を読む]
    ///   引数: [cancellationToken: 中断]
    ///   戻り値: [Coreが保持している設定]
    /// }
    Task<MixerSettings> GetMixerAsync(CancellationToken cancellationToken = default) =>
        throw new NotSupportedException();

    /// {
    ///   責務: [SetMixerAsync: ミキサー設定を置き換える。範囲外の有限値はCoreが丸める]
    ///   引数: [settings: 新しい設定, cancellationToken: 中断]
    ///   戻り値: [Coreが実際に適用した設定]
    /// }
    Task<MixerSettings> SetMixerAsync(MixerSettings settings, CancellationToken cancellationToken = default) =>
        throw new NotSupportedException();

    /// {
    ///   責務: [GetCurrentKaraokeSessionAsync: 現行の歌唱セッションの状態を読む]
    ///   引数: [cancellationToken: 中断]
    ///   戻り値: [状態。セッションが無ければnull]
    /// }
    Task<KaraokeSessionSnapshot?> GetCurrentKaraokeSessionAsync(CancellationToken cancellationToken = default) =>
        throw new NotSupportedException();

    /// {
    ///   責務: [SendKaraokeCommandAsync: 再生・一時停止・シーク・停止のコマンドを1件送る]
    ///   引数: [sessionId: 対象セッション, request: 本文, cancellationToken: 中断]
    ///   戻り値: [適用結果と適用後の状態]
    /// }
    Task<KaraokeCommandResult> SendKaraokeCommandAsync(Guid sessionId, KaraokeCommandRequest request, CancellationToken cancellationToken = default) =>
        throw new NotSupportedException();

    /// {
    ///   責務: [CreateKaraokeSessionAsync: 曲を指定して歌唱セッションを作る(POST /karaoke-sessions)]
    ///   引数: [songId: 歌う曲のID, cancellationToken: 中断]
    ///   戻り値: [作成後の状態(readyか、デバイスを借りられなかったfailed)]
    ///   エラー: [CoreApiException: 404曲/伴奏なし・409別セッション稼働中・422不正な本文・503Controller未設定]
    /// }
    Task<KaraokeSessionSnapshot> CreateKaraokeSessionAsync(Guid songId, CancellationToken cancellationToken = default) =>
        throw new NotSupportedException();

    /// {
    ///   責務: [SupportsSessionEvents: 歌唱セッションのSSE購読を利用できるかを返す]
    ///   引数: []
    ///   戻り値: [対応していればtrue]
    /// }
    bool SupportsSessionEvents => false;

    /// {
    ///   責務: [OpenSessionEventsAsync: 歌唱セッションのSSE購読を開始する]
    ///   引数: [sessionId: 対象セッション, after: 受信済みの最後のevent_seq(無ければnull), cancellationToken: 中断]
    ///   戻り値: [本文を持つHTTP応答(呼び出し側が破棄する)]
    /// }
    Task<HttpResponseMessage> OpenSessionEventsAsync(Guid sessionId, ulong? after, CancellationToken cancellationToken = default) =>
        throw new NotSupportedException();

    Task<JobSnapshot> CreateJobAsync(CreateJobRequest job, CancellationToken cancellationToken = default);
    Task<JobSnapshot> GetJobAsync(Guid id, CancellationToken cancellationToken = default);
    Task<JobSnapshot> CancelJobAsync(Guid id, CancellationToken cancellationToken = default);
    IAsyncEnumerable<JobSnapshot> WatchJobAsync(Guid id, CancellationToken cancellationToken = default);
    Task<SongPage> ListSongsAsync(Guid? after = null, CancellationToken cancellationToken = default);

    /// {
    ///   責務: [ListSongsBySourceAudioAsync: 元音声のSHA-256が同じ曲を絞り込む(重複取込の検出。#185)]
    ///   処理: [既定は「一致なし」を返す(未対応のCore・Fakeでは取込を止めない)]
    ///   引数: [sha256: 64桁の小文字16進, cancellationToken: 中断]
    ///   戻り値: [一致した曲の1ページ(最大100件)]
    /// }
    Task<SongPage> ListSongsBySourceAudioAsync(string sha256, CancellationToken cancellationToken = default)
        => Task.FromResult(new SongPage([], null));
    Task<SongBundle> GetSongAsync(Guid id, CancellationToken cancellationToken = default);

    /// {
    ///   責務: [GetQualityReportAsync: 曲の品質レポートを読む。レポートが無い曲(古い取込など)はnull]
    ///   引数: [id: 曲ID, cancellationToken: 中断]
    ///   戻り値: [レポートのJSON。無ければnull]
    /// }
    Task<JsonElement?> GetQualityReportAsync(Guid id, CancellationToken cancellationToken = default) =>
        Task.FromResult<JsonElement?>(null);

    /// {
    ///   責務: [EditSongAsync: 曲の歌詞・ノートの手編集を原子的に保存する(PATCH /songs/{id})]
    ///   引数: [id: 曲ID, request: base_generationと編集op, cancellationToken: 中断]
    ///   戻り値: [保存後の世代と再生成待ちartifact]
    ///   エラー: [CoreApiException: 409競合・404曲なし・413過大・422拒否・429混雑など]
    /// }
    Task<EditedSongResult> EditSongAsync(Guid id, EditSongRequest request, CancellationToken cancellationToken = default) =>
        throw new NotSupportedException();
}

public sealed class CoreApiException(HttpStatusCode statusCode)
    : Exception($"Core API: {(int)statusCode} ({statusCode})")
{
    public HttpStatusCode StatusCode { get; } = statusCode;
}

/// <summary>Only fixed Core routes on a numeric loopback endpoint can receive the token.</summary>
public sealed class CoreApiClient : ICoreApi, IDisposable
{
    internal static readonly JsonSerializerOptions JsonOptions = new()
    {
        PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower,
        DefaultIgnoreCondition = JsonIgnoreCondition.WhenWritingNull,
    };
    private const long DefaultResponseLimit = 1_048_576;
    // Coreは曲の文書1つを16MiBまで許すため、song.json・歌詞・ノート・evidenceの合計に余裕を足した上限。
    private const long SongResponseLimit = 4 * 16 * 1_048_576 + DefaultResponseLimit;
    // 曲データは大きくなり得るため、受信完了までの期限を他のAPI(10秒)より長くする。
    private static readonly TimeSpan SongDeadline = TimeSpan.FromSeconds(60);
    private readonly HttpClient _http;
    public Uri Endpoint { get; }
    // 要求から本文の受信完了までの既定の期限。曲データだけSongDeadlineを使う。テストでは短くする。
    internal TimeSpan Timeout { get; set; } = TimeSpan.FromSeconds(10);

    public CoreApiClient(Uri endpoint, string token)
        : this(endpoint, token, new HttpClientHandler
        {
            UseProxy = false,
            AllowAutoRedirect = false,
            UseCookies = false,
        })
    { }

    internal CoreApiClient(Uri endpoint, string token, HttpMessageHandler handler)
    {
        if (!endpoint.IsAbsoluteUri || endpoint.Scheme != "http" ||
            !IPAddress.TryParse(endpoint.Host.Trim('[', ']'), out var ip) ||
            !IPAddress.IsLoopback(ip) || endpoint.UserInfo.Length != 0 ||
            endpoint.Query.Length != 0 || endpoint.Fragment.Length != 0 ||
            endpoint.AbsolutePath != "/")
        {
            handler.Dispose();
            throw new ArgumentException("Core endpoint must be a numeric loopback HTTP root.", nameof(endpoint));
        }
        if (token.Length != 64 || token.Any(c => !(c is >= '0' and <= '9' or >= 'a' and <= 'f')))
        {
            handler.Dispose();
            throw new ArgumentException("Invalid Core session credential format.", nameof(token));
        }
        Endpoint = endpoint;
        _http = new HttpClient(handler, disposeHandler: true)
        {
            BaseAddress = endpoint,
            // HttpClient.Timeoutはヘッダー受信までしか見ず、曲の長い期限も短い方で切ってしまう。
            // 期限はSendAsyncが要求ごとに本文の受信完了まで含めて管理する。
            Timeout = System.Threading.Timeout.InfiniteTimeSpan,
        };
        _http.DefaultRequestHeaders.Authorization = new AuthenticationHeaderValue("Bearer", token);
        _http.DefaultRequestHeaders.Add("X-Open-Karaoke-Api-Version", "1");
    }

    public async Task<CoreIdentity> GetIdentityAsync(CancellationToken cancellationToken = default)
    {
        var identity = await SendAsync<CoreIdentity>(HttpMethod.Get, CoreApiRules.IdentityPath, null, cancellationToken).ConfigureAwait(false);
        return CoreApiRules.ValidIdentity(identity);
    }

    /// {
    ///   責務: [GetModelPackagesAsync: モデルパッケージ一覧を取得する]
    ///   処理: [1: GET model-packagesを送る, 2: 一覧の契約を確認する]
    ///   引数: [cancellationToken: 中断]
    ///   戻り値: [パッケージの配列]
    ///   エラー: [InvalidDataException: 形式不正, CoreApiException: Coreが失敗を返した]
    /// }
    public async Task<ModelPackageItem[]> GetModelPackagesAsync(CancellationToken cancellationToken = default) =>
        CoreApiRules.ValidModelPackages(await SendAsync<ModelPackageList>(HttpMethod.Get, "model-packages", null, cancellationToken).ConfigureAwait(false));

    /// {
    ///   責務: [GetModelSelectionAsync: 保存済みのモデル選択を取得する]
    ///   処理: [1: GET model-selectionを送る, 2: 形式と件数を確認する]
    ///   引数: [cancellationToken: 中断]
    ///   戻り値: [role名 -> モデルID]
    ///   エラー: [InvalidDataException: 形式不正, CoreApiException: Coreが失敗を返した]
    /// }
    public async Task<IReadOnlyDictionary<string, string>> GetModelSelectionAsync(CancellationToken cancellationToken = default) =>
        CoreApiRules.ValidSelection(await SendAsync<ModelSelectionResponse>(HttpMethod.Get, "model-selection", null, cancellationToken).ConfigureAwait(false));

    /// {
    ///   責務: [SetModelSelectionAsync: 1 roleのモデル選択を保存・解除する]
    ///   処理: [1: roleとIDの長さを確認する, 2: POST model-selectionを送る, 3: 応答の形式を確認する]
    ///   引数: [role: 対象role, modelId: 選ぶID(解除はnull), cancellationToken: 中断]
    ///   戻り値: [保存後の選択]
    ///   エラー: [ArgumentException: 空または長すぎる値, InvalidDataException: 形式不正, CoreApiException: 選べないモデル(409)等]
    /// }
    public async Task<IReadOnlyDictionary<string, string>> SetModelSelectionAsync(
        string role, string? modelId, CancellationToken cancellationToken = default)
    {
        CoreApiRules.ValidModelSelectionRequest(role, modelId);
        var body = new ModelSelectionRequest(role, modelId);
        return CoreApiRules.ValidSelection(await SendAsync<ModelSelectionResponse>(HttpMethod.Post, "model-selection", body, cancellationToken).ConfigureAwait(false));
    }

    /// {
    ///   責務: [GetMixerAsync: ミキサー設定を取得する]
    ///   処理: [1: GET mixerを送る, 2: 範囲を確認する]
    ///   引数: [cancellationToken: 中断]
    ///   戻り値: [設定]
    ///   エラー: [InvalidDataException: 範囲外または形式不正, CoreApiException: Coreが失敗を返した]
    /// }
    public async Task<MixerSettings> GetMixerAsync(CancellationToken cancellationToken = default) =>
        (await SendAsync<MixerSettings>(HttpMethod.Get, "mixer", null, cancellationToken).ConfigureAwait(false)).Validate();

    /// {
    ///   責務: [SetMixerAsync: ミキサー設定を保存する]
    ///   処理: [1: 送る前に全項目が有限か確認する, 2: PUT mixerを送る, 3: 適用値の範囲を確認する]
    ///   引数: [settings: 新しい設定, cancellationToken: 中断]
    ///   戻り値: [Coreが適用した設定(範囲外はCoreが丸めた値)]
    ///   エラー: [ArgumentException: 非有限値, InvalidDataException: 応答が不正, CoreApiException: Coreが拒否した]
    /// }
    public async Task<MixerSettings> SetMixerAsync(MixerSettings settings, CancellationToken cancellationToken = default)
    {
        CoreApiRules.RequireFiniteMixer(settings);
        return (await SendAsync<MixerSettings>(HttpMethod.Put, "mixer", settings, cancellationToken).ConfigureAwait(false)).Validate();
    }

    /// {
    ///   責務: [GetCurrentKaraokeSessionAsync: 現行の歌唱セッションを取得する(live_scoreを含む)]
    ///   処理: [
    ///     1: GET karaoke-sessions/currentでsession_idを得る(404はセッション無しとしてnull),
    ///     2: GET karaoke-sessions/{id}を送る(live_scoreを含む応答。404は終了の競合としてnull),
    ///     3: 応答の契約・セッションIDの一致・live_scoreの値を確認する
    ///   ]
    ///   引数: [cancellationToken: 中断]
    ///   戻り値: [状態(live_scoreを含む)。無ければnull]
    ///   エラー: [InvalidDataException: 契約外の応答, CoreApiException: 404以外の失敗]
    /// }
    public async Task<KaraokeSessionSnapshot?> GetCurrentKaraokeSessionAsync(CancellationToken cancellationToken = default)
    {
        KaraokeSessionSnapshot current;
        try
        {
            current = (await SendAsync<KaraokeSessionSnapshot>(HttpMethod.Get, CoreApiRules.CurrentSessionPath(), null, cancellationToken)
                .ConfigureAwait(false)).Validate();
        }
        catch (CoreApiException error) when (error.StatusCode == HttpStatusCode.NotFound)
        {
            return null;
        }

        try
        {
            var read = await SendAsync<KaraokeSessionSnapshot>(
                HttpMethod.Get, CoreApiRules.KaraokeSessionPath(current.SessionId), null, cancellationToken).ConfigureAwait(false);
            return CoreApiRules.ValidLiveSession(current.SessionId, read);
        }
        catch (CoreApiException error) when (error.StatusCode == HttpStatusCode.NotFound)
        {
            return null;
        }
    }

    /// {
    ///   責務: [SendKaraokeCommandAsync: 歌唱セッションへコマンドを1件送る]
    ///   処理: [
    ///     1: セッションIDとコマンド内容(種類・seekの移動先)を送る前に確認する,
    ///     2: POST karaoke-sessions/{id}/commandsを送る,
    ///     3: 応答のdispositionと状態を確認し、別セッションの応答は拒否する
    ///   ]
    ///   引数: [sessionId: 対象セッション, request: 本文, cancellationToken: 中断]
    ///   戻り値: [適用結果]
    ///   エラー: [ArgumentException: 送る内容が不正, InvalidDataException: 契約外の応答, CoreApiException: Coreが拒否した(409は競合・422は範囲外)]
    /// }
    public async Task<KaraokeCommandResult> SendKaraokeCommandAsync(
        Guid sessionId, KaraokeCommandRequest request, CancellationToken cancellationToken = default)
    {
        var path = CoreApiRules.KaraokeCommandPath(sessionId);
        CoreApiRules.ValidKaraokeCommand(request);
        var result = await SendAsync<KaraokeCommandResult>(HttpMethod.Post, path, request, cancellationToken).ConfigureAwait(false);
        return CoreApiRules.ValidKaraokeCommandResult(result, sessionId);
    }

    /// {
    ///   責務: [CreateKaraokeSessionAsync: 曲を指定して歌唱セッションを作る]
    ///   処理: [
    ///     1: 空の曲IDを送る前に拒否する,
    ///     2: POST karaoke-sessionsへsong_idだけを送る,
    ///     3: 応答の契約と曲IDの一致を確認する(failedの状態も201の正常応答として返す)
    ///   ]
    ///   引数: [songId: 歌う曲のID, cancellationToken: 中断]
    ///   戻り値: [作成後の状態]
    ///   エラー: [ArgumentException: 曲IDが空, InvalidDataException: 契約外・別の曲の応答, CoreApiException: 404/409/422/503などCoreが拒否した]
    /// }
    public async Task<KaraokeSessionSnapshot> CreateKaraokeSessionAsync(Guid songId, CancellationToken cancellationToken = default)
    {
        CoreApiRules.RequireSongId(songId);
        var snapshot = await SendAsync<KaraokeSessionSnapshot>(
            HttpMethod.Post, CoreApiRules.KaraokeSessionsPath, new CreateKaraokeSessionRequest(songId), cancellationToken).ConfigureAwait(false);
        return CoreApiRules.ValidCreatedSession(snapshot, songId);
    }

    /// {
    ///   責務: [GetModelsAsync: モデル一覧の応答をそのまま取得する]
    ///   処理: [1: GET modelsを送る, 2: modelsが配列か確認する]
    ///   引数: [cancellationToken: 中断]
    ///   戻り値: [応答のJSON]
    ///   エラー: [InvalidDataException: 形式不正, CoreApiException: Coreが失敗を返した]
    /// }
    public async Task<JsonElement> GetModelsAsync(CancellationToken cancellationToken = default) =>
        CoreApiRules.ValidModels(await SendAsync<JsonElement>(HttpMethod.Get, "models", null, cancellationToken).ConfigureAwait(false));

    public async Task<JobSnapshot> CreateJobAsync(CreateJobRequest job, CancellationToken cancellationToken = default)
    {
        CoreApiRules.RequireJobKind(job);
        return CoreApiRules.ValidJob(await SendAsync<JobSnapshot>(HttpMethod.Post, "jobs", job, cancellationToken).ConfigureAwait(false));
    }

    public async Task<JobSnapshot> GetJobAsync(Guid id, CancellationToken cancellationToken = default)
    {
        var path = CoreApiRules.JobPath(id);
        var job = CoreApiRules.ValidJob(await SendAsync<JobSnapshot>(HttpMethod.Get, path, null, cancellationToken).ConfigureAwait(false));
        return CoreApiRules.RequireJobId(job, id);
    }

    public async Task<JobSnapshot> CancelJobAsync(Guid id, CancellationToken cancellationToken = default)
    {
        var path = CoreApiRules.JobCancelPath(id);
        var job = CoreApiRules.ValidJob(await SendAsync<JobSnapshot>(HttpMethod.Post, path, null, cancellationToken).ConfigureAwait(false));
        return CoreApiRules.RequireJobId(job, id);
    }

    // Bounded-rate snapshot polling is deliberate for the initial GUI. Core SSE
    // remains available; a network loss never re-submits a job in a new session.
    public async IAsyncEnumerable<JobSnapshot> WatchJobAsync(
        Guid id, [EnumeratorCancellation] CancellationToken cancellationToken = default)
    {
        while (true)
        {
            var job = await GetJobAsync(id, cancellationToken).ConfigureAwait(false);
            yield return job;
            if (job.IsTerminal) yield break;
            await Task.Delay(200, cancellationToken).ConfigureAwait(false);
        }
    }

    /// {
    ///   責務: [ListSongsAsync: 曲一覧を1ページ(最大100件)取得する]
    ///   処理: [
    ///     1: after以降の曲を要求する,
    ///     2: IDと次ページ指定の整合を確認する
    ///   ]
    ///   引数: [after: 前ページのNextAfter(最初はnull), cancellationToken: 中断]
    ///   戻り値: [曲一覧の1ページ]
    ///   エラー: [InvalidDataException: 一覧の形式が不正, CoreApiException: Coreが失敗を返した]
    /// }
    public async Task<SongPage> ListSongsAsync(Guid? after = null, CancellationToken cancellationToken = default)
    {
        var page = await SendAsync<SongPage>(HttpMethod.Get, CoreApiRules.SongListPath(after), null, cancellationToken).ConfigureAwait(false);
        return CoreApiRules.ValidSongPage(page);
    }

    /// {
    ///   責務: [ListSongsBySourceAudioAsync: 元音声のSHA-256が同じ曲を1ページ(最大100件)取得する]
    ///   処理: [1: hashの形式を確かめる, 2: source_audio_sha256つきで曲一覧を要求する, 3: 一覧の形式を確かめる]
    ///   引数: [sha256: 64桁の小文字16進, cancellationToken: 中断]
    ///   戻り値: [一致した曲の1ページ]
    ///   エラー: [ArgumentException: hashの形式が不正, InvalidDataException: 一覧の形式が不正, CoreApiException: Coreが失敗を返した]
    /// }
    public async Task<SongPage> ListSongsBySourceAudioAsync(string sha256, CancellationToken cancellationToken = default)
    {
        var path = CoreApiRules.SongsBySourceAudioPath(sha256);
        var page = await SendAsync<SongPage>(HttpMethod.Get, path, null, cancellationToken).ConfigureAwait(false);
        return CoreApiRules.ValidSongList(page);
    }

    /// {
    ///   責務: [GetSongAsync: 曲の基本情報・歌詞・目標ノートを取得する]
    ///   処理: [
    ///     1: 曲IDの文書一式を、曲用の上限サイズで受け取る,
    ///     2: 要求した曲であることを確認する
    ///   ]
    ///   引数: [id: 曲ID, cancellationToken: 中断]
    ///   戻り値: [曲データ]
    ///   エラー: [InvalidDataException: 別の曲・形式不正・上限超過, CoreApiException: Coreが失敗を返した]
    /// }
    public async Task<SongBundle> GetSongAsync(Guid id, CancellationToken cancellationToken = default)
    {
        var path = CoreApiRules.SongPath(id);
        var bundle = await SendAsync<SongBundle>(HttpMethod.Get, path, null, cancellationToken, SongResponseLimit, SongDeadline)
            .ConfigureAwait(false);
        return CoreApiRules.ValidSong(bundle, id);
    }

    /// {
    ///   責務: [GetQualityReportAsync: 曲の品質レポートをそのまま取得する(解釈は`QualityReportView`)]
    ///   処理: [1: GET /songs/{id}/quality-report, 2: 404はレポート無し(null), 3: それ以外の失敗は例外]
    ///   引数: [id: 曲ID, cancellationToken: 中断]
    ///   戻り値: [レポートのJSON。無ければnull]
    ///   エラー: [CoreApiException: 404以外のCoreの失敗(422=未対応版/壊れ, 413=巨大), InvalidDataException: 形式不正]
    /// }
    public async Task<JsonElement?> GetQualityReportAsync(Guid id, CancellationToken cancellationToken = default)
    {
        var path = CoreApiRules.QualityReportPath(id);
        try
        {
            return await SendAsync<JsonElement>(HttpMethod.Get, path, null, cancellationToken, SongResponseLimit, SongDeadline)
                .ConfigureAwait(false);
        }
        catch (CoreApiException error) when (error.StatusCode == HttpStatusCode.NotFound)
        {
            return null;
        }
    }

    /// {
    ///   責務: [EditSongAsync: 曲の手編集を保存する。409は自動再試行せず呼び出し側へ返す]
    ///   処理: [1: 要求を検査する, 2: PATCH /songs/{id} を1回だけ送る, 3: 応答が自分の曲か確認する]
    ///   引数: [id: 曲ID, request: base_generationと編集op, cancellationToken: 中断]
    ///   戻り値: [保存後の世代と再生成待ちartifact]
    ///   エラー: [ArgumentException: 空ID・op空・64KiB超, InvalidDataException: 別の曲の応答, CoreApiException: Coreが拒否した]
    /// }
    public async Task<EditedSongResult> EditSongAsync(Guid id, EditSongRequest request, CancellationToken cancellationToken = default)
    {
        var path = CoreApiRules.SongPath(id);
        CoreApiRules.ValidEditRequest(request);
        var result = await SendAsync<EditedSongResult>(HttpMethod.Patch, path, request, cancellationToken).ConfigureAwait(false);
        return CoreApiRules.ValidEdit(result, id);
    }

    /// {
    ///   責務: [SendAsync: 固定ルートへ要求を送り、上限内の応答JSONを型へ変換する]
    ///   処理: [
    ///     1: 本文を64KiB以内で直列化する,
    ///     2: 失敗状態は応答本文を出さずに例外にする,
    ///     3: 応答をresponseLimitまで読み、超えたら中止する,
    ///     4: JSONを変換する,
    ///     5: 本文の受信まで含めて期限を過ぎたら中止する
    ///   ]
    ///   引数: [
    ///     method: HTTP method, path: Core内の相対パス, body: 要求本文, cancellationToken: 中断,
    ///     responseLimit: 応答の最大byte数, deadline: 要求から本文の受信完了までの期限(既定はTimeout)
    ///   ]
    ///   戻り値: [変換した応答]
    ///   エラー: [CoreApiException: 失敗状態, InvalidDataException: 空・上限超過の応答, TimeoutException: 期限切れ]
    /// }
    private async Task<T> SendAsync<T>(
        HttpMethod method, string path, object? body, CancellationToken cancellationToken,
        long responseLimit = DefaultResponseLimit, TimeSpan? deadline = null)
    {
        using var request = new HttpRequestMessage(method, path);
        if (body is not null)
        {
            var bytes = JsonSerializer.SerializeToUtf8Bytes(body, JsonOptions);
            if (bytes.Length > 65_536) throw new ArgumentException("Core request exceeds 64 KiB.", nameof(body));
            request.Content = new ByteArrayContent(bytes);
            request.Content.Headers.ContentType = new MediaTypeHeaderValue("application/json");
        }
        // ヘッダー待ちも、本文が止まった応答も、同じ期限で打ち切る。
        using var limit = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
        limit.CancelAfter(deadline ?? Timeout);
        var token = limit.Token;
        try
        {
            using var response = await _http.SendAsync(request, HttpCompletionOption.ResponseHeadersRead, token).ConfigureAwait(false);
            // Do not expose untrusted response text, URL or request headers in errors.
            if (!response.IsSuccessStatusCode) throw new CoreApiException(response.StatusCode);
            if (response.Content.Headers.ContentLength > responseLimit)
                throw new InvalidDataException("Core response exceeds the size limit.");
            await using var stream = await response.Content.ReadAsStreamAsync(token).ConfigureAwait(false);
            // Content-Lengthがない応答も、読みながら上限で打ち切る。
            using var buffer = new MemoryStream();
            var chunk = new byte[81_920];
            int read;
            while ((read = await stream.ReadAsync(chunk, token).ConfigureAwait(false)) > 0)
            {
                if (buffer.Length + read > responseLimit) throw new InvalidDataException("Core response exceeds the size limit.");
                buffer.Write(chunk, 0, read);
            }
            buffer.Position = 0;
            return await JsonSerializer.DeserializeAsync<T>(buffer, JsonOptions, token).ConfigureAwait(false)
                ?? throw new InvalidDataException("Core returned an empty response.");
        }
        catch (OperationCanceledException) when (!cancellationToken.IsCancellationRequested)
        {
            throw new TimeoutException("Core response did not complete in time.");
        }
    }

    public bool SupportsSessionEvents => true;

    /// {
    ///   責務: [OpenSessionEventsAsync: 歌唱セッションのSSE購読を開始する(GET karaoke-sessions/{id}/events)]
    ///   処理: [
    ///     1: 要求を作り、afterがあれば Last-Event-ID を付ける,
    ///     2: ヘッダー受信まで待つ(本文は呼び出し側が読む),
    ///     3: 成功以外はCoreApiExceptionにして応答を破棄する
    ///   ]
    ///   引数: [sessionId: 対象セッション, after: 受信済みの最後のevent_seq(無ければnull), cancellationToken: 中断]
    ///   戻り値: [本文を持つ応答(呼び出し側が破棄する)]
    ///   エラー: [CoreApiException: 失敗状態, ArgumentException: 空のsessionId]
    ///   補足: [購読は期限で切らない。切断はSessionEventStreamが再接続で扱う]
    /// }
    public async Task<HttpResponseMessage> OpenSessionEventsAsync(Guid sessionId, ulong? after, CancellationToken cancellationToken = default)
    {
        var path = CoreApiRules.KaraokeEventsPath(sessionId);
        using var request = new HttpRequestMessage(HttpMethod.Get, path);
        request.Headers.Accept.Add(new MediaTypeWithQualityHeaderValue("text/event-stream"));
        if (after is ulong seq)
            request.Headers.TryAddWithoutValidation("Last-Event-ID", CoreApiRules.LastEventIdValue(seq));
        var response = await _http.SendAsync(request, HttpCompletionOption.ResponseHeadersRead, cancellationToken).ConfigureAwait(false);
        if (!response.IsSuccessStatusCode)
        {
            var status = response.StatusCode;
            response.Dispose();
            throw new CoreApiException(status);
        }
        return response;
    }

    public void Dispose() => _http.Dispose();
}
