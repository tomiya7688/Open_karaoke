namespace OpenKaraoke.Client;

/// {
///   責務: [PitchFrame: 音程の入力から届く1フレーム。曲内の時刻と基本周波数の組]
///   フィールド: [
///     Sample: 曲内の時刻(48kHz sample)。入力の時刻系から曲sampleへの写像は呼び出し側の責務,
///     F0Hz: 有声なら基本周波数(Hz)、無声・不明ならnull
///   ]
///   補足: [無声・不正値の判定は SingerPitchTrack.Add が行うため、この型は値をそのまま運ぶ]
/// }
public sealed record PitchFrame(ulong Sample, double? F0Hz);

/// {
///   責務: [IPitchSource: 音程の入力の抽象。実マイクとテスト用の偽の入力を同じ形で扱えるようにする]
///   フィールド: []
///   補足: [
///     実装は時刻の昇順にフレームを返す(戻り順は保証しない入力は SingerPitchTrack が捨てる)。
///     デバイスの開始・停止・権限は実装側の責務で、この抽象は持たない
///   ]
/// }
public interface IPitchSource
{
    /// {
    ///   責務: [ReadFrames: 前回の呼び出し以降に届いたフレームを古い順に取り出す]
    ///   処理: [1: 未読のフレームを返し、返した分は次回以降に返さない]
    ///   引数: []
    ///   戻り値: [未読フレームの一覧(無ければ空)]
    ///   副作用: [内部の未読位置を進める]
    /// }
    IReadOnlyList<PitchFrame> ReadFrames();
}

/// {
///   責務: [MicPitchFeed: IPitchSourceのフレームを歌唱線の保持点へ流し込み、描画用の線へ変換する。UIに依存しない純粋な変換]
///   フィールド: []
///   補足: [音程の精度は主張しない。実マイクの遅延と採点は未検証]
/// }
public static class MicPitchFeed
{
    /// {
    ///   責務: [Feed: 入力の未読フレームを歌唱線の保持点へ加える]
    ///   処理: [
    ///     1: source.ReadFramesで未読フレームを取り出す,
    ///     2: 各フレームをtrack.Addへ古い順に渡す,
    ///     3: 時刻が戻るフレームはtrack.Addが捨てる
    ///   ]
    ///   引数: [track: 保持先の歌唱線, source: 音程の入力(nullは不可)]
    ///   戻り値: [受理したフレームの件数]
    ///   副作用: [trackの保持点を増やす(上限を超えたら古いものから捨てられる)]
    ///   エラー: [track または source が null なら ArgumentNullException]
    /// }
    public static int Feed(SingerPitchTrack track, IPitchSource source)
    {
        ArgumentNullException.ThrowIfNull(track);
        ArgumentNullException.ThrowIfNull(source);
        var accepted = 0;
        foreach (var frame in source.ReadFrames())
        {
            if (track.Add(frame.Sample, frame.F0Hz)) accepted++;
        }
        return accepted;
    }

    /// {
    ///   責務: [Lines: 保持点を表示窓の位置で切り出し、縦位置つきの描画用の線へ変換する]
    ///   処理: [
    ///     1: track.Renderで表示窓内の線を求める,
    ///     2: PitchLineLayout.Layoutで縦位置へ写す
    ///   ]
    ///   引数: [track: 歌唱線, positionSample: 現在位置(曲内の48kHz sample)]
    ///   戻り値: [線の一覧(各線は時刻順の点列。無ければ空)]
    ///   副作用: [なし]
    /// }
    public static IReadOnlyList<IReadOnlyList<PitchLinePoint>> Lines(SingerPitchTrack track, ulong positionSample)
    {
        ArgumentNullException.ThrowIfNull(track);
        return PitchLineLayout.Layout(track.Render(positionSample));
    }
}
