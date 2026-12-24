using OpenKaraoke.Client;
using static OpenKaraoke.Client.Tests.Program;

namespace OpenKaraoke.Client.Tests;

/// {
///   責務: [ModelSetupStatusTests: Python側の導入状態4値と未知値が、表示文言と導入可否へ正しく変換されることを検証する]
///   フィールド: []
/// }
internal static class ModelSetupStatusTests
{
    /// {
    ///   責務: [Mapping: 4状態の文言と導入可否、未知値とnullが導入不可の「不明」になることを確認する]
    ///   処理: [1: 未導入・導入済みを変換する, 2: 破損・アプリ管理外を変換する, 3: 未知値とnullを不明として導入不可にする]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static void Mapping()
    {
        var notInstalled = ModelSetupStatus.From("not_installed");
        Check(notInstalled.CanInstall && notInstalled.Label == "未導入" && notInstalled.State == "not_installed", "not_installed must be installable.");

        var installed = ModelSetupStatus.From("installed");
        Check(!installed.CanInstall && installed.Label == "導入済み" && installed.State == "installed", "installed must not be installable.");

        var corrupt = ModelSetupStatus.From("corrupt");
        Check(corrupt.CanInstall && corrupt.Label.Contains("導入し直す") && corrupt.State == "corrupt", "corrupt must allow reinstall.");

        var unmanaged = ModelSetupStatus.From("unmanaged");
        Check(!unmanaged.CanInstall && unmanaged.Label.Contains("アプリ管理外") && unmanaged.State == "unmanaged", "unmanaged must not be installable.");

        var unknown = ModelSetupStatus.From("future_state");
        Check(!unknown.CanInstall && unknown.Label == "不明な状態" && unknown.State == "future_state", "Unknown state must fail closed.");

        var missing = ModelSetupStatus.From(null);
        Check(!missing.CanInstall && missing.Label == "不明な状態" && missing.State == "", "Null state must fail closed.");
    }
}
