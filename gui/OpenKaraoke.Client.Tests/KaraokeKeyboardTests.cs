using OpenKaraoke.Client;
using static OpenKaraoke.Client.Tests.Program;

namespace OpenKaraoke.Client.Tests;

/// {
///   責務: [KaraokeKeyboardTests: キー操作のシーク先(左右5秒、Home、範囲の収まり、未知のキー)を検証する。合成の値のみを使う]
///   フィールド: [Second: 1秒のsample数, Duration: 10秒の合成の曲の長さ]
/// }
internal static class KaraokeKeyboardTests
{
    private const ulong Second = SongTimeline.SampleRate;
    private const ulong Duration = 10 * Second;

    /// {
    ///   責務: [SeekTarget: キー操作のシーク先が仕様どおりか確かめる]
    ///   処理: [1: Leftで5秒戻り、先頭付近では0に収まることを確かめる, 2: Rightで5秒進み、末尾ではdurationに収まることを確かめる, 3: Homeで0に戻ることを確かめる, 4: 未知のキーはnullになることを確かめる, 5: 桁あふれしやすい大きい値でも範囲内に収まることを確かめる]
    ///   引数: []
    ///   戻り値: [完了したTask]
    ///   エラー: [InvalidOperationException: 期待と違うシーク先]
    /// }
    internal static Task SeekTarget()
    {
        Check(KaraokeKeyboard.SeekTarget(8 * Second, "Left", Duration) == 3 * Second, "Left must go back 5 seconds.");
        Check(KaraokeKeyboard.SeekTarget(2 * Second, "Left", Duration) == 0, "Left near the start must clamp to 0.");
        Check(KaraokeKeyboard.SeekTarget(0, "Left", Duration) == 0, "Left at the start must stay at 0.");

        Check(KaraokeKeyboard.SeekTarget(3 * Second, "Right", Duration) == 8 * Second, "Right must go forward 5 seconds.");
        Check(KaraokeKeyboard.SeekTarget(8 * Second, "Right", Duration) == Duration, "Right near the end must clamp to duration.");
        Check(KaraokeKeyboard.SeekTarget(Duration, "Right", Duration) == Duration, "Right at the end must stay at duration.");

        Check(KaraokeKeyboard.SeekTarget(7 * Second, "Home", Duration) == 0, "Home must go to 0.");

        Check(KaraokeKeyboard.SeekTarget(3 * Second, "Space", Duration) is null, "Unknown key must return null.");
        Check(KaraokeKeyboard.SeekTarget(3 * Second, "left", Duration) is null, "Key names are case sensitive.");

        Check(KaraokeKeyboard.SeekTarget(ulong.MaxValue - 1, "Right", ulong.MaxValue) == ulong.MaxValue, "Right must not overflow.");
        Check(KaraokeKeyboard.SeekTarget(0, "Left", 0) == 0, "Empty song must clamp to 0.");
        Check(KaraokeKeyboard.SeekTarget(0, "Right", 0) == 0, "Empty song Right must clamp to 0.");

        return Task.CompletedTask;
    }
}
