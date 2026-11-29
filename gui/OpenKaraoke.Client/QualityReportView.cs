using System.Globalization;
using System.Text.Json;

namespace OpenKaraoke.Client;

/// {
///   責務: [QualityWarningRow: 警告1件の表示用の行。コードが未知でも黙って捨てない]
///   フィールド: [Code: 一意コード, Message: 利用者向け文言, Stage: 解析の段, Range: 曲内の時間範囲, Basis: 根拠の強さの表示]
/// }
public sealed record QualityWarningRow(string Code, string Message, string Stage, string Range, string Basis);

/// {
///   責務: [QualityReportView: Coreの品質レポート(GET /songs/{id}/quality-report)を画面表示用にまとめる。再生可否と警告を示すだけで、精度や歌詞の正しさは主張しない]
///   フィールド: [HasReport: 表示する情報があるか, Playability: 再生可否の文言, Blocked: 必須の整合性違反で再生できないか, Rows: 警告の行, Note: 注記]
/// }
public sealed record QualityReportView(bool HasReport, string Playability, bool Blocked, IReadOnlyList<QualityWarningRow> Rows, string Note)
{
    /// <summary>しきい値は未校正の診断で、解析が正しいかの保証ではない旨(設計書 108.5)。</summary>
    public const string DiagnosticNote =
        "注: 警告は未校正の診断で、歌詞やノートが誤っているとは限りません。解析の精度は保証されません。";

    /// <summary>再整列を採用した曲の注記。採用は「悪化させない」判定で、正しさの保証ではない。</summary>
    public const string RepairNote = "注: 一部を再解析した結果です（採用は悪化しない場合のみ。正しさは保証されません）。";

    private const int SampleRate = 48_000;

    /// {
    ///   責務: [Empty: 品質レポートが無い曲の表示。何も出さない]
    ///   処理: [1: 空の表示データを1つだけ持つ]
    ///   引数: []
    ///   戻り値: [空の表示データ]
    /// }
    public static QualityReportView Empty { get; } = new(false, "", false, [], "");

    /// <summary>レポートはあるが読めない場合。再生可否は主張せず、読めないことだけを示す。</summary>
    public static QualityReportView Unreadable { get; } =
        new(true, "品質レポートを読めませんでした（再生可否は不明）", false, [], "");

    /// {
    ///   責務: [From: Coreが返した品質レポートJSONから表示用データを作る。レポートが無い(null)なら空、読めない形は「読めない」と示す]
    ///   処理: [
    ///     1: nullは空,
    ///     2: format_versionとplayabilityを検証(未知は読めない扱い),
    ///     3: flagsを行にする(未知コード・不正な行も捨てずに表示する),
    ///     4: attempt.kindがrepairなら再解析の注記を加える(不正な形は主張しない)
    ///   ]
    ///   引数: [report: レポートのJSON(null可)]
    ///   戻り値: [表示用データ]
    /// }
    public static QualityReportView From(JsonElement? report)
    {
        if (report is not { ValueKind: JsonValueKind.Object } root) return report is null ? Empty : Unreadable;
        if (!root.TryGetProperty("format_version", out var version) || version.ValueKind != JsonValueKind.Number ||
            !version.TryGetInt32(out var number) || number != 1) return Unreadable;
        var playability = Text(root, "playability") switch
        {
            "playable" => "再生できます（警告なし）",
            "playable_with_warnings" => "再生できます（警告あり）",
            "blocked" => "再生は推奨されません（必須の整合性違反。この画面は再生を止めません）",
            _ => null,
        };
        if (playability is null || !root.TryGetProperty("flags", out var flags) || flags.ValueKind != JsonValueKind.Array)
            return Unreadable;
        var rows = flags.EnumerateArray().Select(Row).ToList();
        var blocked = Text(root, "playability") == "blocked";
        var repaired = root.TryGetProperty("attempt", out var attempt) && attempt.ValueKind == JsonValueKind.Object &&
                       Text(attempt, "kind") == "repair";
        var note = string.Join(" ", new[] { repaired ? RepairNote : "", rows.Count == 0 ? "" : DiagnosticNote }
            .Where(part => part.Length > 0));
        return new QualityReportView(true, playability, blocked, rows, note);
    }

    /// {
    ///   責務: [Row: flag1件を警告の行にする。未知コード・不正な形も捨てずに示す]
    ///   処理: [1: 一意コードを文言へ, 2: 根拠の強さを表示へ, 3: 時間範囲を秒へ]
    ///   引数: [flag: レポートのflag(JSON)]
    ///   戻り値: [警告の行]
    /// }
    private static QualityWarningRow Row(JsonElement flag)
    {
        if (flag.ValueKind != JsonValueKind.Object) return new("不明", "読めない警告です", "—", "—", "—");
        var code = Text(flag, "code") ?? "不明";
        var message = code switch
        {
            "whisper_repeat" => "歌詞の文字起こしに繰り返しの疑いがあります",
            "whisper_hallucination" => "歌詞の文字起こしに存在しない文が混ざった疑いがあります",
            "alignment_low_coverage" => "歌詞とタイミングの対応が十分に取れていない区間があります",
            "boundary_inconsistent" => "区間の境界が処理の前後でずれている疑いがあります",
            "integrity_violation" => "保存データの整合性に問題があります",
            _ => $"未対応の警告コードです: {code}",
        };
        var basis = Text(flag, "calibration_state") switch
        {
            "hard_integrity" => "必須の整合性違反",
            "diagnostic" => "診断（未校正）",
            "calibrated" => $"校正済み（{Text(flag, "calibration_id") ?? "ID不明"}）",
            _ => "根拠不明",
        };
        return new(code, message, Text(flag, "stage") ?? "—", Range(flag), basis);
    }

    /// {
    ///   責務: [Range: flagの48 kHz sample範囲を「開始–終了 秒」にする。範囲が不正なら「—」]
    ///   処理: [1: start/endを読み検証する, 2: 48000で割り小数1桁にする]
    ///   引数: [flag: レポートのflag(JSON)]
    ///   戻り値: [表示用の範囲]
    /// }
    private static string Range(JsonElement flag)
    {
        if (!flag.TryGetProperty("start_sample", out var start) || !start.TryGetInt64(out var from) ||
            !flag.TryGetProperty("end_sample", out var end) || !end.TryGetInt64(out var to) || from < 0 || to <= from)
            return "—";
        return string.Create(CultureInfo.InvariantCulture, $"{(double)from / SampleRate:0.0}–{(double)to / SampleRate:0.0} 秒");
    }

    /// {
    ///   責務: [Text: 文字列の項目だけを読む。無い・文字列でないならnull]
    ///   処理: [1: 項目の型を確認する]
    ///   引数: [obj: JSONオブジェクト, name: 項目名]
    ///   戻り値: [文字列またはnull]
    /// }
    private static string? Text(JsonElement obj, string name) =>
        obj.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString() : null;
}
