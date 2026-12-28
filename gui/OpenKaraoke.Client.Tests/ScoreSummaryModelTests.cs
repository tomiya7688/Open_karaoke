using System.IO;
using System.Text.Json;
using OpenKaraoke.Client;
using static OpenKaraoke.Client.Tests.Program;

namespace OpenKaraoke.Client.Tests;

/// {
///   責務: [ScoreSummaryModelTests: ノート判定の段階、点数と百分率の表示、区間の重なり加重集計、契約外の値の拒否を検証する。合成JSONのみを使う]
///   フィールド: [Options: snake_caseでCoreの応答を読む設定, Notes: 合成のノート別結果JSON]
/// }
internal static class ScoreSummaryModelTests
{
    private static readonly JsonSerializerOptions Options = new()
    {
        PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower,
        PropertyNameCaseInsensitive = true,
    };

    internal const string Notes = """
        [
          {"note_id":"a","start_sample":0,"end_sample":100,"midi_note":60,"coverage":1.0,"pitch":{"score":0.8},"timing":null,"stability":null,"total":80.0},
          {"note_id":"b","start_sample":100,"end_sample":300,"midi_note":62,"coverage":0.5,"pitch":null,"timing":null,"stability":{"score":0.4},"total":60.0}
        ]
        """;

    /// {
    ///   責務: [Summary: 判定段階・点数表示・区間集計・契約外の値の拒否を確かめる]
    ///   処理: [1: 閾値の境界で段階を確認, 2: 点数と百分率の表示と不正値の拒否を確認, 3: 合成JSONのノートから区間の重なり加重平均と測定できない項目の扱いを確認, 4: 空の区間と範囲外のノートを拒否する]
    ///   引数: []
    ///   戻り値: [完了したTask]
    ///   エラー: [InvalidOperationException: 期待と違う結果]
    /// }
    internal static Task Summary()
    {
        // 判定段階の境界
        Check(ScoreSummaryModel.Grade(Note(90.0)) == NoteGrade.Excellent, "90 must be excellent.");
        Check(ScoreSummaryModel.Grade(Note(89.9)) == NoteGrade.Good, "89.9 must be good.");
        Check(ScoreSummaryModel.Grade(Note(75.0)) == NoteGrade.Good, "75 must be good.");
        Check(ScoreSummaryModel.Grade(Note(50.0)) == NoteGrade.Fair, "50 must be fair.");
        Check(ScoreSummaryModel.Grade(Note(49.9)) == NoteGrade.Miss, "49.9 must be miss.");
        Check(ScoreSummaryModel.GradeLabel(NoteGrade.Excellent) == "優秀", "Excellent label must be fixed.");
        Check(ScoreSummaryModel.GradeLabel(NoteGrade.Good) == "良い", "Good label must be fixed.");
        Check(ScoreSummaryModel.GradeLabel(NoteGrade.Fair) == "普通", "Fair label must be fixed.");
        Check(ScoreSummaryModel.GradeLabel(NoteGrade.Miss) == "不足", "Miss label must be fixed.");
        Check(ScoreSummaryModel.ExcellentLabel == "優秀" && ScoreSummaryModel.GoodLabel == "良い" && ScoreSummaryModel.FairLabel == "普通" && ScoreSummaryModel.MissLabel == "不足", "Grade label constants must match.");
        Check(ScoreSummaryModel.UnmeasuredText == "—" && ScoreSummaryModel.PercentSuffix == "%", "Unmeasured text and percent suffix must be fixed.");

        // 点数と百分率の表示
        Check(ScoreSummaryModel.FormatTotal(82.5) == "82.5", "Total must show one decimal.");
        Check(ScoreSummaryModel.FormatTotal(100.0) == "100.0", "Total 100 must show as 100.0.");
        Check(ScoreSummaryModel.FormatRatio(null) == "—", "Unmeasured ratio must show a dash.");
        Check(ScoreSummaryModel.FormatRatio(0.8) == "80%", "Ratio must show a percent.");
        Check(ScoreSummaryModel.FormatRatio(0.005) == "1%", "Ratio must round half away from zero.");
        Throws<InvalidDataException>(() => ScoreSummaryModel.FormatTotal(100.5), "Total above 100 must fail closed.");
        Throws<InvalidDataException>(() => ScoreSummaryModel.FormatTotal(double.NaN), "NaN total must fail closed.");
        Throws<InvalidDataException>(() => ScoreSummaryModel.FormatRatio(1.2), "Ratio above 1 must fail closed.");

        // 区間集計: [0,200) は A(重なり100) と B(重なり100)
        var notes = JsonSerializer.Deserialize<List<ScoreNoteInfo>>(Notes, Options)!;
        Check(notes.Count == 2 && notes[0].Pitch is { Score: 0.8 } && notes[1].Pitch is null, "Notes were not read.");
        var first = ScoreSummaryModel.Section(notes, 0, 200);
        Check(first.NoteCount == 2, "Both notes overlap the first section.");
        Check(Near(first.Total, 70.0) && Near(first.Coverage, 0.75), "Section total and coverage must be length-weighted.");
        Check(Near(first.Pitch, 0.8), "Pitch must average only the notes that measured it.");
        Check(Near(first.Stability, 0.4) && first.Timing is null, "Stability must average only measured notes; timing stays null.");

        // 区間 [50,150): 重なりはどちらも50
        var middle = ScoreSummaryModel.Section(notes, 50, 150);
        Check(middle.NoteCount == 2 && Near(middle.Total, 70.0), "Overlap length must be the weight.");

        // 重なりが無い区間は件数0・平均null
        var empty = ScoreSummaryModel.Section(notes, 300, 400);
        Check(empty.NoteCount == 0 && empty.Total is null && empty.Coverage is null && empty.Pitch is null, "No overlap must give null means.");

        // 契約外の入力は拒否する
        Throws<ArgumentOutOfRangeException>(() => ScoreSummaryModel.Section(notes, 200, 200), "An empty section must be rejected.");
        var broken = new List<ScoreNoteInfo> { Note(120.0) };
        Throws<InvalidDataException>(() => ScoreSummaryModel.Section(broken, 0, 100), "An out-of-range note must be rejected.");
        return Task.CompletedTask;
    }

    /// {
    ///   責務: [Note: 検査用に区間0..100・被覆率1の合成ノートを作る]
    ///   処理: [1: 指定の合成点を持つノートを作る]
    ///   引数: [total: 合成点]
    ///   戻り値: [合成ノート]
    /// }
    private static ScoreNoteInfo Note(double total) =>
        new("n", 0, 100, 60, 1.0, null, null, null, total);

    /// {
    ///   責務: [Near: 2つの値(nullなら不一致)が誤差1e-9以内で等しいか確かめる]
    ///   処理: [1: nullならfalse, 2: 差の絶対値を比べる]
    ///   引数: [actual: 実際の値(null可), expected: 期待値]
    ///   戻り値: [一致すればtrue]
    /// }
    private static bool Near(double? actual, double expected) =>
        actual is not null && Math.Abs(actual.Value - expected) < 1e-9;

    /// {
    ///   責務: [Throws: 指定の例外が起きることを確かめる]
    ///   処理: [1: 処理を実行, 2: 型の一致する例外なら成功, 3: それ以外は失敗]
    ///   引数: [action: 実行する処理, message: 失敗時の説明]
    ///   戻り値: [なし]
    ///   エラー: [InvalidOperationException: 例外が起きない、または型が違う]
    /// }
    private static void Throws<TException>(Action action, string message) where TException : Exception
    {
        try { action(); }
        catch (TException) { return; }
        throw new InvalidOperationException(message);
    }
}
