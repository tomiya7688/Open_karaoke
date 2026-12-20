using System.Net;
using System.ComponentModel;

namespace OpenKaraoke.Client;

/// {
///   責務: [ModelChoice: モデル選択の候補1件。Idがnullなら「選択を解除する」候補]
///   フィールド: [Id: 組み込みAdapterまたはパッケージのID, Label: 画面に出す名前]
/// }
public sealed record ModelChoice(string? Id, string Label);

/// <summary>UI-independent session state; call on the UI synchronization context.</summary>
public sealed class ShellViewModel : INotifyPropertyChanged, IAsyncDisposable
{
    private readonly Func<string, string, string?, CancellationToken, Task<ICoreConnection>> _launch;
    private ICoreConnection? _connection;
    private CancellationTokenSource? _lifetime;
    private Task _shutdown = Task.CompletedTask;
    private long _epoch;
    private bool _connecting;
    private bool _disconnecting;
    private bool _disposed;
    private bool _submitting;
    private bool _cancelling;
    private JobSnapshot? _job;
    private QualityReportView _quality = QualityReportView.Empty;
    private string _error = "";
    private string _models = "未取得";
    private string _modelPackages = "未取得";
    private IReadOnlyList<SongListItem> _songs = [];
    private SongListItem? _selectedSong;
    private bool _songsLoaded;
    private bool _songsTruncated;
    private bool _songBusy;
    private bool _singing;
    private bool _modelBusy;
    private IReadOnlyList<(string Id, string Role)> _builtins = [];
    private IReadOnlyList<ModelPackageItem> _packages = [];
    private IReadOnlyDictionary<string, string> _modelSelection = new Dictionary<string, string>();
    private IReadOnlyList<string> _modelRoles = [];
    private IReadOnlyList<ModelChoice> _modelChoices = [];
    private string? _selectedModelRole;
    private ModelChoice? _selectedModelChoice;
    private string _executable = Environment.GetEnvironmentVariable("OPEN_KARAOKE_CORE") ??
        Path.Combine(AppContext.BaseDirectory, OperatingSystem.IsWindows() ? "open-karaoke-core.exe" : "open-karaoke-core");
    private string _python = Environment.GetEnvironmentVariable("OPEN_KARAOKE_PYTHON") ?? "";
    private string _data = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "OpenKaraoke");

    public ShellViewModel(Func<string, string, string?, CancellationToken, Task<ICoreConnection>>? launch = null)
    {
        Playback = new PlaybackFollower(Karaoke);
        Preview = new PreviewController(Playback, Karaoke, Editor);
        Playback.PropertyChanged += OnPlaybackChanged;
        Editor.Saved += OnEditSaved;
        Import.Imported += id => _ = OnSongImportedAsync(id);
        _launch = launch ?? (async (executable, data, python, token) =>
            await CoreConnection.StartAsync(executable, data, python, token));
    }

    public event PropertyChangedEventHandler? PropertyChanged;
    private void Changed() => PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(string.Empty));
    public string CoreExecutable { get => _executable; set { _executable = value; Changed(); } }
    public string PythonExecutable { get => _python; set { _python = value; Changed(); } }
    public string DataDirectory { get => _data; set { _data = value; Changed(); } }
    public string Error => _error;
    public string Models => _models;
    public string ModelPackages => _modelPackages;
    public string ConnectionStatus => _disconnecting ? "Coreを終了中" : _connecting ? "Coreを起動中" : _connection is null ? "未接続" : "認証済み・接続中";
    public string SessionId => _connection?.InstanceId.ToString() ?? "—";
    public JobSnapshot? CurrentJob => _job;
    public string JobStatus => _job is null ? "Jobなし" : $"{_job.Status} / {_job.Stage}";
    // 解析Jobの「選択したもの/実際に動いたもの」表示。状態は持たず現在のJobから作る(表示専用)。
    public ModelPlanView ModelPlan => ModelPlanView.From(_job);
    /// <summary>選択中の曲の品質レポート表示。読み込めた曲だけに出し、曲の切替・切断で消す。</summary>
    public QualityReportView Quality => _quality;
    public string JobId => _job?.Id.ToString() ?? "—";
    public double Progress => (_job?.Progress ?? 0) * 100;
    public bool CanConnect => !_disposed && !_connecting && !_disconnecting && _connection is null;
    public bool CanDisconnect => !_disconnecting && (_connecting || _connection is not null);
    public bool CanRun => !_disposed && _connection is not null && !_submitting && (_job is null || _job.IsTerminal);
    public bool CanCancel => !_disposed && _connection is not null && _job is not null && !_job.IsTerminal && !_cancelling;

    // 画面の見た目(状態色・表示切替)専用の派生値。状態の正本は上のフィールドで、ここでは保持しない。
    public bool IsConnected => _connection is not null && !_connecting && !_disconnecting;
    public bool IsTransitioning => _connecting || _disconnecting;
    public bool HasError => _error.Length > 0;
    public bool HasJob => _job is not null;
    // 曲一覧と表示中の曲。曲の取得失敗はCore接続の失敗とは扱わず、エラー表示だけにする。
    public KaraokeViewModel Karaoke { get; } = new();
    // モニタ音量・エコー・リバーブの調整。接続・切断に合わせて読み込みと破棄だけをここから指示する。
    public MixerViewModel Mixer { get; } = new();
    // Coreの歌唱セッションへの追従と再生操作(#16 16.2)。接続・切断に合わせて開始と破棄だけをここから指示する。
    public PlaybackFollower Playback { get; }
    /// {
    ///   責務: [ResultScreen: 曲終了後の結果画面の表示内容(#16 16.4)。Playbackが持つ最新の歌唱セッションの写しから作る]
    ///   処理: [1: 追従中(Following)の時だけPlayback.Sessionを読む(CoreLostでは最後の結果を出さない), 2: ResultScreenState.Createで表示内容にする(finished以外は非表示)]
    ///   引数: []
    ///   戻り値: [結果画面の表示内容]
    ///   エラー: [InvalidDataException: 契約外のfinality(ResultScreenStateに従う)]
    /// }
    public ResultScreenView ResultScreen => ResultScreenState.Create(
        Playback.Link == FollowerLink.Following ? Playback.Session : null);

    /// <summary>元音源から曲を取り込む操作(連鎖の実行・進捗・取消)。</summary>
    /// {
    ///   責務: [Import: 元音源から曲を取り込む操作の状態を持つ]
    ///   処理: [new()で取込の状態を作る]
    ///   引数: [[]]
    ///   戻り値: [[取込の状態]]
    /// }
    public SongImportViewModel Import { get; } = new();
    /// {
    ///   責務: [Editor: 歌詞・ノートの手編集(#38 38.4)。保存はCoreのPATCH /songs/{id}]
    ///   処理: [1: 曲の読込・切断に合わせて読込と破棄だけをここから指示する]
    ///   引数: []
    ///   戻り値: [編集用ViewModel]
    /// }
    public SongEditorViewModel Editor { get; } = new();
    /// {
    ///   責務: [Preview: 編集中の区間のプレビュー再生(#38 38.5)。再生と時計はCoreのセッションが持つ]
    ///   処理: [1: 追従・表示位置・編集状態を束ねて、区間の再生と終端での一時停止だけを依頼する]
    ///   引数: []
    ///   戻り値: [プレビュー制御]
    /// }
    public PreviewController Preview { get; }
    public IReadOnlyList<SongListItem> Songs => _songs;
    // 読み込み中は選択を変えない(完了した曲と選択がずれないようにする)。
    public SongListItem? SelectedSong
    {
        get => _selectedSong;
        set { if (!_songBusy) _selectedSong = value; Changed(); }
    }
    public bool CanRefreshSongs => !_disposed && IsConnected && !_songBusy;
    public bool CanLoadSong => CanRefreshSongs && _selectedSong is { Error: null };
    public string SongLibraryStatus =>
        !IsConnected ? "Coreに接続すると曲を読み込めます" :
        _songBusy ? "読み込み中…" :
        !_songsLoaded ? "「曲一覧を更新」で取り込み済みの曲を表示します" :
        _songs.Count == 0 ? "取り込み済みの曲がありません" :
        _songsTruncated ? $"先頭の{_songs.Count}曲を表示しています(続きは未取得)" :
        $"{_songs.Count}曲";

    // モデルの選択。候補は組み込みAdapterと利用可のパッケージ。選択はAnalysis Service側に保存される。
    public IReadOnlyList<string> ModelRoles => _modelRoles;
    public IReadOnlyList<ModelChoice> ModelChoices => _modelChoices;
    // 通信中は選択を変えない(保存した内容と画面がずれないようにする)。
    public string? SelectedModelRole
    {
        get => _selectedModelRole;
        set { if (!_modelBusy) { _selectedModelRole = value; RebuildModelChoices(); } Changed(); }
    }
    public ModelChoice? SelectedModelChoice
    {
        get => _selectedModelChoice;
        set { if (!_modelBusy) _selectedModelChoice = value; Changed(); }
    }
    public bool CanRefreshModelPackages => !_disposed && IsConnected && !_modelBusy;
    public bool CanApplyModelChoice =>
        CanRefreshModelPackages && _selectedModelRole is not null && _selectedModelChoice is not null &&
        _selectedModelChoice.Id != CurrentModelId(_selectedModelRole);
    public string ModelSelectionSummary =>
        !IsConnected ? "Coreに接続すると選択できます" :
        _modelBusy ? "通信中…" :
        _modelSelection.Count == 0 ? "保存済みの選択はありません" :
        "保存済み: " + string.Join(", ", _modelSelection.OrderBy(pair => pair.Key, StringComparer.Ordinal)
            .Select(pair => $"{Plain(pair.Key)}={Plain(pair.Value)}"));

    public string ProgressText => _job is null ? "—" : $"{Progress:0}%";
    public string JobStatusLabel => _job?.Status switch
    {
        null => "まだJobを実行していません",
        "queued" => "待機中",
        "running" => "実行中",
        "completed" => "完了",
        "failed" => "失敗",
        "cancelled" => "キャンセル済み",
        var other => other,
    };

    public async Task ConnectAsync()
    {
        if (!CanConnect) return;
        var epoch = ++_epoch;
        _lifetime?.Cancel();
        _lifetime?.Dispose();
        _lifetime = new CancellationTokenSource();
        var token = _lifetime.Token;
        _connecting = true;
        _error = "";
        Changed();
        ICoreConnection? pending = null;
        try
        {
            pending = await _launch(CoreExecutable, DataDirectory, PythonExecutable, token);
            var identity = await pending.Api.GetIdentityAsync(token);
            if (identity.Service != "open-karaoke-core" || identity.ApiVersion != 1 || identity.InstanceId != pending.InstanceId)
                throw new InvalidDataException("Coreセッションが一致しません。");
            var models = await pending.Api.GetModelsAsync(token);
            var modelSummary = $"登録Adapter: {models.GetProperty("models").GetArrayLength()}件（重みの導入状態とは別です）";
            var (packageSummary, packages) = await SummarizeModelPackagesAsync(pending.Api, token);
            var selection = await TryGetSelectionAsync(pending.Api, token);
            var builtins = ParseBuiltins(models);
            if (epoch != _epoch || token.IsCancellationRequested) return;
            _connection = pending;
            pending = null;
            _models = modelSummary;
            _modelPackages = packageSummary;
            _builtins = builtins;
            _packages = packages;
            _modelSelection = selection;
            RebuildModelChoices();
            _ = MonitorConnectionAsync(epoch, _connection, token);
            _ = Mixer.AttachAsync(_connection.Api, token);
            Playback.Attach(_connection.Api, _connection.InstanceId, token);
            Import.Attach(_connection.Api, token);
        }
        catch (OperationCanceledException) when (token.IsCancellationRequested) { }
        catch (Exception error)
        {
            if (epoch == _epoch) _error = error.Message;
        }
        finally
        {
            if (pending is not null)
            {
                try { await pending.DisposeAsync(); }
                catch (Exception error)
                {
                    if (epoch == _epoch) _error = $"Coreの終了を確認できません: {error.Message}";
                }
            }
            if (epoch == _epoch) { _connecting = false; Changed(); }
        }
    }

    // manifest由来の文字列は表示前に制御文字を除き、長さを抑える(複数行の表示を崩さないため)。
    private static string Plain(string? value)
    {
        var text = new string((value ?? "").Select(c => char.IsControl(c) ? ' ' : c).ToArray());
        return text.Length > 80 ? text[..80] + "…" : text;
    }

    // モデルパッケージの検出は補助情報。取得に失敗してもCoreへの接続は成功のままにする。
    private static async Task<(string Summary, ModelPackageItem[] Packages)> SummarizeModelPackagesAsync(ICoreApi api, CancellationToken token)
    {
        try
        {
            var packages = await api.GetModelPackagesAsync(token);
            return (DescribePackages(packages), packages);
        }
        catch (OperationCanceledException) when (token.IsCancellationRequested) { throw; }
        catch (InvalidDataException) { return ("応答の形式が不正です", []); }
        catch (Exception) { return ("取得できません", []); }
    }

    private static string DescribePackages(ModelPackageItem[] packages)
    {
        if (packages.Length == 0) return "追加のモデルパッケージはありません";
        var usable = packages.Count(p => p.Status == "available");
        var lines = packages.Take(5).Select(p => p.Status == "available"
            ? $"{Plain(p.Name ?? p.Id)}{(p.Version is null ? "" : " " + Plain(p.Version))}"
            : $"{Plain(p.Id)}: 利用できません({Plain(p.Status)}){(p.Error is null ? "" : " " + Plain(p.Error))}");
        var more = packages.Length > 5 ? $"\n他{packages.Length - 5}件" : "";
        return $"{packages.Length}件(利用可 {usable}件)\n{string.Join("\n", lines)}{more}";
    }

    // 選択の取得失敗も補助情報として扱い、接続は成功のままにする(選択なしとして表示する)。
    private static async Task<IReadOnlyDictionary<string, string>> TryGetSelectionAsync(ICoreApi api, CancellationToken token)
    {
        try { return await api.GetModelSelectionAsync(token); }
        catch (OperationCanceledException) when (token.IsCancellationRequested) { throw; }
        catch (Exception) { return new Dictionary<string, string>(); }
    }

    // 組み込みAdapterの一覧(GET /models)からIDとroleだけを取り出す。形式が合わない行は読み飛ばす。
    private static List<(string Id, string Role)> ParseBuiltins(System.Text.Json.JsonElement models)
    {
        var result = new List<(string, string)>();
        foreach (var item in models.GetProperty("models").EnumerateArray())
        {
            if (item.ValueKind == System.Text.Json.JsonValueKind.Object &&
                item.TryGetProperty("id", out var id) && id.ValueKind == System.Text.Json.JsonValueKind.String &&
                item.TryGetProperty("role", out var role) && role.ValueKind == System.Text.Json.JsonValueKind.String &&
                id.GetString() is { Length: > 0 } idText && role.GetString() is { Length: > 0 } roleText)
                result.Add((idText, roleText));
        }
        return result;
    }

    private string? CurrentModelId(string role) => _modelSelection.TryGetValue(role, out var id) ? id : null;

    /// {
    ///   責務: [RebuildModelChoices: 取得済みの組み込みAdapterとパッケージから、役割と候補の一覧を作り直す]
    ///   処理: [
    ///     1: 候補のある役割(利用可のパッケージを含む)を並べる,
    ///     2: 選択中の役割が無くなっていれば先頭へ戻す,
    ///     3: 選択中の役割の候補を「解除」「組み込み」「パッケージ」の順に作り、保存済みの選択を選ぶ
    ///   ]
    ///   引数: []
    ///   戻り値: []
    /// }
    private void RebuildModelChoices()
    {
        var usable = _packages.Where(p => p.Status == "available" && p.Role is { Length: > 0 }).ToList();
        _modelRoles = _builtins.Select(b => b.Role).Concat(usable.Select(p => p.Role!))
            .Distinct(StringComparer.Ordinal).OrderBy(r => r, StringComparer.Ordinal).ToList();
        if (_selectedModelRole is null || !_modelRoles.Contains(_selectedModelRole))
            _selectedModelRole = _modelRoles.FirstOrDefault();
        var choices = new List<ModelChoice>();
        if (_selectedModelRole is not null)
        {
            choices.Add(new ModelChoice(null, "(選択しない)"));
            choices.AddRange(_builtins.Where(b => b.Role == _selectedModelRole)
                .Select(b => new ModelChoice(b.Id, $"{Plain(b.Id)}(組み込み)")));
            choices.AddRange(usable.Where(p => p.Role == _selectedModelRole)
                .Select(p => new ModelChoice(p.Id, $"{Plain(p.Name ?? p.Id)}(追加)")));
        }
        _modelChoices = choices;
        var current = _selectedModelRole is null ? null : CurrentModelId(_selectedModelRole);
        _selectedModelChoice = choices.FirstOrDefault(c => c.Id == current);
    }

    /// {
    ///   責務: [RefreshModelPackagesAsync: モデルパッケージ一覧と保存済みの選択をCoreから読み直す]
    ///   処理: [
    ///     1: 一覧と選択を取得する(どちらかが失敗すれば表示は変えずエラーだけ示す),
    ///     2: 切断や再接続で古くなっていれば結果を捨てる,
    ///     3: 概要文と候補を作り直す
    ///   ]
    ///   引数: []
    ///   戻り値: []
    /// }
    public async Task RefreshModelPackagesAsync()
    {
        if (!CanRefreshModelPackages || _connection is null || _lifetime is null) return;
        var connection = _connection;
        var epoch = _epoch;
        var token = _lifetime.Token;
        _modelBusy = true;
        _error = "";
        Changed();
        try
        {
            var packages = await connection.Api.GetModelPackagesAsync(token);
            var selection = await connection.Api.GetModelSelectionAsync(token);
            if (epoch != _epoch) return;
            _packages = packages;
            _modelPackages = DescribePackages(packages);
            _modelSelection = selection;
            RebuildModelChoices();
        }
        catch (OperationCanceledException) when (token.IsCancellationRequested) { }
        catch (Exception error)
        {
            if (epoch == _epoch) _error = $"モデル一覧を更新できません: {error.Message}";
        }
        finally
        {
            if (epoch == _epoch) { _modelBusy = false; Changed(); }
        }
    }

    /// {
    ///   責務: [ApplyModelChoiceAsync: 選んだ役割のモデル選択を保存する(「選択しない」なら解除する)]
    ///   処理: [
    ///     1: 役割と候補が選ばれ、保存済みと違うときだけ送る,
    ///     2: 切断や再接続で古くなっていれば結果を捨てる,
    ///     3: 成功したら保存後の選択を表示へ反映し、失敗したらエラーだけ示す
    ///   ]
    ///   引数: []
    ///   戻り値: []
    /// }
    public async Task ApplyModelChoiceAsync()
    {
        if (!CanApplyModelChoice || _connection is null || _lifetime is null ||
            _selectedModelRole is null || _selectedModelChoice is null) return;
        var connection = _connection;
        var epoch = _epoch;
        var token = _lifetime.Token;
        var role = _selectedModelRole;
        var id = _selectedModelChoice.Id;
        _modelBusy = true;
        _error = "";
        Changed();
        try
        {
            var selection = await connection.Api.SetModelSelectionAsync(role, id, token);
            if (epoch != _epoch) return;
            _modelSelection = selection;
            RebuildModelChoices();
        }
        catch (OperationCanceledException) when (token.IsCancellationRequested) { }
        catch (Exception error)
        {
            if (epoch == _epoch) _error = $"モデルを選択できません: {error.Message}";
        }
        finally
        {
            if (epoch == _epoch) { _modelBusy = false; Changed(); }
        }
    }

    public async Task StartTestJobAsync()
    {
        if (!CanRun || _connection is null || _lifetime is null) return;
        var connection = _connection;
        var epoch = _epoch;
        var token = _lifetime.Token;
        _submitting = true;
        _job = null;
        _error = "";
        Changed();
        try
        {
            var request = new CreateJobRequest("analysis.mock", new
            {
                model_id = "mock-v1",
                options = new { steps = 50, delay_ms = 100 },
            });
            var job = await connection.Api.CreateJobAsync(request, token);
            if (epoch != _epoch) return;
            Publish(job);
            await foreach (var snapshot in connection.Api.WatchJobAsync(job.Id, token))
            {
                if (epoch != _epoch) return;
                Publish(snapshot);
            }
        }
        catch (OperationCanceledException) when (token.IsCancellationRequested) { }
        catch (Exception error) { await ConnectionFailedAsync(epoch, error); }
        finally
        {
            if (epoch == _epoch) { _submitting = false; Changed(); }
        }
    }

    public async Task CancelJobAsync()
    {
        if (!CanCancel || _connection is null || _job is null || _lifetime is null) return;
        var epoch = _epoch;
        var id = _job.Id;
        var token = _lifetime.Token;
        _cancelling = true;
        Changed();
        try
        {
            var snapshot = await _connection.Api.CancelJobAsync(id, token);
            if (epoch == _epoch && _job?.Id == id && !_job.IsTerminal) Publish(snapshot);
        }
        catch (OperationCanceledException) when (token.IsCancellationRequested) { }
        catch (Exception error) { await ConnectionFailedAsync(epoch, error); }
        finally
        {
            if (epoch == _epoch) { _cancelling = false; Changed(); }
        }
    }

    /// {
    ///   責務: [RefreshSongsAsync: 取り込み済みの曲一覧をすべてのページから読み直す]
    ///   処理: [
    ///     1: NextAfterをたどって最大50ページ(5000曲)まで取得し、打ち切ったら状態に示す,
    ///     2: 同じ位置を繰り返すページ指定は不正として中止する,
    ///     3: 読み直し中に切断されたら結果を捨てる,
    ///     4: 選択中の曲が一覧から消えていれば選択と表示を外す
    ///   ]
    ///   引数: []
    ///   戻り値: []
    /// }
    public async Task RefreshSongsAsync()
    {
        if (!CanRefreshSongs || _connection is null || _lifetime is null) return;
        var connection = _connection;
        var epoch = _epoch;
        var token = _lifetime.Token;
        _songBusy = true;
        _error = "";
        Changed();
        try
        {
            var songs = new List<SongListItem>();
            Guid? after = null;
            var truncated = false;
            for (var page = 0; ; page++)
            {
                if (page == 50) { truncated = true; break; }
                var result = await connection.Api.ListSongsAsync(after, token);
                songs.AddRange(result.Songs);
                if (result.NextAfter is null) break;
                if (result.NextAfter == after) throw new InvalidDataException("Core repeated the song list page.");
                after = result.NextAfter;
            }
            if (epoch != _epoch) return;
            _songs = songs;
            _songsLoaded = true;
            _songsTruncated = truncated;
            if (_selectedSong is not null)
            {
                // 画面の選択と一致するよう、読み直した一覧の同じ曲へ差し替える。
                // 消えた曲や、読み直しで破損と分かった曲は表示も消す。
                _selectedSong = songs.FirstOrDefault(song => song.SongId == _selectedSong.SongId);
                if (_selectedSong is not { Error: null }) { Karaoke.Clear(); Editor.Clear(); _quality = QualityReportView.Empty; }
            }
        }
        catch (OperationCanceledException) when (token.IsCancellationRequested) { }
        catch (Exception error)
        {
            if (epoch == _epoch) _error = $"曲一覧を取得できません: {error.Message}";
        }
        finally
        {
            if (epoch == _epoch) { _songBusy = false; Changed(); }
        }
    }

    /// {
    ///   責務: [OnSongImportedAsync: 取込完了後に曲一覧を読み直し、登録された曲を選択状態にする]
    ///   処理: [1: 曲一覧を再取得する, 2: 曲IDが一覧にあれば選択する(歌詞の読込は利用者の操作に任せる)]
    ///   引数: [songId: 登録された曲ID]
    ///   戻り値: [完了]
    /// }
    private async Task OnSongImportedAsync(Guid songId)
    {
        try
        {
            await RefreshSongsAsync();
            if (_songs.FirstOrDefault(s => s.SongId == songId) is { } song)
            {
                SelectedSong = song;
                Changed();
            }
        }
        catch (Exception error)
        {
            // 取込は成功しているので、一覧の更新失敗だけを示す(呼び出し元は待たない)。
            _error = $"曲は登録されましたが、一覧を更新できません: {error.Message}";
            Changed();
        }
    }

    /// {
    ///   責務: [LoadQualityAsync: 曲の品質レポートを読んで表示用にする。失敗しても曲の読込は止めない]
    ///   処理: [1: レポートを取得, 2: 無ければ空, 3: 読めない・失敗は「読めない」と示す(再生可否は主張しない)]
    ///   引数: [connection: 接続, id: 曲ID, token: 中断]
    ///   戻り値: [表示用データ]
    ///   エラー: [OperationCanceledException: 中断のみ伝える]
    /// }
    private static async Task<QualityReportView> LoadQualityAsync(ICoreConnection connection, Guid id, CancellationToken token)
    {
        try
        {
            return QualityReportView.From(await connection.Api.GetQualityReportAsync(id, token));
        }
        catch (OperationCanceledException) when (token.IsCancellationRequested) { throw; }
        catch (Exception) { return QualityReportView.Unreadable; }
    }

    /// {
    ///   責務: [LoadSelectedSongAsync: 選択中の曲の歌詞・目標ノートを読み、表示する]
    ///   処理: [
    ///     1: Coreから曲データを取得する,
    ///     2: 48kHzの時間軸として検証する,
    ///     3: 切断や別操作で古くなっていなければ表示へ渡す,
    ///     4: 失敗したら前の曲の表示を消し、エラーだけを示す
    ///   ]
    ///   引数: []
    ///   戻り値: []
    /// }
    public async Task LoadSelectedSongAsync()
    {
        if (!CanLoadSong || _connection is null || _lifetime is null || _selectedSong is null) return;
        var connection = _connection;
        var epoch = _epoch;
        var token = _lifetime.Token;
        var id = _selectedSong.SongId;
        _songBusy = true;
        _error = "";
        _quality = QualityReportView.Empty;
        Changed();
        try
        {
            // 品質レポートは曲と並行に取得し、レポート側の遅延で曲の表示を待たせない。
            var qualityTask = LoadQualityAsync(connection, id, token);
            var bundle = await connection.Api.GetSongAsync(id, token);
            var timeline = new SongTimeline(bundle);
            var quality = await qualityTask;
            if (epoch == _epoch && _selectedSong?.SongId == id)
            {
                Karaoke.Load(timeline, id);
                Editor.Load(connection.Api, id, bundle);
                _quality = quality;
            }
        }
        catch (OperationCanceledException) when (token.IsCancellationRequested) { }
        catch (Exception error)
        {
            if (epoch == _epoch)
            {
                _error = $"曲を読み込めません: {error.Message}";
                Karaoke.Clear();
                Editor.Clear();
                _quality = QualityReportView.Empty;
            }
        }
        finally
        {
            if (epoch == _epoch) { _songBusy = false; Changed(); }
        }
    }

    /// <summary>選択中の曲で歌唱セッションを作れるか。</summary>
    public bool CanSing => CanLoadSong && !_singing;

    /// {
    ///   責務: [SingSelectedSongAsync: 選択中の曲で歌唱セッションを作り、追従を始める]
    ///   処理: [
    ///     1: 作成中・未接続・曲未選択なら何もしない,
    ///     2: CoreへPOST karaoke-sessionsを送る,
    ///     3: 切断や別操作で古くなっていなければPlaybackFollowerへ状態を渡す,
    ///     4: failedの状態は追従しつつエラー文言を出す,
    ///     5: 404/409/422/503などはHTTP状態ごとの文言にする(例外は握りつぶさずエラー表示へ)
    ///   ]
    ///   引数: []
    ///   戻り値: []
    ///   副作用: [Playbackの状態とErrorを更新する]
    /// }
    public async Task SingSelectedSongAsync()
    {
        if (!CanSing || _connection is null || _lifetime is null || _selectedSong is null) return;
        var connection = _connection;
        var epoch = _epoch;
        var token = _lifetime.Token;
        var id = _selectedSong.SongId;
        _singing = true;
        _error = "";
        Changed();
        try
        {
            var snapshot = await connection.Api.CreateKaraokeSessionAsync(id, token);
            if (epoch != _epoch) return;
            Playback.Adopt(snapshot);
            if (snapshot.State == "failed") _error = SingFailureText(snapshot.ErrorCode);
        }
        catch (OperationCanceledException) when (token.IsCancellationRequested) { }
        catch (CoreApiException error)
        {
            if (epoch == _epoch) _error = SingHttpText(error.StatusCode);
        }
        catch (Exception error)
        {
            if (epoch == _epoch) _error = $"歌唱セッションを作れません: {error.Message}";
        }
        finally
        {
            if (epoch == _epoch) { _singing = false; Changed(); }
        }
    }

    /// {
    ///   責務: [SingFailureText: 作成直後のfailed状態の理由を利用者向けの文にする]
    ///   処理: [1: エラーコードごとの文を返す]
    ///   引数: [errorCode: Coreのエラーコード]
    ///   戻り値: [表示文]
    /// }
    private static string SingFailureText(string? errorCode) => errorCode switch
    {
        "device_unavailable" => "歌唱セッションを開始できません: 出力デバイスを借りられません(他のアプリが使用中の可能性があります)",
        { Length: > 0 } code => $"歌唱セッションを開始できません({code})",
        _ => "歌唱セッションを開始できません",
    };

    /// {
    ///   責務: [SingHttpText: 作成が拒否されたHTTP状態を利用者向けの文にする]
    ///   処理: [1: HTTP状態ごとの文を返す]
    ///   引数: [status: Coreが返した状態]
    ///   戻り値: [表示文]
    /// }
    private static string SingHttpText(HttpStatusCode status) => status switch
    {
        HttpStatusCode.NotFound => "歌唱セッションを作れません: 曲または伴奏を利用できません",
        HttpStatusCode.Conflict => "歌唱セッションを作れません: 別の歌唱セッションが稼働中です。先に停止してください",
        HttpStatusCode.ServiceUnavailable => "歌唱セッションを作れません: Coreの音声制御が未設定です",
        HttpStatusCode.UnprocessableEntity => "歌唱セッションを作れません: 曲の指定が不正です",
        _ => $"歌唱セッションを作れません: Coreが拒否しました(HTTP {(int)status})",
    };

    /// {
    ///   責務: [SaveEditsAsync: 歌詞・ノートの未保存の編集をCoreへ保存する]
    ///   処理: [1: 接続中でなければ何もしない, 2: 接続の寿命のtokenで保存する(切断で中断される)]
    ///   引数: []
    ///   戻り値: []
    /// }
    public async Task SaveEditsAsync()
    {
        if (_disposed || _connection is null || _lifetime is null) return;
        await Editor.SaveAsync(_lifetime.Token);
        Changed();
    }

    /// {
    ///   責務: [OnEditSaved: 保存に成功した内容を歌詞・音程バーの表示へ反映する]
    ///   処理: [1: 表示位置を覚える, 2: 保存した内容で表示を読み直す, 3: 位置を戻す]
    ///   引数: [bundle: 保存した内容(曲の基本情報は読込時のもの)]
    ///   戻り値: []
    /// }
    private void OnEditSaved(SongBundle bundle)
    {
        if (!Karaoke.HasSong || Karaoke.SongId != Editor.SongId) return;
        var position = Karaoke.PositionSamples;
        Karaoke.Load(new SongTimeline(bundle), Editor.SongId);
        Karaoke.Seek(position);
    }

    /// {
    ///   責務: [OnPlaybackChanged: Playbackの状態変化を、結果画面の表示内容の変化として通知する]
    ///   処理: [1: ResultScreenの変更だけをPropertyChangedで通知する(他の表示は従来どおりPlaybackの通知で更新される)]
    ///   引数: [sender: 変化元のPlaybackFollower, args: 変化の内容(未使用)]
    ///   戻り値: []
    /// }
    private void OnPlaybackChanged(object? sender, PropertyChangedEventArgs args) =>
        PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(nameof(ResultScreen)));

    private void Publish(JobSnapshot snapshot)
    {
        // A delayed cancellation response must not regress a terminal snapshot.
        if (_job?.Id == snapshot.Id && _job.IsTerminal) return;
        _job = snapshot;
        if (snapshot.Error is not null) _error = snapshot.Error;
        Changed();
    }

    private async Task MonitorConnectionAsync(long epoch, ICoreConnection connection, CancellationToken token)
    {
        try
        {
            while (true)
            {
                await Task.Delay(TimeSpan.FromSeconds(2), token);
                var identity = await connection.Api.GetIdentityAsync(token);
                if (identity.InstanceId != connection.InstanceId)
                    throw new InvalidDataException("Coreが別セッションへ切り替わりました。再接続してください。");
            }
        }
        catch (OperationCanceledException) when (token.IsCancellationRequested) { }
        catch (Exception error) { await ConnectionFailedAsync(epoch, error); }
    }

    private async Task ConnectionFailedAsync(long epoch, Exception error)
    {
        if (epoch != _epoch) return;
        _error = $"Core接続を終了しました: {error.Message}";
        await DisconnectAsync();
    }

    public Task DisconnectAsync()
    {
        // Window close and a simultaneous disconnect/heartbeat failure must
        // await the same shutdown, not report completion while Core still runs.
        if (_disconnecting) return _shutdown;
        var completion = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        _shutdown = completion.Task;
        _disconnecting = true;
        _ = DisconnectCoreAsync(completion);
        return _shutdown;
    }

    private async Task DisconnectCoreAsync(TaskCompletionSource completion)
    {
        var epoch = ++_epoch;
        _lifetime?.Cancel();
        _lifetime?.Dispose();
        _lifetime = null;
        var old = _connection;
        _connection = null;
        _connecting = _submitting = _cancelling = _songBusy = _modelBusy = _singing = false;
        _job = null;
        _models = "未取得";
        _modelPackages = "未取得";
        _builtins = [];
        _packages = [];
        _modelSelection = new Dictionary<string, string>();
        _selectedModelRole = null;
        RebuildModelChoices();
        _songs = [];
        _selectedSong = null;
        _songsLoaded = _songsTruncated = false;
        Karaoke.Clear();
        Editor.Clear();
        _quality = QualityReportView.Empty;
        Mixer.Detach();
        Playback.Detach();
        Import.Detach();
        Changed();
        try
        {
            if (old is not null) await old.DisposeAsync();
        }
        catch (Exception error)
        {
            if (epoch == _epoch) _error = $"Coreの終了を確認できません: {error.Message}";
        }
        finally
        {
            if (epoch == _epoch) { _disconnecting = false; Changed(); }
            completion.TrySetResult();
        }
    }

    public async ValueTask DisposeAsync()
    {
        _disposed = true;
        await DisconnectAsync();
    }
}
