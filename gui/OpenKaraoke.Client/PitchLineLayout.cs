namespace OpenKaraoke.Client;

/// {
///   責務: [PitchLinePoint: 歌唱線の描画用の1点。横も縦も0..1の比率]
///   フィールド: [X: 表示窓内の横位置(0が左端), Y: 縦位置(0.0が下端、1.0が上端)]
/// }
public sealed record PitchLinePoint(double X, double Y);

/// {
///   責務: [PitchLineLayout: SingerPitchTrackの出力を、描画用の(X, Y)の線の列へ変換する。UIに依存しない純粋な計算]
///   フィールド: []
///   補足: [Yは PitchAxis.ToNormalizedY で求める。範囲外のXは端(0または1)に収める。XかYが決まらない点は線から外し、そこで線を区切る]
/// }
public static class PitchLineLayout
{
    /// {
    ///   責務: [Layout: 周波数つきの線の一覧を、縦位置つきの線の一覧へ変換する]
    ///   処理: [
    ///     1: 各点のF0HzをPitchAxisで縦位置へ写す,
    ///     2: 縦位置がnullか横位置が非有限(NaN・Infinity)の点は捨て、そこで線を区切って新しい線を始める,
    ///     3: 有限の横位置は0..1に収める,
    ///     4: 点が無い線は結果に含めない
    ///   ]
    ///   引数: [runs: SingerPitchTrack.Renderの出力(無ければ空)]
    ///   戻り値: [線の一覧(各線は時刻順の点列。入力が空なら空)]
    ///   副作用: [なし]
    /// }
    public static IReadOnlyList<IReadOnlyList<PitchLinePoint>> Layout(IReadOnlyList<IReadOnlyList<PitchPoint>> runs)
    {
        var lines = new List<IReadOnlyList<PitchLinePoint>>();
        foreach (var run in runs)
        {
            var current = new List<PitchLinePoint>();
            foreach (var point in run)
            {
                if (!double.IsFinite(point.X) || PitchAxis.ToNormalizedY(point.F0Hz) is not double y)
                {
                    // 横位置か縦位置が決まらない点は線を途切れさせる。
                    if (current.Count > 0) lines.Add(current.ToArray());
                    current.Clear();
                    continue;
                }
                current.Add(new PitchLinePoint(Math.Clamp(point.X, 0.0, 1.0), y));
            }
            if (current.Count > 0) lines.Add(current.ToArray());
        }
        return lines;
    }
}
