using System.Globalization;
using System.Text.Json;

namespace OpenKaraoke.Client;

/// {
///   責務: [CoreApiRules: Core APIの要求パスの組み立てと応答・引数の検査を、I/Oを含まない純粋な関数として提供する]
///   フィールド: []
///   補足: [HTTP・認証・期限・本文の読み取りは CoreApiClient に残す。ここは引数と値だけで結果が決まる]
/// }
internal static class CoreApiRules
{
    /// {
    ///   責務: [KaraokeSessionsPath: 歌唱セッション作成の相対パス]
    ///   フィールド: [値: karaoke-sessions]
    /// }
    internal const string KaraokeSessionsPath = "karaoke-sessions";

    /// {
    ///   責務: [IdentityPath: 接続先の識別情報の相対パス]
    ///   フィールド: [値: session]
    /// }
    internal const string IdentityPath = "session";

    /// {
    ///   責務: [JobPath: ジョブ1件の相対パスを作る]
    ///   処理: [1: 空のIDを拒否する, 2: jobs/{id}を返す]
    ///   引数: [id: ジョブID]
    ///   戻り値: [Core内の相対パス]
    ///   エラー: [ArgumentException: 空のID]
    /// }
    internal static string JobPath(Guid id) => id != Guid.Empty ? $"jobs/{id:D}" : throw new ArgumentException("Empty job ID.", nameof(id));

    /// {
    ///   責務: [JobCancelPath: ジョブの取消の相対パスを作る]
    ///   処理: [1: JobPathでIDを確かめる, 2: /cancelを付ける]
    ///   引数: [id: ジョブID]
    ///   戻り値: [Core内の相対パス]
    ///   エラー: [ArgumentException: 空のID]
    /// }
    internal static string JobCancelPath(Guid id) => JobPath(id) + "/cancel";

    /// {
    ///   責務: [RequireJobKind: ジョブ作成要求に種類があることを確かめる]
    ///   処理: [1: 種類が空白だけ・空なら拒否する]
    ///   引数: [job: ジョブ作成要求]
    ///   戻り値: [なし]
    ///   エラー: [ArgumentException: 種類が無い]
    /// }
    internal static void RequireJobKind(CreateJobRequest job)
    {
        if (string.IsNullOrWhiteSpace(job.Kind)) throw new ArgumentException("Job kind is required.", nameof(job));
    }

    /// {
    ///   責務: [ValidJob: ジョブの状態の契約を確かめる]
    ///   処理: [1: IDと種類と段階と成果物の有無を見る, 2: 進捗が0から1の有限値か見る, 3: 状態名を見る]
    ///   引数: [job: Coreから読んだジョブ]
    ///   戻り値: [同じジョブ]
    ///   エラー: [InvalidDataException: 契約外の状態]
    /// }
    internal static JobSnapshot ValidJob(JobSnapshot job)
    {
        if (job.Id == Guid.Empty || string.IsNullOrEmpty(job.Kind) || job.Stage is null || job.Artifacts is null ||
            !double.IsFinite(job.Progress) || job.Progress is < 0 or > 1 ||
            job.Status is not ("queued" or "running" or "completed" or "failed" or "cancelled"))
            throw new InvalidDataException("Invalid Core job snapshot.");
        return job;
    }

    /// {
    ///   責務: [RequireJobId: 応答のジョブが要求したIDと同じか確かめる]
    ///   処理: [1: IDを比べる, 2: 違えば拒否する]
    ///   引数: [job: 検査済みのジョブ, id: 要求したジョブID]
    ///   戻り値: [同じジョブ]
    ///   エラー: [InvalidDataException: 別のジョブの応答]
    /// }
    internal static JobSnapshot RequireJobId(JobSnapshot job, Guid id)
    {
        if (job.Id != id) throw new InvalidDataException("Core returned another job.");
        return job;
    }

    /// {
    ///   責務: [ValidIdentity: 接続先が対応するCoreか確かめる]
    ///   処理: [1: サービス名・APIバージョン・インスタンスIDを見る]
    ///   引数: [identity: Coreの識別情報]
    ///   戻り値: [同じ識別情報]
    ///   エラー: [InvalidDataException: 別のサービスまたは版の応答]
    /// }
    internal static CoreIdentity ValidIdentity(CoreIdentity identity)
    {
        if (identity.Service != "open-karaoke-core" || identity.ApiVersion != 1 || identity.InstanceId == Guid.Empty)
            throw new InvalidDataException("Core identity or protocol version mismatch.");
        return identity;
    }

