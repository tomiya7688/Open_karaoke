using System.Globalization;
using System.IO;

namespace OpenKaraoke.Client;

/// {
///   責務: [ScoreMetricValue: 1つの指標の得点を読む(Core由来 PitchMetrics/TimingMetrics/StabilityMetrics の score のみ)]
///   フィールド: [Score: 0..1の得点]
/// }
public sealed record ScoreMetricValue(double Score);

/// {
///   責務: [ScoreNoteInfo: ノート別の採点結果を表示用に写す(Core由来 NoteScore)。表示に要る項目だけを読む]
///   フィールド: [
///     NoteId: ノートID, StartSample/EndSample: 曲sample上の区間(48kHz, 半開区間), MidiNote: 対象音高,
///     Coverage: 被覆率(0..1), Pitch/Timing/Stability: 項目別の得点(測定できない時はnull), Total: 合成点(0..100)
///   ]
///   補足: [frames・slots などの詳細は読まない。値の範囲は ScoreSummaryModel で検査する]
/// }
public sealed record ScoreNoteInfo(
    string NoteId, ulong StartSample, ulong EndSample, int MidiNote, double Coverage,
    ScoreMetricValue? Pitch, ScoreMetricValue? Timing, ScoreMetricValue? Stability, double Total);

/// {
///   責務: [ScoreSectionInfo: 曲中の区間1つ分の集計結果。表示用の値だけを持つ]
///   フィールド: [
///     StartSample/EndSample: 集計した区間(曲sample, 半開区間), NoteCount: 区間に重なったノート数,
///     Total/Coverage/Pitch/Timing/Stability: 重なり長で加重した平均(該当が無い時はnull)
///   ]
/// }
public sealed record ScoreSectionInfo(
    ulong StartSample, ulong EndSample, int NoteCount,
    double? Total, double? Coverage, double? Pitch, double? Timing, double? Stability);

/// {
///   責務: [NoteGrade: ノート1つの判定段階]
///   フィールド: [Excellent: 優秀, Good: 良い, Fair: 普通, Miss: 不足]
///   補足: [段階の閾値は ScoreSummaryModel に置く。閾値は未校正の暫定値]
/// }
public enum NoteGrade
{
    /// 合成点が優秀の閾値以上
    Excellent,
    /// 合成点が良いの閾値以上
    Good,
    /// 合成点が普通の閾値以上
    Fair,
    /// それ未満
    Miss,
}

/// {
///   責務: [ScoreSummaryModel: 採点結果(Core由来の値)を表示用の点数・判定・区間集計に変換する。UI非依存の純粋な変換で、採点はしない]
///   フィールド: [
///     ExcellentMin/GoodMin/FairMin: ノート判定の閾値(合成点 0..100)。未校正の暫定値で、実録の採点で校正するまで仕様として固定しない
///   ]
///   補足: [範囲外や有限でない値は契約外としてInvalidDataExceptionで拒否し、黙って丸めない]
/// }
public static class ScoreSummaryModel
{
    /// 優秀の閾値(合成点)。暫定値で未校正
    public const double ExcellentMin = 90.0;

    /// 良いの閾値(合成点)。暫定値で未校正
    public const double GoodMin = 75.0;

    /// 普通の閾値(合成点)。暫定値で未校正
    public const double FairMin = 50.0;

    /// {
    ///   責務: [ExcellentLabel/GoodLabel/FairLabel/MissLabel: 判定段階の表示文言]
    ///   補足: [GradeLabel が返す固定文言。表示を変える時は試験の固定値も同時に直す]
    /// }
    public const string ExcellentLabel = "優秀";
    public const string GoodLabel = "良い";
    public const string FairLabel = "普通";
    public const string MissLabel = "不足";

    /// {
    ///   責務: [UnmeasuredText: 測定できない値の表示文言]
    ///   補足: [FormatRatio が null の時に返す。全角のダッシュ]
    /// }
    public const string UnmeasuredText = "—";

