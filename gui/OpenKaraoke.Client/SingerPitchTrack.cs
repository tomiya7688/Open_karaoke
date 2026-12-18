namespace OpenKaraoke.Client;

/// {
///   責務: [PitchPoint: 歌唱線の1点。表示窓の横位置と基本周波数の組]
///   フィールド: [X: 表示窓の左端を0・右端を1とする横位置(0..1), F0Hz: 基本周波数(Hz)]
/// }
public sealed record PitchPoint(double X, double F0Hz);

/// {
///   責務: [SingerPitchTrack: 曲sample軸の音程観測を保持し、表示窓の横位置へ写す。UIに依存しない純粋な計算]
///   フィールド: [
///     _observations: 曲sampleの昇順の観測(無声はF0Hzがnullで、線を途切れさせる印),
///     _epoch: 受理中のTransportEpoch(未受理ならnull)
///   ]
///   補足: [
///     表示窓は KaraokeViewModel と同じ(現在位置の1秒前から5秒後まで、現在位置は左から1/6)。
///     epochが変わったら保持点を全て捨てる。現行より古いepochの観測は捨てる。
///     観測は Core が曲sampleへ写像済みのものだけを受け取る(GUIは時計を持たない)
///   ]
/// }
public sealed class SingerPitchTrack
{
    /// {
    ///   責務: [MaxObservations: 保持する観測の上限。古いものから捨てて無制限な増加を防ぐ]
    ///   処理: [なし(定数)]
    ///   引数: [なし]
    ///   戻り値: [なし(定数)]
    /// }
    public const int MaxObservations = 4096;

    // 曲sampleの昇順に並べた観測。無声の観測はF0Hzをnullにして、線の区切りとして残す。
    private readonly List<Observation> _observations = [];
    // 受理中のepoch。まだ何も受理していなければnull。
    private ulong? _epoch;

    /// {
    ///   責務: [Observation: 1回の観測。曲sampleと基本周波数(無声ならnull)の組]
    ///   フィールド: [Sample: 曲内の時刻(48kHz sample), F0Hz: 有声なら基本周波数(Hz)、無声ならnull]
    /// }
    private readonly record struct Observation(ulong Sample, double? F0Hz);

    /// {
    ///   責務: [Count: 保持している観測の件数]
    ///   処理: [1: 内部リストの件数を返す]
    ///   引数: []
    ///   戻り値: [件数]
    /// }
    public int Count => _observations.Count;

    /// {
    ///   責務: [Clear: 保持している観測を全て捨てる]
    ///   処理: [1: 観測を空にする]
    ///   引数: []
    ///   戻り値: []
    /// }
    public void Clear() => _observations.Clear();

    /// {
    ///   責務: [Add: 曲sampleの観測を1件加える。時刻が戻る観測や同じ時刻の重複は捨てる]
    ///   処理: [
    ///     1: 最後の観測より後の時刻だけ受理する,
    ///     2: 有限な正の値だけを有声として保持し、それ以外は無声(null)にする,
    ///     3: 上限を超えたら古い観測から捨てる
    ///   ]
    ///   引数: [sample: 曲内の時刻(48kHz sample), f0Hz: 基本周波数(Hz)。無声・不明ならnull]
    ///   戻り値: [受理したらtrue、捨てたらfalse]
    /// }
    public bool Add(ulong sample, double? f0Hz)
    {
        if (_observations.Count > 0 && sample <= _observations[^1].Sample) return false;
        var voiced = f0Hz is double hz && double.IsFinite(hz) && hz > 0;
        _observations.Add(new Observation(sample, voiced ? f0Hz : null));
        if (_observations.Count > MaxObservations)
            _observations.RemoveRange(0, _observations.Count - MaxObservations);
        return true;
    }

    /// {
    ///   責務: [Observe: Coreのセッション状態から、現在位置の音程観測を1件取り込む]
    ///   処理: [
    ///     1: 状態が無ければ全て捨てて終える,
    ///     2: 現行より古いepochの状態は捨てる,
    ///     3: 新しいepochなら保持点を全て捨てて受理する,
    ///     4: live_scoreが無ければ全て捨てる,
    ///     5: 最新frameのF0Hzを現在位置の観測として加える(frameが無ければ無声として区切る)
    ///   ]
    ///   引数: [snapshot: セッション状態(無ければnull)]
    ///   戻り値: [観測を加えたらtrue、捨てた・加えなかったらfalse]
    ///   補足: [最新frameには時刻が無いため、観測時刻はposition_song_sampleを使う(要確認事項)]
    /// }
    public bool Observe(KaraokeSessionSnapshot? snapshot)
    {
        if (snapshot is null)
        {
            Clear();
            return false;
        }
        if (_epoch is ulong current)
        {
            // 現行より古いepochの応答は、保持点を壊さないよう捨てる。
            if (snapshot.TransportEpoch < current) return false;
            if (snapshot.TransportEpoch != current) Clear();
        }
        _epoch = snapshot.TransportEpoch;
        if (snapshot.LiveScore is null)
        {
            Clear();
            return false;
        }
        return Add(snapshot.PositionSongSample, snapshot.LiveScore.LatestFrame?.F0Hz);
    }

    /// {
    ///   責務: [Render: 表示窓に入る観測を、窓内の横位置と区切りつきの線へ変換する]
    ///   処理: [
    ///     1: 窓の左端を現在位置の1秒前、幅を6秒として横位置を求める,
    ///     2: 窓の外の観測は捨てる,
    ///     3: 無声の観測で線を区切り、連続する有声の点を1本の線にまとめる
    ///   ]
    ///   引数: [positionSample: 現在位置(曲内の48kHz sample)]
    ///   戻り値: [線の一覧(各線は時刻順の点列。観測が無ければ空)]
    /// }
    public IReadOnlyList<IReadOnlyList<PitchPoint>> Render(ulong positionSample)
    {
        // 窓の左端は現在位置より前に来うるため、符号付きの値として計算する。
        var windowStart = (double)positionSample - KaraokeViewModel.LeadSamples;
        var windowLength = (double)KaraokeViewModel.WindowSamples;
        var runs = new List<IReadOnlyList<PitchPoint>>();
        var current = new List<PitchPoint>();
        foreach (var observation in _observations)
        {
            if (observation.F0Hz is not double f0)
            {
                // 無声は線を途切れさせる。
                CloseRun(current, runs);
                continue;
            }
            var x = (observation.Sample - windowStart) / windowLength;
            if (x < 0 || x > 1) continue;
            current.Add(new PitchPoint(x, f0));
        }
        CloseRun(current, runs);
        return runs;
    }

    /// {
    ///   責務: [CloseRun: 作りかけの線を一覧へ移し、次の線を空から始める]
    ///   処理: [1: 点が1つ以上あれば配列にして一覧へ加える, 2: 作りかけの線を空にする]
    ///   引数: [current: 作りかけの線, runs: 線の一覧]
    ///   戻り値: []
    /// }
    private static void CloseRun(List<PitchPoint> current, List<IReadOnlyList<PitchPoint>> runs)
    {
        if (current.Count > 0) runs.Add(current.ToArray());
        current.Clear();
    }
}