    /// {
    ///   責務: [ValidModelPackages: モデルパッケージ一覧の契約を確かめる]
    ///   処理: [1: 一覧の有無と件数(256以下)を見る, 2: 各項目のIDと状態が空でないか見る]
    ///   引数: [value: Coreから読んだ一覧]
    ///   戻り値: [パッケージの配列]
    ///   エラー: [InvalidDataException: 形式不正]
    /// }
    internal static ModelPackageItem[] ValidModelPackages(ModelPackageList value)
    {
        if (value?.Packages is null || value.Packages.Length > 256 || value.Packages.Any(p => string.IsNullOrEmpty(p.Id) || string.IsNullOrEmpty(p.Status)))
            throw new InvalidDataException("Invalid Core model package list.");
        return value.Packages;
    }

    /// {
    ///   責務: [ValidModelSelectionRequest: モデル選択の要求値を送る前に確かめる]
    ///   処理: [1: roleが空白でなく32字以下か見る, 2: modelIdがあれば1から128字か見る]
    ///   引数: [role: 対象role, modelId: 選ぶID(解除はnull)]
    ///   戻り値: [なし]
    ///   エラー: [ArgumentException: 空または長すぎる値]
    /// }
    internal static void ValidModelSelectionRequest(string role, string? modelId)
    {
        if (string.IsNullOrWhiteSpace(role) || role.Length > 32) throw new ArgumentException("Invalid role.", nameof(role));
        if (modelId is not null && (modelId.Length is 0 or > 128)) throw new ArgumentException("Invalid model ID.", nameof(modelId));
    }

    /// {
    ///   責務: [ValidSelection: モデル選択の応答の契約を確かめる]
    ///   処理: [1: 選択の有無と件数(16以下)を見る, 2: キーと値が空でないか見る]
    ///   引数: [value: Coreから読んだ応答]
    ///   戻り値: [role名からモデルIDへの辞書]
    ///   エラー: [InvalidDataException: 形式不正]
    /// }
    internal static Dictionary<string, string> ValidSelection(ModelSelectionResponse value)
    {
        if (value?.Selection is null || value.Selection.Count > 16 ||
            value.Selection.Any(pair => string.IsNullOrEmpty(pair.Key) || string.IsNullOrEmpty(pair.Value)))
            throw new InvalidDataException("Invalid Core model selection.");
        return value.Selection;
    }

    /// {
    ///   責務: [ValidModels: モデル一覧の応答が、modelsの配列を持つオブジェクトか確かめる]
    ///   処理: [1: オブジェクトか見る, 2: modelsが配列か見る]
    ///   引数: [value: Coreから読んだ応答]
    ///   戻り値: [同じ応答]
    ///   エラー: [InvalidDataException: 形式不正]
    /// }
    internal static JsonElement ValidModels(JsonElement value)
    {
        if (value.ValueKind != JsonValueKind.Object || !value.TryGetProperty("models", out var models) ||
            models.ValueKind != JsonValueKind.Array)
            throw new InvalidDataException("Invalid Core model list.");
        return value;
    }

    /// {
    ///   責務: [RequireFiniteMixer: ミキサー設定の全項目が有限の数か確かめる]
    ///   処理: [1: 5項目すべてをIsFiniteで見る]
    ///   引数: [settings: 送る設定]
    ///   戻り値: [なし]
    ///   エラー: [ArgumentException: 非有限値]
    /// }
    internal static void RequireFiniteMixer(MixerSettings settings)
    {
        if (!double.IsFinite(settings.MusicGain) || !double.IsFinite(settings.MicGain) || !double.IsFinite(settings.EchoLevel) ||
            !double.IsFinite(settings.EchoFeedback) || !double.IsFinite(settings.ReverbLevel))
            throw new ArgumentException("Mixer values must be finite.", nameof(settings));
    }

    /// {
    ///   責務: [CurrentSessionPath: 現行の歌唱セッションの相対パス]
    ///   処理: [1: 固定のパスを返す]
    ///   引数: []
    ///   戻り値: [Core内の相対パス]
    /// }
    internal static string CurrentSessionPath() => "karaoke-sessions/current";

