namespace OpenKaraoke.Client;

/// {
///   責務: [ScoreAggregateInfo: 採点の集計値(Core由来 ScoreResult.aggregate)。表示に要る総合点と件数だけを読む]
///   フィールド: [
///     Pitch / Timing / Stability: 項目別の点(未測定はnull), Coverage: 歌唱の被覆率, Total: 総合点,
///     NotesWithPitch / NotesWithTiming / NotesWithStability: 項目ごとに採点できたノート数
///   ]
/// }
public sealed record ScoreAggregateInfo(
    double? Pitch, double? Timing, double Coverage, double? Stability, double Total,
    ulong NotesWithPitch, ulong NotesWithTiming, ulong NotesWithStability);

/// {
///   責務: [ScoreResultInfo: 保存可能な採点結果の表示用の写し(Core由来 ScoreResult)。frames・notes の詳細は読まない]
///   フィールド: [Aggregate: 集計値]
/// }
public sealed record ScoreResultInfo(ScoreAggregateInfo Aggregate);

/// {
///   責務: [LiveResultInfo: 採点結果と確定/暫定の区別(Core由来 LiveResult)。JSON名は serde 出力に合わせる]
///   フィールド: [Finality: provisional(暫定) | final(確定), Result: 採点結果(nullにはならない)]
/// }
public sealed record LiveResultInfo(string Finality, ScoreResultInfo Result);

/// {
///   責務: [LiveScoreInfo: 歌唱採点の現在の状態(Core由来 LiveScoreView)。音程frameの詳細は読まない]
///   フィールド: [
///     Status: unavailable | active | finished, Eligible: 採点結果を得られる状態か,
///     Reason: 未採点の理由コード(nullあり), Result: finished後の採点結果(未取得はnull)
///   ]
/// }
public sealed record LiveScoreInfo(string Status, bool Eligible, string? Reason = null, LiveResultInfo? Result = null);
