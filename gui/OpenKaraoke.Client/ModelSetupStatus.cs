namespace OpenKaraoke.Client;

/// {
///   責務: [ModelSetupStatus: モデルパッケージの導入状態(not_installed/installed/corrupt/unmanaged)を、GUIが表示する文言と導入可否へ変換した表示用の値]
///   フィールド: [State: 元の導入状態の文字列, Label: 表示用の文言, CanInstall: 導入操作を有効にしてよいか]
///   補足: [純粋な変換だけを持ち、画面・ViewModel・XAMLには依存しない。未知の状態は導入不可の「不明」として扱う(fail closed)]
/// }
public sealed record ModelSetupStatus(string State, string Label, bool CanInstall)
{
    /// <summary>Python側: 未導入(モデルパッケージが置かれていない)。</summary>
    public const string NotInstalled = "not_installed";

    /// <summary>Python側: 導入済み(検証済みで利用できる)。</summary>
    public const string Installed = "installed";

    /// <summary>Python側: 破損(導入済みだが検証に失敗した)。</summary>
    public const string Corrupt = "corrupt";

    /// <summary>Python側: アプリ管理外(利用者が手動で置いたもので、アプリは導入元を把握していない)。</summary>
    public const string Unmanaged = "unmanaged";

    /// {
    ///   責務: [From: Python側の導入状態文字列を、表示文言と導入可否を持つ表示用の値へ変換する]
    ///   処理: [1: 4つの既知の状態を照合する, 2: 状態ごとの文言と導入可否を決める, 3: 既知以外・nullは不明として導入不可にする]
    ///   引数: [state: Python側の導入状態文字列(null可)]
    ///   戻り値: [表示用の導入状態。未知の値はState をそのまま保持し、Labelを「不明な状態」にする]
    /// }
    public static ModelSetupStatus From(string? state) => state switch
    {
        NotInstalled => new(NotInstalled, "未導入", CanInstall: true),
        Installed => new(Installed, "導入済み", CanInstall: false),
        Corrupt => new(Corrupt, "破損している(導入し直すと修復できます)", CanInstall: true),
        Unmanaged => new(Unmanaged, "アプリ管理外のため導入できません", CanInstall: false),
        _ => new(state ?? "", "不明な状態", CanInstall: false),
    };
}
