using System.IO;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace OpenKaraoke.Client;

/// {
///   責務: [ModelInstallManifest: POST /model-installs の本文(導入用manifest)。Python側の導入用manifestと同じ項目名をsnake_caseで送る]
///   フィールド: [ManifestVersion: manifestの版(1), Id: パッケージID, Name: 表示名, Role: Analysis Serviceのrole名, Backend: 結び付ける登録済みAdapterのID, Version: パッケージ版, Files: 取得するファイル一覧]
///   補足: [languages・license等の任意項目は送らない。Python側は省略を既定値として扱う]
/// }
public sealed record ModelInstallManifest(int ManifestVersion, string Id, string Name, string Role, string Backend, string Version, ModelInstallFile[] Files);

/// {
///   責務: [ModelInstallFile: 導入する1ファイルの取得元と期待値]
///   フィールド: [Name: パッケージ直下のファイル名, Url: httpsの取得元, Sha256: 期待するSHA-256(小文字16進64桁), Size: 期待するバイト数]
/// }
public sealed record ModelInstallFile(string Name, string Url, string Sha256, long Size);

/// {
///   責務: [ModelInstallStart: POST /model-installs の応答(202)。導入はCore側のスレッドで進む]
///   フィールド: [Id: パッケージID, State: 開始時の状態(installing)]
/// }
public sealed record ModelInstallStart(string Id, string State);

/// {
///   責務: [ModelInstallStatus: GET /model-installs/{id} の応答。導入中・直近の失敗/中止・保存状態のどれか]
///   フィールド: [Id: パッケージID, State: 導入状態, Error: 失敗・中止の理由コード(無ければnull)]
/// }
public sealed record ModelInstallStatus(string Id, string State, string? Error);

/// {
///   責務: [ModelInstallRules: モデル導入のREST要求の組み立てと応答の解釈を、I/Oを含まない純粋な関数として提供する]
///   フィールド: []
///   補足: [HTTP・認証・期限・本文の読み取りは CoreApiClient に残す。ここは引数と値だけで結果が決まる。Python側の検証(model_install.py)が正で、ここは送信前と受信後の事前確認]
/// }
public static class ModelInstallRules
{
    /// {
    ///   責務: [InstallsPath: 導入開始(POST)の相対パス]
    ///   フィールド: [値: model-installs]
    /// }
    public const string InstallsPath = "model-installs";

    /// {
    ///   責務: [MaxManifestBytes: 導入用manifestの本文の上限(Core側と同じ64 KiB)]
    ///   フィールド: [値: 65536]
    /// }
    public const int MaxManifestBytes = 64 * 1024;

    private const int MaxFiles = 64;
    private const long MaxFileBytes = 8_000_000_000;
    private const long MaxPackageBytes = 16_000_000_000;
    private const string ManifestName = "manifest.json";
    private static readonly string[] KnownStates =
        ["installing", "installed", "not_installed", "corrupt", "unmanaged", "failed", "cancelled"];
    private static readonly string[] DeviceNames =
        ["con", "prn", "aux", "nul", "com1", "com2", "com3", "com4", "com5", "com6", "com7", "com8", "com9", "lpt1", "lpt2", "lpt3", "lpt4", "lpt5", "lpt6", "lpt7", "lpt8", "lpt9"];
    /// {
    ///   責務: [モデルIDの形式を検査する]
    ///   処理: [モデルIDの形式 の正規表現で一致を検査する]
    ///   引数: [なし]
    ///   戻り値: [IdPattern の検査に使う Regex]
    /// }
    private static readonly Regex IdPattern = new(@"^[a-z0-9][a-z0-9._-]{0,63}\z", RegexOptions.CultureInvariant);
    /// {
    ///   責務: [ファイル名の形式を検査する]
    ///   処理: [ファイル名の形式 の正規表現で一致を検査する]
    ///   引数: [なし]
    ///   戻り値: [FileNamePattern の検査に使う Regex]
    /// }
    private static readonly Regex FileNamePattern = new(@"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}\z", RegexOptions.CultureInvariant);
    /// {
    ///   責務: [SHA-256 の16進64桁を検査する]
    ///   処理: [SHA-256 の形式 の正規表現で一致を検査する]
    ///   引数: [なし]
    ///   戻り値: [Sha256Pattern の検査に使う Regex]
    /// }
    private static readonly Regex Sha256Pattern = new(@"^[0-9a-f]{64}\z", RegexOptions.CultureInvariant);

