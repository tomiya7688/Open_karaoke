using System.Text.Json;
using OpenKaraoke.Client;
using static OpenKaraoke.Client.Tests.Program;

namespace OpenKaraoke.Client.Tests;

/// {
///   責務: [ScoreFeedbackTests: 採点結果の暫定/確定ラベル・未採点理由の文言・結果がnullの時の既定表示を検証する。合成JSONのみを使う]
///   フィールド: [Options: snake_caseでCoreの応答を読む設定, Provisional/Final/Unscored/NoReason: 合成JSON]
/// }
internal static class ScoreFeedbackTests
{
    private static readonly JsonSerializerOptions Options = new()
    {
        PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower,
        PropertyNameCaseInsensitive = true,
    };

    internal const string Provisional = """
        {"status":"finished","eligible":true,"reason":null,"result":{"finality":"provisional","result":{"aggregate":{"pitch":0.8,"timing":null,"coverage":1.0,"stability":null,"total":82.5,"notes_with_pitch":4,"notes_with_timing":0,"notes_with_stability":0}}}}
        """;

    internal const string Final = """
        {"status":"finished","eligible":true,"reason":null,"result":{"finality":"final","result":{"aggregate":{"pitch":0.9,"timing":0.7,"coverage":1.0,"stability":0.6,"total":77.0,"notes_with_pitch":8,"notes_with_timing":8,"notes_with_stability":8}}}}
        """;

    internal const string Unscored = """
        {"status":"unavailable","eligible":false,"reason":"microphone_unavailable","result":null}
        """;

    internal const string NoReason = """
        {"status":"active","eligible":false,"reason":null,"result":null}
        """;

    /// {
    ///   責務: [Labels: 暫定/確定ラベル、未採点理由の文言、結果がnullの時の既定表示を確かめる]
    ///   処理: [1: 暫定と確定の応答を読みラベルを確認, 2: 既知・未知・nullの理由文言を確認, 3: 結果がnullの既定表示と未知finalityの拒否を確認]
    ///   引数: []
    ///   戻り値: [完了したTask]
    ///   エラー: [InvalidOperationException: 期待と違う表示]
    /// }
    internal static Task Labels()
    {
        var provisional = JsonSerializer.Deserialize<LiveScoreInfo>(Provisional, Options)!;
        Check(provisional.Eligible && provisional.Result is { Finality: "provisional" }, "Provisional result not read.");
        Check(ScoreFeedback.ResultLabel(provisional.Result) == "暫定", "Provisional label wrong.");
        Check(ScoreFeedback.UnscoredText(provisional) is null, "Scored result should not show unscored text.");

        var final = JsonSerializer.Deserialize<LiveScoreInfo>(Final, Options)!;
        Check(final.Result is { Finality: "final", Result.Aggregate.Total: 77.0 }, "Final result not read.");
        Check(ScoreFeedback.ResultLabel(final.Result) == "確定", "Final label wrong.");

        var unscored = JsonSerializer.Deserialize<LiveScoreInfo>(Unscored, Options)!;
        Check(!unscored.Eligible && unscored.Result is null, "Unscored response not read.");
        Check(ScoreFeedback.UnscoredText(unscored) == "未採点（マイクが使えないため採点できません）", "Known reason text wrong.");
        Check(ScoreFeedback.ReasonText("some_new_code") == "未採点（想定外の理由のため採点できません）", "Unknown reason text wrong.");

        var noReason = JsonSerializer.Deserialize<LiveScoreInfo>(NoReason, Options)!;
        Check(ScoreFeedback.UnscoredText(noReason) == "未採点", "Null reason should show only 未採点.");

        Check(ScoreFeedback.ResultLabel(null) == "結果なし", "Null result default label wrong.");
        Check(ScoreFeedback.FinalityLabel("provisional") == "暫定" && ScoreFeedback.FinalityLabel("final") == "確定", "Finality labels wrong.");

        var rejected = false;
        try { ScoreFeedback.FinalityLabel("unknown"); }
        catch (System.IO.InvalidDataException) { rejected = true; }
        Check(rejected, "Unknown finality must fail closed.");
        return Task.CompletedTask;
    }
}
