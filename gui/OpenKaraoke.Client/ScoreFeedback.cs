using System.IO;

namespace OpenKaraoke.Client;

/// {
///   責務: [ScoreFeedback: 採点結果の暫定/確定ラベルと未採点理由の表示文言を作る。UI非依存の純粋な変換で、判定はCoreの値を写すだけ]
///   フィールド: [なし(静的メソッドのみ)]
///   補足: [未知のfinalityは契約外としてfail closedにし、黙って別のラベルへ置き換えない]
/// }
public static class ScoreFeedback
{
    /// {
    ///   責務: [FinalityLabel: finality値を表示用ラベルにする]
    ///   処理: [1: provisionalは「暫定」, 2: finalは「確定」, 3: それ以外は契約外として例外にする]
    ///   引数: [finality: provisional | final]
    ///   戻り値: [「暫定」または「確定」]
    ///   エラー: [InvalidDataException: 契約外のfinality]
    /// }
    public static string FinalityLabel(string finality) => finality switch
    {
        "provisional" => "暫定",
        "final" => "確定",
        _ => throw new InvalidDataException("Unknown score finality."),
    };

    /// {
    ///   責務: [ResultLabel: 採点結果の表示ラベルを決める。結果がまだ無い時の既定表示を含む]
    ///   処理: [1: resultがnullなら「結果なし」, 2: それ以外はFinalityLabelに従う]
    ///   引数: [result: 採点結果(未取得はnull)]
    ///   戻り値: [「暫定」「確定」「結果なし」のいずれか]
    ///   エラー: [InvalidDataException: 契約外のfinality]
    /// }
    public static string ResultLabel(LiveResultInfo? result) =>
        result is null ? "結果なし" : FinalityLabel(result.Finality);

    /// {
    ///   責務: [ReasonText: 未採点の理由コードを表示用の日本語文言にする]
    ///   処理: [1: nullなら「未採点」だけ, 2: 既知のコードは理由を添えた文言, 3: 未知のコードは汎用の文言]
    ///   引数: [reason: 理由コード(nullあり)]
    ///   戻り値: [表示用の文言]
    /// }
    public static string ReasonText(string? reason) => reason switch
    {
        null => "未採点",
        "microphone_unavailable" => "未採点（マイクが使えないため採点できません）",
        "scoring_rebind_failed" => "未採点（採点の再初期化に失敗しました）",
        "scoring_worker_stopped" => "未採点（採点処理が停止しました）",
        _ => "未採点（想定外の理由のため採点できません）",
    };

    /// {
    ///   責務: [UnscoredText: 採点が得られない時だけ未採点の文言を返す]
    ///   処理: [1: eligibleならnull(結果側の表示を使う), 2: eligibleでなければReasonTextに従う]
    ///   引数: [score: 歌唱採点の現在の状態]
    ///   戻り値: [未採点の文言。採点可能な時はnull]
    /// }
    public static string? UnscoredText(LiveScoreInfo score) =>
        score.Eligible ? null : ReasonText(score.Reason);
}