    /// {
    ///   責務: [StatusPath: 導入状態(GET)の相対パスを作る]
    ///   処理: [1: パッケージIDの形式を確かめる, 2: model-installs/{id}を返す]
    ///   引数: [id: パッケージID]
    ///   戻り値: [Core内の相対パス]
    ///   エラー: [ArgumentException: 形式不正のID]
    /// }
    public static string StatusPath(string id)
    {
        RequireId(id, nameof(id));
        return $"{InstallsPath}/{id}";
    }

    /// {
    ///   責務: [InstallBody: 導入開始の本文(JSON)を作る。送る前に項目を確かめる]
    ///   処理: [1: manifestの項目を検査する, 2: snake_caseのJSONへ直列化する, 3: 上限以下か確かめる]
    ///   引数: [manifest: 導入用manifest]
    ///   戻り値: [UTF-8で送るJSON文字列]
    ///   エラー: [ArgumentException: 契約外の項目・上限超過]
    /// }
    public static string InstallBody(ModelInstallManifest manifest)
    {
        ValidManifest(manifest);
        var json = JsonSerializer.Serialize(manifest, CoreApiClient.JsonOptions);
        if (Encoding.UTF8.GetByteCount(json) > MaxManifestBytes)
            throw new ArgumentException("Install manifest is larger than 64 KiB.", nameof(manifest));
        return json;
    }

    /// {
    ///   責務: [ParseStart: 導入開始の応答を読み、同じIDで開始済みか確かめる]
    ///   処理: [1: JSONを読む, 2: IDが要求と同じか見る, 3: 状態がinstallingか見る]
    ///   引数: [json: 応答本文, id: 要求したパッケージID]
    ///   戻り値: [開始の応答]
    ///   エラー: [InvalidDataException: 形式不正・別のID・開始以外の状態]
    /// }
    public static ModelInstallStart ParseStart(string json, string id)
    {
        RequireId(id, nameof(id));
        var value = Deserialize<ModelInstallStart>(json);
        if (value.Id != id || value.State != "installing")
            throw new InvalidDataException("Invalid Core model install start response.");
        return value;
    }

    /// {
    ///   責務: [ParseStatus: 導入状態の応答を読み、要求したIDの既知の状態か確かめる]
    ///   処理: [1: JSONを読む, 2: IDが要求と同じか見る, 3: 状態が既知の7種類のどれかか見る]
    ///   引数: [json: 応答本文, id: 要求したパッケージID]
    ///   戻り値: [導入状態]
    ///   エラー: [InvalidDataException: 形式不正・別のID・未知の状態]
    /// }
    public static ModelInstallStatus ParseStatus(string json, string id)
    {
        RequireId(id, nameof(id));
        var value = Deserialize<ModelInstallStatus>(json);
        if (value.Id != id || Array.IndexOf(KnownStates, value.State) < 0)
            throw new InvalidDataException("Invalid Core model install status response.");
        return value;
    }

