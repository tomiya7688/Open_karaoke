using System.Globalization;

namespace OpenKaraoke.Client;

/// {
///   責務: [ResultScreenView: 曲終了後の結果画面1回分の表示内容。UI非依存の値]
///   フィールド: [
///     Visible: 結果画面を出すか(stateがfinishedの時だけtrue),
///     Heading: 見出し(非表示の時は空),
///     ResultLabel: 暫定/確定/結果なし,
///     FinalityLabel: 暫定/確定(結果が無い時はnull),
///     TotalText: 総合点（小数1桁）。結果が無い時は「—」,
///     UnscoredText: 未採点の理由(採点できている時はnull)
///   ]
/// }
public sealed record ResultScreenView(
    bool Visible, string Heading, string ResultLabel, string? FinalityLabel, string TotalText, string? UnscoredText);

/// {
///   責務: [ResultScreenState: 曲終了時の結果画面の表示内容を作る。UI非依存の純粋な変換で、採点や判定はCoreの値を写すだけ]
///   フィールド: [なし(静的メソッドのみ)]
///   補足: [文言は ScoreFeedback を再利用する。XAMLと画面遷移は含まない]
/// }
public static class ResultScreenState
{
    /// {
    ///   責務: [Hidden: 結果画面を出さない時の表示内容を作る]
    ///   処理: [1: Visibleをfalseにし、他の項目は空または既定値にする]
    ///   引数: []
    ///   戻り値: [非表示のResultScreenView]
    /// }
    private static ResultScreenView Hidden() =>
        new(false, string.Empty, string.Empty, null, "—", null);

    /// {
    ///   責務: [Create: セッションの写しから結果画面の表示内容を作る]
    ///   処理: [1: snapshotがnullまたはStateがfinished以外なら非表示, 2: 結果があればResultLabel・FinalityLabelと総合点(小数1桁)を作る, 3: 結果が無ければ総合点を「—」にする, 4: 採点情報が無ければ「未採点」、あればScoreFeedback.UnscoredTextに従う]
    ///   引数: [snapshot: Coreの歌唱セッションの写し(未取得はnull)]
    ///   戻り値: [結果画面の表示内容]
    ///   エラー: [InvalidDataException: 契約外のfinality(ScoreFeedbackに従う)]
    /// }
    public static ResultScreenView Create(KaraokeSessionSnapshot? snapshot)
    {
        if (snapshot is null || snapshot.State != "finished")
            return Hidden();

        // 採点情報は無い場合があるため、null を未取得として扱う
        var score = snapshot.LiveScore;
        var result = score?.Result;

        var resultLabel = ScoreFeedback.ResultLabel(result);
        var finalityLabel = result is null ? null : ScoreFeedback.FinalityLabel(result.Finality);
        var totalText = result is null
            ? "—"
            : result.Result.Aggregate.Total.ToString("F1", CultureInfo.InvariantCulture);
        var unscoredText = score is null ? ScoreFeedback.ReasonText(null) : ScoreFeedback.UnscoredText(score);

        return new ResultScreenView(true, "曲が終わりました", resultLabel, finalityLabel, totalText, unscoredText);
    }
}
