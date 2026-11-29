using System.Net;
using System.Text.Json;
using OpenKaraoke.Client;
using static OpenKaraoke.Client.Tests.Program;

namespace OpenKaraoke.Client.Tests;

/// {
///   責務: [QualityReportTests: 品質レポートの取得と表示用データ(Issue #108 108.5)を検証する。合成JSONのみで、精度は主張しない]
///   フィールド: [WithWarning: 診断警告1件のレポート]
/// }
internal static class QualityReportTests
{
    internal const string WithWarning = """
        {"format_version":1,"playability":"playable_with_warnings","warning_codes":["whisper_repeat"],
         "flags":[{"code":"whisper_repeat","stage":"lyrics","start_sample":480000,"end_sample":576000,
                   "diagnostic":"x","calibration_state":"diagnostic","calibration_id":null}]}
        """;

    private static JsonElement Json(string text) => JsonDocument.Parse(text).RootElement.Clone();

    /// {
    ///   責務: [Mapping: 再生可否・警告文言・時間範囲・根拠の強さを表示にし、未知や不正は黙って捨てず、読めない形はfail closedにする]
    ///   処理: [1: 警告あり/なし/blockedを確認する, 2: 未知コード・不正flag・未知版・未知playabilityを確認する]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static Task Mapping()
    {
        var warned = QualityReportView.From(Json(WithWarning));
        Check(warned.HasReport && !warned.Blocked && warned.Playability.Contains("警告あり") && warned.Rows.Count == 1, "Warning not mapped.");
        var row = warned.Rows[0];
        Check(row.Code == "whisper_repeat" && row.Message.Contains("繰り返し") && row.Stage == "lyrics", "Row text wrong.");
        Check(row.Range == "10.0–12.0 秒" && row.Basis == "診断（未校正）" && warned.Note.Contains("保証されません"), "Range/basis/note wrong.");

        var clean = QualityReportView.From(Json("""{"format_version":1,"playability":"playable","flags":[]}"""));
        Check(clean.HasReport && clean.Rows.Count == 0 && clean.Playability.Contains("警告なし") && clean.Note.Length == 0, "Clean report wrong.");

        var repaired = QualityReportView.From(Json("""
            {"format_version":1,"playability":"playable","attempt":{"kind":"repair","pass_index":1,"parent_report_sha256":"0"},"flags":[]}
            """));
        Check(repaired.Note == QualityReportView.RepairNote && repaired.Rows.Count == 0, "Repair note wrong.");
        var both = QualityReportView.From(Json("""
            {"format_version":1,"playability":"playable_with_warnings","attempt":{"kind":"repair"},
             "flags":[{"code":"whisper_repeat","stage":"lyrics","start_sample":0,"end_sample":48000,"calibration_state":"diagnostic"}]}
            """));
        Check(both.Note.Contains(QualityReportView.RepairNote) && both.Note.Contains(QualityReportView.DiagnosticNote), "Combined note wrong.");
        var notRepair = QualityReportView.From(Json("""{"format_version":1,"playability":"playable","attempt":"x","flags":[]}"""));
        Check(notRepair.Note.Length == 0, "Malformed attempt must not claim a repair.");

        var blocked = QualityReportView.From(Json("""
            {"format_version":1,"playability":"blocked","flags":[{"code":"integrity_violation","stage":"notes",
             "start_sample":0,"end_sample":48000,"calibration_state":"hard_integrity"}]}
            """));
        Check(blocked.Blocked && blocked.Playability.Contains("推奨されません") && blocked.Rows[0].Basis == "必須の整合性違反" && blocked.Rows[0].Range == "0.0–1.0 秒", "Blocked report wrong.");

        var odd = QualityReportView.From(Json("""
            {"format_version":1,"playability":"playable_with_warnings","flags":[
              {"code":"future_code","stage":"notes","start_sample":5,"end_sample":3,"calibration_state":"calibrated","calibration_id":"cal-1"}, 7]}
            """));
        Check(odd.Rows.Count == 2 && odd.Rows[0].Message.Contains("future_code") && odd.Rows[0].Range == "—" &&
              odd.Rows[0].Basis == "校正済み（cal-1）" && odd.Rows[1].Message == "読めない警告です", "Unknown/invalid rows must stay visible.");

        Check(QualityReportView.From(null) == QualityReportView.Empty, "Missing report must be empty.");
        foreach (var bad in new[]
                 {
                     """{"format_version":2,"playability":"playable","flags":[]}""",
                     """{"format_version":1,"playability":"great","flags":[]}""",
                     """{"format_version":1,"playability":"playable"}""",
                     """[1]""",
                 })
            Check(QualityReportView.From(Json(bad)) == QualityReportView.Unreadable, "A report that cannot be read must say so: " + bad);
        Check(!QualityReportView.Unreadable.Blocked, "An unreadable report must not claim to block playback.");
        return Task.CompletedTask;
    }

    /// {
    ///   責務: [ClientRoute: 品質レポートの取得経路を確かめる。404はレポート無し、それ以外の失敗は例外のまま返す]
    ///   処理: [1: 経路とJSONを確認する, 2: 404でnull, 3: 422は例外]
    ///   引数: []
    ///   戻り値: []
    /// }
    internal static async Task ClientRoute()
    {
        var id = Guid.NewGuid();
        var paths = new List<string>();
        using var ok = SongTests.TestClient((request, _) =>
        {
            paths.Add(request.RequestUri!.AbsolutePath);
            return Task.FromResult(SongTests.Raw(WithWarning));
        });
        var report = await ok.GetQualityReportAsync(id);
        Check(paths.SequenceEqual([$"/songs/{id:D}/quality-report"]) && report is { ValueKind: JsonValueKind.Object }, "Route or body wrong.");
        using var missing = SongTests.TestClient((_, _) => Task.FromResult(new HttpResponseMessage(HttpStatusCode.NotFound)));
        Check(await missing.GetQualityReportAsync(id) is null, "404 must mean no report.");
        using var broken = SongTests.TestClient((_, _) => Task.FromResult(new HttpResponseMessage(HttpStatusCode.UnprocessableEntity)));
        await Throws<CoreApiException>(() => broken.GetQualityReportAsync(id));
        await Throws<ArgumentException>(() => ok.GetQualityReportAsync(Guid.Empty));
    }
}