    /// {
    ///   責務: [PercentSuffix: 百分率の表示の単位]
    ///   補足: [FormatRatio が整数の後ろに付ける]
    /// }
    public const string PercentSuffix = "%";

    /// {
    ///   責務: [Grade: ノート1つの合成点から判定段階を決める]
    ///   処理: [1: 合成点と被覆率の範囲を検査, 2: 閾値の高い順に段階を決める]
    ///   引数: [note: 判定するノートの採点結果]
    ///   戻り値: [判定段階]
    ///   エラー: [InvalidDataException: 合成点・被覆率が契約の範囲外]
    /// }
    public static NoteGrade Grade(ScoreNoteInfo note)
    {
        ValidateNote(note);
        if (note.Total >= ExcellentMin) return NoteGrade.Excellent;
        if (note.Total >= GoodMin) return NoteGrade.Good;
        if (note.Total >= FairMin) return NoteGrade.Fair;
        return NoteGrade.Miss;
    }

    /// {
    ///   責務: [GradeLabel: 判定段階を表示用の文言にする]
    ///   処理: [1: 段階ごとの固定文言を返す]
    ///   引数: [grade: 判定段階]
    ///   戻り値: [表示文言]
    /// }
    public static string GradeLabel(NoteGrade grade) => grade switch
    {
        NoteGrade.Excellent => ExcellentLabel,
        NoteGrade.Good => GoodLabel,
        NoteGrade.Fair => FairLabel,
        _ => MissLabel,
    };

    /// {
    ///   責務: [FormatTotal: 合成点(0..100)を小数1桁の表示にする]
    ///   処理: [1: 有限かつ0..100の範囲を検査, 2: 小数1桁の不変文化の文字列にする]
    ///   引数: [total: 合成点]
    ///   戻り値: [例 "82.5"]
    ///   エラー: [InvalidDataException: 範囲外または有限でない値]
    /// }
    public static string FormatTotal(double total)
    {
        ValidateRange(total, 0.0, 100.0, "total");
        return total.ToString("F1", CultureInfo.InvariantCulture);
    }

    /// {
    ///   責務: [FormatRatio: 0..1の得点・被覆率を整数の百分率の表示にする。測定できない時は「—」]
    ///   処理: [1: nullなら「—」, 2: 有限かつ0..1を検査, 3: 百分率に四捨五入して「%」を付ける]
    ///   引数: [ratio: 0..1の値(未測定はnull)]
    ///   戻り値: [例 "80%" または "—"]
    ///   エラー: [InvalidDataException: 範囲外または有限でない値]
    /// }
    public static string FormatRatio(double? ratio)
    {
        if (ratio is null) return UnmeasuredText;
        ValidateRange(ratio.Value, 0.0, 1.0, "ratio");
        var percent = Math.Round(ratio.Value * 100.0, MidpointRounding.AwayFromZero);
        return percent.ToString("F0", CultureInfo.InvariantCulture) + PercentSuffix;
    }

