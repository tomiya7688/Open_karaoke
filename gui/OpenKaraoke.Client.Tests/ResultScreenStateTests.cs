using System.Text.Json;
using OpenKaraoke.Client;
using static OpenKaraoke.Client.Tests.Program;

namespace OpenKaraoke.Client.Tests;

/// {
///   責務: [ResultScreenStateTests: 結果画面の表示内容(finishedだけ表示、暫定/確定、結果なし、総合点の小数1桁、未採点理由)を検証する。合成JSONと合成の写しのみを使う]
///   フィールド: [Options: snake_caseでCoreの応答を読む設定, Total: 総合点の丸めを確かめる合成JSON]
/// }
internal static class ResultScreenStateTests
{
    private static readonly JsonSerializerOptions Options = new()
    {
        PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower,
        PropertyNameCaseInsensitive = true,
    };

    internal const string Total = """
        {"status":"finished","eligible":true,"reason":null,"result":{"finality":"final","result":{"aggregate":{"pitch":0.9,"timing":0.7,"coverage":1.0,"stability":0.6,"total":82.46,"notes_with_pitch":8,"notes_with_timing":8,"notes_with_stability":8}}}}
        """;

    /// {
    ///   責務: [Snapshot: 結果画面の判定に使うセッションの写しを合成する]
    ///   処理: [1: 識別子を新規に作り、状態と採点情報だけを引数から入れる, 2: 他の項目は契約内の既定値にする]
    ///   引数: [state: セッションの状態, live: 採点情報(無ければnull)]
    ///   戻り値: [合成したセッションの写し]
    /// }
    private static KaraokeSessionSnapshot Snapshot(string state, LiveScoreInfo? live) =>
        new(Guid.NewGuid(), Guid.NewGuid(), Guid.NewGuid(), state, 1, 1, 0, "none",
            new ClockQualityInfo("unknown"), 48000, "whole_song", new ScoreEligibilityInfo("whole_song"), null, 0, live);

    /// {
    ///   責務: [Mapping: 結果画面の表示内容が仕様どおりか確かめる]
    ///   処理: [1: finished以外の状態と無い写しは非表示にする, 2: 暫定・確定の結果を見出しと総合点付きで作る, 3: 結果が無い時と採点情報が無い時の既定表示を確かめる, 4: 総合点を小数1桁に丸める, 5: 未採点の理由を確かめる]
    ///   引数: []
    ///   戻り値: [完了したTask]
    ///   エラー: [InvalidOperationException: 期待と違う表示]
    /// }
    internal static Task Mapping()
    {
        foreach (var state in new[] { "preparing", "ready", "playing", "paused", "interrupted", "stopped", "failed" })
        {
            var hidden = ResultScreenState.Create(Snapshot(state, null));
            Check(!hidden.Visible, "Non-finished state must not show the result screen.");
        }
        Check(!ResultScreenState.Create(null).Visible, "Missing snapshot must not show the result screen.");

        var provisional = JsonSerializer.Deserialize<LiveScoreInfo>(ScoreFeedbackTests.Provisional, Options)!;
        var provisionalView = ResultScreenState.Create(Snapshot("finished", provisional));
        Check(provisionalView.Visible && provisionalView.Heading == "曲が終わりました", "Finished heading wrong.");
        Check(provisionalView.ResultLabel == "暫定" && provisionalView.FinalityLabel == "暫定", "Provisional labels wrong.");
        Check(provisionalView.TotalText == "82.5", "Provisional total wrong.");
        Check(provisionalView.UnscoredText is null, "Scored result should not show unscored text.");

        var final = JsonSerializer.Deserialize<LiveScoreInfo>(ScoreFeedbackTests.Final, Options)!;
        var finalView = ResultScreenState.Create(Snapshot("finished", final));
        Check(finalView.ResultLabel == "確定" && finalView.FinalityLabel == "確定", "Final labels wrong.");
        Check(finalView.TotalText == "77.0", "Final total must keep one decimal.");

        var rounded = JsonSerializer.Deserialize<LiveScoreInfo>(Total, Options)!;
        Check(ResultScreenState.Create(Snapshot("finished", rounded)).TotalText == "82.5", "Total must round to one decimal.");

        var noResult = JsonSerializer.Deserialize<LiveScoreInfo>(NoResultJson, Options)!;
        var noResultView = ResultScreenState.Create(Snapshot("finished", noResult));
        Check(noResultView.Visible && noResultView.ResultLabel == "結果なし", "Missing result label wrong.");
        Check(noResultView.FinalityLabel is null && noResultView.TotalText == "—", "Missing result must show dash and no finality.");
        Check(noResultView.UnscoredText is null, "Eligible without result must not show unscored text.");

        var noScore = ResultScreenState.Create(Snapshot("finished", null));
        Check(noScore.ResultLabel == "結果なし" && noScore.TotalText == "—", "Null live score default wrong.");
        Check(noScore.UnscoredText == "未採点", "Null live score must show only 未採点.");

        var unscored = JsonSerializer.Deserialize<LiveScoreInfo>(ScoreFeedbackTests.Unscored, Options)!;
        var unscoredView = ResultScreenState.Create(Snapshot("finished", unscored));
        Check(unscoredView.ResultLabel == "結果なし" && unscoredView.TotalText == "—", "Unscored default wrong.");
        Check(unscoredView.UnscoredText == "未採点（マイクが使えないため採点できません）", "Unscored reason text wrong.");

        return Task.CompletedTask;
    }

    internal const string NoResultJson = """
        {"status":"active","eligible":true,"reason":null,"result":null}
        """;
}