    /// {
    ///   責務: [KaraokeSessionPath: 歌唱セッション1件の読み取りの相対パスを作る(live_scoreを含む応答)]
    ///   処理: [1: 空のセッションIDを拒否する, 2: karaoke-sessions/{id}を返す]
    ///   引数: [sessionId: 対象セッション]
    ///   戻り値: [Core内の相対パス]
    ///   エラー: [ArgumentException: 空のセッションID]
    /// }
    internal static string KaraokeSessionPath(Guid sessionId) =>
        sessionId != Guid.Empty ? $"karaoke-sessions/{sessionId:D}" : throw new ArgumentException("Empty session ID.", nameof(sessionId));

    /// {
    ///   責務: [ValidLiveScore: live_scoreの値が契約どおりか確かめる(GUIは判定せず、値の範囲だけを見る)]
    ///   処理: [
    ///     1: 状態が既知の値か見る,
    ///     2: 最新frameの結果と周波数が契約の範囲か見る,
    ///     3: 採点結果の確定区分と集計の有無を見る
    ///   ]
    ///   引数: [score: Coreから読んだ音程・採点の現在値]
    ///   戻り値: [なし]
    ///   エラー: [InvalidDataException: 契約外の値]
    /// }
    internal static void ValidLiveScore(LiveScoreInfo score)
    {
        if (score.Status is not ("unavailable" or "active" or "finished") ||
            (score.LatestFrame is { } frame &&
             (frame.Outcome is not ("accepted" or "pre_roll" or "stale_epoch_dropped" or "outside_timeline") ||
              (frame.F0Hz is { } hz && !double.IsFinite(hz)))) ||
            (score.Result is { } result &&
             (result.Finality is not ("provisional" or "final") || result.Result is null || result.Result.Aggregate is null)))
            throw new InvalidDataException("Invalid Core live score.");
    }

    /// {
    ///   責務: [ValidLiveSession: 読み取った歌唱セッションが要求したセッションのもので、契約どおりか確かめる]
    ///   処理: [1: 状態の契約を見る, 2: セッションIDの一致を見る, 3: live_scoreがあれば契約を見る]
    ///   引数: [sessionId: 要求したセッションID, read: GET karaoke-sessions/{id} の応答]
    ///   戻り値: [検査済みの状態(live_scoreを含む)]
    ///   エラー: [InvalidDataException: 契約外、または別セッションの応答]
    /// }
    internal static KaraokeSessionSnapshot ValidLiveSession(Guid sessionId, KaraokeSessionSnapshot read)
    {
        var validated = read.Validate();
        if (validated.SessionId != sessionId) throw new InvalidDataException("Core returned another session.");
        if (validated.LiveScore is { } score) ValidLiveScore(score);
        return validated;
    }

    /// {
    ///   責務: [RequireSongId: 曲IDが空でないか確かめる]
    ///   処理: [1: 空のIDを拒否する]
    ///   引数: [songId: 曲ID]
    ///   戻り値: [なし]
    ///   エラー: [ArgumentException: 空のID]
    /// }
    internal static void RequireSongId(Guid songId)
    {
        if (songId == Guid.Empty) throw new ArgumentException("Empty song ID.", nameof(songId));
    }

    /// {
    ///   責務: [ValidCreatedSession: 作成した歌唱セッションが契約どおりで、要求した曲のものか確かめる]
    ///   処理: [1: 状態の契約を見る, 2: 曲IDの一致を見る]
    ///   引数: [snapshot: Coreから読んだ状態, songId: 要求した曲ID]
    ///   戻り値: [検査済みの状態]
    ///   エラー: [InvalidDataException: 契約外、または別の曲のセッション]
    /// }
    internal static KaraokeSessionSnapshot ValidCreatedSession(KaraokeSessionSnapshot snapshot, Guid songId)
    {
        var validated = snapshot.Validate();
        if (validated.SongId != songId) throw new InvalidDataException("Core created a session for another song.");
        return validated;
    }

    /// {
    ///   責務: [KaraokeCommandPath: 歌唱セッションへのコマンド送信の相対パスを作る]
    ///   処理: [1: 空のセッションIDを拒否する, 2: karaoke-sessions/{id}/commandsを返す]
    ///   引数: [sessionId: 対象セッション]
    ///   戻り値: [Core内の相対パス]
    ///   エラー: [ArgumentException: 空のセッションID]
    /// }
    internal static string KaraokeCommandPath(Guid sessionId) =>
        sessionId != Guid.Empty ? $"karaoke-sessions/{sessionId:D}/commands" : throw new ArgumentException("Empty session ID.", nameof(sessionId));