    /// {
    ///   責務: [Section: 指定した曲sample区間に重なるノートを、重なり長で加重平均して集計する]
    ///   処理: [1: 区間が空なら例外, 2: 各ノートの範囲を検査, 3: 重なりを持つノートだけ重なり長で加重して項目ごとに平均する。測定できない項目は、その項目を持つノートだけで平均する]
    ///   引数: [notes: 曲全体のノート別結果, startSample: 区間の開始(曲sample), endSample: 区間の終了(曲sample, 含まない)]
    ///   戻り値: [区間の集計。重なるノートが無い時は各平均をnull]
    ///   エラー: [ArgumentOutOfRangeException: endSampleがstartSample以下, InvalidDataException: ノートの値が範囲外]
    /// }
    public static ScoreSectionInfo Section(IReadOnlyList<ScoreNoteInfo> notes, ulong startSample, ulong endSample)
    {
        if (endSample <= startSample)
            throw new ArgumentOutOfRangeException(nameof(endSample), "The section must not be empty.");

        var count = 0;
        var weightAll = 0.0;
        var totalSum = 0.0;
        var coverageSum = 0.0;
        var pitch = new WeightedMean();
        var timing = new WeightedMean();
        var stability = new WeightedMean();

        foreach (var note in notes)
        {
            ValidateNote(note);
            var overlapStart = Math.Max(note.StartSample, startSample);
            var overlapEnd = Math.Min(note.EndSample, endSample);
            if (overlapEnd <= overlapStart) continue;

            var weight = (double)(overlapEnd - overlapStart);
            count++;
            weightAll += weight;
            totalSum += weight * note.Total;
            coverageSum += weight * note.Coverage;
            pitch.Add(weight, note.Pitch?.Score);
            timing.Add(weight, note.Timing?.Score);
            stability.Add(weight, note.Stability?.Score);
        }

        return new ScoreSectionInfo(
            startSample,
            endSample,
            count,
            weightAll > 0 ? totalSum / weightAll : null,
            weightAll > 0 ? coverageSum / weightAll : null,
            pitch.Value,
            timing.Value,
            stability.Value);
    }

    /// {
    ///   責務: [WeightedMean: 測定できた値だけの重み付き平均を作る小さな累積器]
    ///   フィールド: [weight: 測定できた値の重みの和, sum: 重み付きの和]
    /// }
    private sealed class WeightedMean
    {
        private double _weight;
        private double _sum;

        /// {
        ///   責務: [Add: 測定できた値を1つ加える]
        ///   処理: [1: 値がnullなら何もしない, 2: 値があれば重みを掛けて累積する]
        ///   引数: [weight: 重み(重なり長), score: 測定値(未測定はnull)]
        ///   戻り値: [なし]
        /// }
        public void Add(double weight, double? score)
        {
            if (score is null) return;
            _weight += weight;
            _sum += weight * score.Value;
        }

        /// 平均。測定値が無ければnull
        public double? Value => _weight > 0 ? _sum / _weight : null;
    }

    /// {
    ///   責務: [ValidateNote: ノートの値が契約の範囲内か検査する]
    ///   処理: [1: 合成点を0..100, 被覆率と測定済みの得点を0..1で検査, 2: 区間の順序を検査]
    ///   引数: [note: 検査するノート]
    ///   戻り値: [なし]
    ///   エラー: [InvalidDataException: 契約外の値, ArgumentOutOfRangeException: 区間が空または逆順]
    /// }
    private static void ValidateNote(ScoreNoteInfo note)
    {
        ValidateRange(note.Total, 0.0, 100.0, "total");
        ValidateRange(note.Coverage, 0.0, 1.0, "coverage");
        if (note.Pitch is not null) ValidateRange(note.Pitch.Score, 0.0, 1.0, "pitch");
        if (note.Timing is not null) ValidateRange(note.Timing.Score, 0.0, 1.0, "timing");
        if (note.Stability is not null) ValidateRange(note.Stability.Score, 0.0, 1.0, "stability");
        if (note.EndSample <= note.StartSample)
            throw new ArgumentOutOfRangeException(nameof(note), "A note section must not be empty.");
    }

    /// {
    ///   責務: [ValidateRange: 値が有限かつ範囲内であることを確かめる]
    ///   処理: [1: 有限でなければ拒否, 2: 範囲外なら拒否]
    ///   引数: [value: 検査する値, min/max: 許す範囲(両端を含む), name: エラー文に出す項目名]
    ///   戻り値: [なし]
    ///   エラー: [InvalidDataException: 有限でない値または範囲外]
    /// }
    private static void ValidateRange(double value, double min, double max, string name)
    {
        if (!double.IsFinite(value) || value < min || value > max)
            throw new InvalidDataException($"Score value out of contract: {name}.");
    }
}