    /// {
    ///   責務: [ValidManifest: 導入用manifestの項目が送信できる形か確かめる]
    ///   処理: [
    ///     1: 版・ID・表示名・role・backend・版を見る,
    ///     2: ファイル数と各ファイルの名前・取得元・SHA-256・サイズを見る,
    ///     3: ファイル名の重複(大文字小文字を無視)と合計サイズを見る
    ///   ]
    ///   引数: [manifest: 導入用manifest]
    ///   戻り値: [なし]
    ///   エラー: [ArgumentException: 契約外の項目]
    /// }
    private static void ValidManifest(ModelInstallManifest manifest)
    {
        if (manifest is null) throw new ArgumentNullException(nameof(manifest));
        if (manifest.ManifestVersion != 1 || manifest.Id is null || !IdPattern.IsMatch(manifest.Id) || IsBlankOrLong(manifest.Name, 128) ||
            IsBlankOrLong(manifest.Role, 32) || IsBlankOrLong(manifest.Backend, 128) || IsBlankOrLong(manifest.Version, 64))
            throw new ArgumentException("Install manifest header is invalid.", nameof(manifest));
        if (manifest.Files is null || manifest.Files.Length is < 1 or > MaxFiles)
            throw new ArgumentException("Install manifest must list 1 to 64 files.", nameof(manifest));

        var names = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        long total = 0;
        foreach (var file in manifest.Files)
        {
            if (file is null || file.Name is null || !FileNamePattern.IsMatch(file.Name) || !PortableName(file.Name) ||
                file.Name.Equals(ManifestName, StringComparison.OrdinalIgnoreCase))
                throw new ArgumentException("Install file name is not allowed.", nameof(manifest));
            if (!names.Add(file.Name)) throw new ArgumentException("Install file names must be unique.", nameof(manifest));
            if (file.Url is null || file.Url.Length > 2048 || !HttpsUrl(file.Url))
                throw new ArgumentException("Install file URL must be https without credentials.", nameof(manifest));
            if (file.Sha256 is null || !Sha256Pattern.IsMatch(file.Sha256))
                throw new ArgumentException("Install file SHA-256 must be 64 lowercase hex digits.", nameof(manifest));
            if (file.Size is < 1 or > MaxFileBytes)
                throw new ArgumentException("Install file size is out of range.", nameof(manifest));
            total += file.Size;
        }
        if (total > MaxPackageBytes) throw new ArgumentException("Install package is too large.", nameof(manifest));
    }

    /// {
    ///   責務: [RequireId: パッケージIDの形式を確かめる]
    ///   処理: [1: 正規表現で小文字の英数字・._-・64字以下か見る]
    ///   引数: [id: パッケージID, paramName: 引数名]
    ///   戻り値: [なし]
    ///   エラー: [ArgumentException: 形式不正]
    /// }
    private static void RequireId(string id, string paramName)
    {
        if (id is null || !IdPattern.IsMatch(id)) throw new ArgumentException("Invalid model package ID.", paramName);
    }

    /// {
    ///   責務: [Deserialize: 応答のJSONを型へ読む]
    ///   処理: [1: CoreApiClientと同じ命名規則で読む, 2: null・形式不正を拒否する]
    ///   引数: [json: 応答本文]
    ///   戻り値: [読んだ値(nullではない)]
    ///   エラー: [InvalidDataException: 形式不正]
    /// }
    private static T Deserialize<T>(string json) where T : class
    {
        try
        {
            return JsonSerializer.Deserialize<T>(json ?? "", CoreApiClient.JsonOptions)
                ?? throw new InvalidDataException("Core model install response is empty.");
        }
        catch (JsonException error)
        {
            throw new InvalidDataException("Core model install response is not valid JSON.", error);
        }
    }

    /// {
    ///   責務: [IsBlankOrLong: 文字列が空白だけ・空・上限超えでないか確かめる]
    ///   処理: [1: nullと空白だけを拒否する, 2: 上限より長ければ拒否する]
    ///   引数: [value: 文字列, max: 上限の字数]
    ///   戻り値: [不正ならtrue]
    /// }
    private static bool IsBlankOrLong(string? value, int max) =>
        string.IsNullOrWhiteSpace(value) || value.Length > max;

    /// {
    ///   責務: [PortableName: ファイル名がWindowsを含む各OSでそのまま使えるか判定する]
    ///   処理: [1: 末尾の点を見る, 2: 先頭の名前がデバイス予約名でないか見る]
    ///   引数: [name: ファイル名]
    ///   戻り値: [使えればtrue]
    /// }
    private static bool PortableName(string name)
    {
        var stem = name.Split('.', 2)[0].ToLowerInvariant();
        return !name.EndsWith('.') && Array.IndexOf(DeviceNames, stem) < 0;
    }

    /// {
    ///   責務: [HttpsUrl: 取得元がホストを持つhttpsで、認証情報を含まないか判定する]
    ///   処理: [1: 絶対URIとして解析する, 2: schemeがhttpsでホストがあり、UserInfoが空か見る]
    ///   引数: [url: 取得元URL]
    ///   戻り値: [許可されればtrue]
    /// }
    private static bool HttpsUrl(string url)
    {
        if (!Uri.TryCreate(url, UriKind.Absolute, out var uri)) return false;
        return uri.Scheme == Uri.UriSchemeHttps && uri.Host.Length > 0 && uri.UserInfo.Length == 0 &&
            url.All(c => c is >= '!' and <= '~');
    }
}