    /// {
    ///   責務: [KaraokeEventsPath: 歌唱セッションのSSE購読の相対パスを作る]
    ///   処理: [1: 空のセッションIDを拒否する, 2: karaoke-sessions/{id}/eventsを返す]
    ///   引数: [sessionId: 対象セッション]
    ///   戻り値: [Core内の相対パス]
    ///   エラー: [ArgumentException: 空のセッションID]
    /// }
    internal static string KaraokeEventsPath(Guid sessionId) =>
        sessionId != Guid.Empty ? $"karaoke-sessions/{sessionId:D}/events" : throw new ArgumentException("Empty session ID.", nameof(sessionId));

    /// {
    ///   責務: [LastEventIdValue: SSEの再開位置をLast-Event-IDの文字列にする]
    ///   処理: [1: 数値を不変文化で文字列にする]
    ///   引数: [seq: 受信済みの最後のevent_seq]
    ///   戻り値: [ヘッダーに入れる文字列]
    /// }
    internal static string LastEventIdValue(ulong seq) => seq.ToString(CultureInfo.InvariantCulture);

    /// {
    ///   責務: [ValidKaraokeCommand: コマンド要求の内容を送る前に確かめる]
    ///   処理: [
    ///     1: 要求とIDを見る,
    ///     2: 種類がplay/pause/seek/stopのどれかか見る,
    ///     3: seekの移動先があるのはseekの時だけか見る
    ///   ]
    ///   引数: [request: コマンド要求]
    ///   戻り値: [なし]
    ///   エラー: [ArgumentException: 送る内容が不正]
    /// }
    internal static void ValidKaraokeCommand(KaraokeCommandRequest request)
    {
        if (request?.Command is null || request.CoreInstanceId == Guid.Empty || request.CommandId == Guid.Empty ||
            request.Command.Type is not ("play" or "pause" or "seek" or "stop") ||
            (request.Command.Type == "seek") != request.Command.SongSample.HasValue)
            throw new ArgumentException("Invalid karaoke command.", nameof(request));
    }

    /// {
    ///   責務: [ValidKaraokeCommandResult: コマンドの応答が契約どおりで、同じセッションのものか確かめる]
    ///   処理: [1: dispositionが既知の値か見る, 2: 状態の有無と契約を見る, 3: セッションIDの一致を見る]
    ///   引数: [result: Coreから読んだ応答, sessionId: 送信先のセッションID]
    ///   戻り値: [同じ応答]
    ///   エラー: [InvalidDataException: 契約外、または別セッションの応答]
    /// }
    internal static KaraokeCommandResult ValidKaraokeCommandResult(KaraokeCommandResult result, Guid sessionId)
    {
        if (result.Disposition is not ("applied" or "no_op" or "replayed") || result.Snapshot is null ||
            result.Snapshot.Validate().SessionId != sessionId)
            throw new InvalidDataException("Invalid Core karaoke command result.");
        return result;
    }

    /// {
    ///   責務: [SongPath: 曲1件の相対パスを作る]
    ///   処理: [1: 空のIDを拒否する, 2: songs/{id}を返す]
    ///   引数: [id: 曲ID]
    ///   戻り値: [Core内の相対パス]
    ///   エラー: [ArgumentException: 空のID]
    /// }
    internal static string SongPath(Guid id) => id != Guid.Empty ? $"songs/{id:D}" : throw new ArgumentException("Empty song ID.", nameof(id));

    /// {
    ///   責務: [QualityReportPath: 曲の品質レポートの相対パスを作る]
    ///   処理: [1: SongPathでIDを確かめる, 2: /quality-reportを付ける]
    ///   引数: [id: 曲ID]
    ///   戻り値: [Core内の相対パス]
    ///   エラー: [ArgumentException: 空のID]
    /// }
    internal static string QualityReportPath(Guid id) => SongPath(id) + "/quality-report";

    /// {
    ///   責務: [SongListPath: 曲一覧の1ページの相対パスを作る]
    ///   処理: [1: 前ページの指定があればafterを付ける, 2: 1ページ100件に固定する]
    ///   引数: [after: 前ページのNextAfter(最初はnull)]
    ///   戻り値: [Core内の相対パス]
    /// }
    internal static string SongListPath(Guid? after) =>
        after is { } start ? $"songs?limit=100&after={start:D}" : "songs?limit=100";

