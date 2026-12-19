namespace OpenKaraoke.Client;

/// {
///   責務: [KaraokeKeyboard: キー入力を再生中画面の移動先(48kHz sample)へ変換する。UI非依存の純粋な変換で、Avaloniaには依存しない]
///   フィールド: [SeekStepSamples: 左右キーで動かす量(5秒)]
///   補足: [キー名はAvaloniaのKey列挙の名前("Left","Right","Home")を文字列で受ける。表示位置の反映は呼び出し側のKaraokeViewModel.Seekが行う]
/// }
public static class KaraokeKeyboard
{
    // 左右キーで動かす量。移動の単位は曲のsample(48kHz)に揃える。
    private const ulong SeekStepSamples = 5 * (ulong)SongTimeline.SampleRate;

    /// {
    ///   責務: [SeekTarget: キー入力に対応する移動先を求める]
    ///   処理: [
    ///     1: Leftは5秒戻す(0未満にならない)、2: Rightは5秒進める(durationを超えない。加算の前に残り量と比べて桁あふれを防ぐ)、
    ///     3: Homeは0へ戻す、4: 結果をdurationSamplesで上限に収める、5: 対象外のキーはnullを返す
    ///   ]
    ///   引数: [
    ///     current: 現在の表示位置(48kHz sample),
    ///     key: キー名("Left","Right","Home"。他は対象外),
    ///     durationSamples: 曲の長さ(48kHz sample)
    ///   ]
    ///   戻り値: [移動先のsample(0からdurationSamplesの範囲)。対象外のキーならnull]
    /// }
    public static ulong? SeekTarget(ulong current, string key, ulong durationSamples)
    {
        switch (key)
        {
            case "Left":
                // 引き算の前に current > step を確かめ、下限の0で止める
                var back = current > SeekStepSamples ? current - SeekStepSamples : 0;
                return Math.Min(back, durationSamples);
            case "Right":
                // 残り量と比べてから足す。current + step を直接計算すると桁あふれするおそれがあるため
                var room = durationSamples > current ? durationSamples - current : 0;
                return SeekStepSamples >= room ? durationSamples : current + SeekStepSamples;
            case "Home":
                return 0;
            default:
                return null;
        }
    }
}