    /// {
    ///   責務: [SongsBySourceAudioPath: 元音声のSHA-256で曲を探す相対パスを作る]
    ///   処理: [1: 64桁の小文字16進か確かめる, 2: source_audio_sha256つきの一覧パスを返す]
    ///   引数: [sha256: 64桁の小文字16進]
    ///   戻り値: [Core内の相対パス]
    ///   エラー: [ArgumentException: 形式が不正]
    /// }
    internal static string SongsBySourceAudioPath(string sha256)
    {
        if (sha256 is not { Length: 64 } || !sha256.All(c => c is (>= '0' and <= '9') or (>= 'a' and <= 'f')))
            throw new ArgumentException("A 64-character lowercase hex SHA-256 is required.", nameof(sha256));
        return $"songs?limit=100&source_audio_sha256={sha256}";
    }

    /// {
    ///   責務: [ValidSongList: 曲一覧の1ページが契約内か確かめる]
    ///   処理: [1: 一覧の有無と件数(100以下)を見る, 2: 各曲のIDが空でないか見る]
    ///   引数: [page: Coreから読んだ1ページ]
    ///   戻り値: [同じページ]
    ///   エラー: [InvalidDataException: 一覧の形式が不正]
    /// }
    internal static SongPage ValidSongList(SongPage page)
    {
        if (page.Songs is null || page.Songs.Length > 100 || page.Songs.Any(song => song is null || song.SongId == Guid.Empty))
            throw new InvalidDataException("Invalid Core song list.");
        return page;
    }

    /// {
    ///   責務: [ValidSongPage: 次ページ指定つきの曲一覧が契約内か確かめる]
    ///   処理: [1: ValidSongListで一覧を見る, 2: 次ページ指定があれば最後の曲IDと一致し、空でないことを見る]
    ///   引数: [page: Coreから読んだ1ページ]
    ///   戻り値: [同じページ]
    ///   エラー: [InvalidDataException: 一覧の形式が不正・次ページ指定の不整合]
    /// }
    internal static SongPage ValidSongPage(SongPage page)
    {
        ValidSongList(page);
        if (page.NextAfter is { } next && (page.Songs.Length == 0 || page.Songs[^1].SongId != next))
            throw new InvalidDataException("Invalid Core song list.");
        return page;
    }

    /// {
    ///   責務: [ValidSong: 曲データが要求した曲のもので契約内か確かめる]
    ///   処理: [1: 曲情報の有無を見る, 2: 曲IDが要求したIDと一致するか見る]
    ///   引数: [bundle: Coreから読んだ曲データ, id: 要求した曲ID]
    ///   戻り値: [同じ曲データ]
    ///   エラー: [InvalidDataException: 別の曲・形式不正]
    /// }
    internal static SongBundle ValidSong(SongBundle bundle, Guid id)
    {
        if (bundle.Song is null || !Guid.TryParse(bundle.Song.SongId, out var returned) || returned != id)
            throw new InvalidDataException("Core returned another song.");
        return bundle;
    }

    /// {
    ///   責務: [ValidEditRequest: 手編集の要求が送れる形か確かめる]
    ///   処理: [1: 要求の有無を見る, 2: 編集opが1件以上あるか見る]
    ///   引数: [request: base_generationと編集op]
    ///   戻り値: [なし]
    ///   エラー: [ArgumentNullException: 要求が無い, ArgumentException: opが空]
    /// }
    internal static void ValidEditRequest(EditSongRequest request)
    {
        ArgumentNullException.ThrowIfNull(request);
        if (request.Ops is null || request.Ops.Length == 0) throw new ArgumentException("No edit ops.", nameof(request));
    }

    /// {
    ///   責務: [ValidEdit: 手編集の応答が要求した曲のもので契約内か確かめる]
    ///   処理: [1: 曲IDの一致と待ちartifactの有無を見る]
    ///   引数: [result: Coreから読んだ応答, id: 要求した曲ID]
    ///   戻り値: [同じ応答]
    ///   エラー: [InvalidDataException: 別の曲・契約外の応答]
    /// }
    internal static EditedSongResult ValidEdit(EditedSongResult result, Guid id)
    {
        if (result.SongId != id || result.Pending is null) throw new InvalidDataException("Core returned an invalid edit result.");
        return result;
    }
}
