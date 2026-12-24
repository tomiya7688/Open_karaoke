using System.Net;
using System.Net.Http;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;
using System.Runtime.CompilerServices;

namespace OpenKaraoke.Client;

/// {
///   責務: [SessionStreamKind: SSEのイベント種別(state・snapshot・gap)]
///   フィールド: [State: 遷移1件, Snapshot: 現在の写し, Gap: 取りこぼしがあり snapshot で復旧したことを表す]
///   補足: [state は遷移1件、snapshot は現在の写し、gap は取りこぼしがあり snapshot で復旧したことを表す]
/// }
public enum SessionStreamKind
{
    State,
    Snapshot,
    Gap,
}

/// {
///   責務: [SessionStreamEvent: Coreの歌唱セッションSSEを型付きにした1件]
///   フィールド: [
///     Kind: イベント種別,
///     EventSeq: Coreが付けた連番(再接続の Last-Event-ID に使う),
///     OldestEventSeq: gapのときだけ値がある。残っている最古のevent_seq,
///     Snapshot: 検証済みのセッション状態
///   ]
///   補足: [GUIは状態を描くだけに使う。再生時計も採点も所有しない]
/// }
public sealed record SessionStreamEvent(
    SessionStreamKind Kind, ulong EventSeq, ulong? OldestEventSeq, KaraokeSessionSnapshot Snapshot);

/// {
///   責務: [SseFrame: SSEの1フレーム(event名と連結したdata)]
///   フィールド: [Event: event欄(省略時は message), Data: data欄を改行で連結した文字列]
/// }
internal sealed record SseFrame(string Event, string Data);

/// {
///   責務: [SseFrameParser: SSEの行を1行ずつ受け取り、空行でフレームを確定する]
///   処理: [1: コメント行(:始まり)は捨てる, 2: event・data欄を集める, 3: 空行でdataがあればフレームにする, 4: 末尾の未確定フレームは捨てる]
///   フィールド: [_data: data欄の連結, _event: event欄, _hasData: data欄の有無]
///   補足: [WHATWG SSEの解析規則に合わせる。idとretryは使わない]
/// }
internal sealed class SseFrameParser
{
    private const string DefaultEvent = "message";
    /// {
    ///   責務: [_data: data欄の値を改行で連結して蓄える作業用の文字列バッファ]
    ///   処理: [Feedで追記し、Dispatchで取り出して空にする]
    ///   引数: []
    ///   戻り値: [なし(フィールドのため)]
    /// }
    private readonly StringBuilder _data = new();
    private string _event = DefaultEvent;
    private bool _hasData;

    /// {
    ///   責務: [Feed: SSEの1行を取り込み、空行なら確定したフレームを返す]
    ///   処理: [1: 空行なら確定する, 2: コメントは無視する, 3: 欄名と値を分け、event・dataを更新する]
    ///   引数: [line: 改行を除いた1行]
    ///   戻り値: [確定したフレーム。確定しなければnull]
    /// }
    public SseFrame? Feed(string line)
    {
        if (line.Length == 0) return Dispatch();
        if (line[0] == ':') return null;
        var colon = line.IndexOf(':');
        var field = colon < 0 ? line : line[..colon];
        var value = colon < 0 ? string.Empty : line[(colon + 1)..];
        if (value.StartsWith(' ')) value = value[1..];
        switch (field)
        {
            case "event":
                _event = value.Length == 0 ? DefaultEvent : value;
                break;
            case "data":
                _data.Append(value).Append('\n');
                _hasData = true;
                break;
        }
        return null;
    }

    /// {
    ///   責務: [Dispatch: 空行を受けてフレームを確定し、次のフレームに備えて欄を空にする]
    ///   処理: [1: data欄が無ければ捨てる, 2: 末尾の改行を除いてフレームにする, 3: 欄を初期化する]
    ///   引数: []
    ///   戻り値: [data欄があればフレーム、無ければnull]
    /// }
    private SseFrame? Dispatch()
    {
        if (!_hasData)
        {
            _event = DefaultEvent;
            return null;
        }
        var frame = new SseFrame(_event, _data.ToString(0, _data.Length - 1));
        _data.Clear();
        _hasData = false;
        _event = DefaultEvent;
        return frame;
    }
}

/// {
///   責務: [SessionEventParser: SSEのフレームとテキストを、型付きの歌唱セッションイベントへ変換する]
///   処理: [1: 行区切りを CRLF・CR・LF として扱う, 2: フレームごとに event 名で分類する, 3: JSONを検証済みの状態へ変換する]
///   フィールド: [LineBreak: CRLF・CR・LFを行区切りとして認識する正規表現]
///   補足: [未知のevent名は前方互換のため無視する。契約外のJSONは InvalidDataException で拒否する]
/// }
internal static class SessionEventParser
{
    /// {
    ///   責務: [LineBreak: 行区切りの正規表現(CRLF・CR・LF)を保持する]
    ///   処理: [一度だけ生成し、ParseTextで行の分割に使う]
    ///   引数: []
    ///   戻り値: [なし(フィールドのため)]
    /// }
    private static readonly Regex LineBreak = new("\r\n|\r|\n", RegexOptions.CultureInvariant);

    /// {
    ///   責務: [ParseText: SSEのテキスト全体から型付きイベントを取り出す]
    ///   処理: [1: 行に分けて順に解析する, 2: 空行で確定したフレームを変換する, 3: 末尾の未確定フレームは含めない]
    ///   引数: [text: SSEの本文]
    ///   戻り値: [取り出したイベントの順序付き一覧(未知のevent名は除く)]
    ///   エラー: [InvalidDataException: 契約外のJSONや状態]
    /// }
    public static IReadOnlyList<SessionStreamEvent> ParseText(string text)
    {
        ArgumentNullException.ThrowIfNull(text);
        var parser = new SseFrameParser();
        var events = new List<SessionStreamEvent>();
        foreach (var line in LineBreak.Split(text))
        {
            var frame = parser.Feed(line);
            if (frame is null) continue;
            var item = ParseFrame(frame);
            if (item is not null) events.Add(item);
        }
        return events;
    }

    /// {
    ///   責務: [ParseFrame: 1フレームを型付きイベントへ変換する]
    ///   処理: [
    ///     1: event名がstate・snapshot・gap以外なら無視する,
    ///     2: JSONを読み、event_seqと状態の有無を確かめる,
    ///     3: 状態を検証し、識別子が外側と一致するか確かめる
    ///   ]
    ///   引数: [frame: 解析済みのSSEフレーム]
    ///   戻り値: [変換したイベント。対象外のevent名ならnull]
    ///   エラー: [InvalidDataException: JSON不正・必須欄の欠落・契約外の状態・識別子の不一致]
    /// }
    internal static SessionStreamEvent? ParseFrame(SseFrame frame)
    {
        var kind = frame.Event switch
        {
            "state" => SessionStreamKind.State,
            "snapshot" => SessionStreamKind.Snapshot,
            "gap" => SessionStreamKind.Gap,
            _ => (SessionStreamKind?)null,
        };
        if (kind is null) return null;

        SessionEventPayload? payload;
        try
        {
            payload = JsonSerializer.Deserialize<SessionEventPayload>(frame.Data, CoreApiClient.JsonOptions);
        }
        catch (JsonException error)
        {
            throw new InvalidDataException("Core session event is not valid JSON.", error);
        }
        if (payload?.EventSeq is not ulong seq || payload.Snapshot is null)
            throw new InvalidDataException("Core session event lacks event_seq or snapshot.");
        if (kind == SessionStreamKind.Gap && payload.OldestEventSeq is null)
            throw new InvalidDataException("Core gap event lacks oldest_event_seq.");

        var snapshot = payload.Snapshot.Validate();
        if (payload.SessionId is Guid sessionId && sessionId != snapshot.SessionId ||
            payload.CoreInstanceId is Guid instanceId && instanceId != snapshot.CoreInstanceId)
            throw new InvalidDataException("Core session event identity does not match its snapshot.");
        return new SessionStreamEvent(kind.Value, seq, payload.OldestEventSeq, snapshot);
    }
}

/// {
///   責務: [SessionEventPayload: SSEのdata欄JSONを受ける内部用の形]
///   フィールド: [
///     EventSeq: event_seq, OldestEventSeq: gapの最古, SessionId・CoreInstanceId: stateの識別子(無ければnull),
///     Snapshot: 状態の写し
///   ]
///   補足: [欠落は null で受け、ParseFrame で契約違反として拒否する]
/// }
internal sealed record SessionEventPayload(
    ulong? EventSeq, ulong? OldestEventSeq, Guid? SessionId, Guid? CoreInstanceId, KaraokeSessionSnapshot? Snapshot);

/// {
///   責務: [SessionEventStream: 歌唱セッションのSSEを購読し、切断時は上限つきで再接続する]
///   フィールド: [
///     _open: 指定のevent_seqの後から購読を開く関数(テストではネットワークを使わない),
///     _delay: 再接続前の待ち(テストでは記録だけする),
///     _maxReconnects: 進展なしで連続して許す再接続の回数
///   ]
///   補足: [終端状態(finished・stopped・failed)を受けたら終わる。接続失敗のうち503とHTTP例外・IO例外だけ再試行する]
/// }
public sealed class SessionEventStream
{
    /// 既定の再接続上限(進展のない連続失敗の回数)。
    public const int DefaultMaxReconnects = 5;
    /// {
    ///   責務: [BaseBackoff: 再接続の待ちの初期値(250ms)を保持する]
    ///   処理: [Backoffの計算の起点に使う]
    ///   引数: []
    ///   戻り値: [なし(フィールドのため)]
    /// }
    private static readonly TimeSpan BaseBackoff = TimeSpan.FromMilliseconds(250);
    /// {
    ///   責務: [MaxBackoff: 再接続の待ちの上限(4秒)を保持する]
    ///   処理: [Backoffの計算結果をこの値で頭打ちにする]
    ///   引数: []
    ///   戻り値: [なし(フィールドのため)]
    /// }
    private static readonly TimeSpan MaxBackoff = TimeSpan.FromSeconds(4);

    private readonly Func<ulong?, CancellationToken, Task<HttpResponseMessage>> _open;
    private readonly Func<TimeSpan, CancellationToken, Task> _delay;
    private readonly int _maxReconnects;

    /// {
    ///   責務: [コンストラクタ: 購読の開き方と再接続の方針を受け取る]
    ///   処理: [1: 引数を検査する, 2: 待ちの既定値(Task.Delay)を入れる]
    ///   引数: [
    ///     open: 受信済みのevent_seq(無ければnull)を受けてSSEの応答を返す関数,
    ///     delay: 再接続前の待ち(省略時はTask.Delay),
    ///     maxReconnects: 進展なしで許す連続再接続の回数(0以上)
    ///   ]
    ///   戻り値: [なし(コンストラクタのため。生成したSessionEventStreamを呼び出し元へ返す)]
    ///   エラー: [ArgumentNullException: open が null, ArgumentOutOfRangeException: maxReconnects が負]
    /// }
    public SessionEventStream(
        Func<ulong?, CancellationToken, Task<HttpResponseMessage>> open,
        Func<TimeSpan, CancellationToken, Task>? delay = null,
        int maxReconnects = DefaultMaxReconnects)
    {
        ArgumentNullException.ThrowIfNull(open);
        if (maxReconnects < 0) throw new ArgumentOutOfRangeException(nameof(maxReconnects));
        _open = open;
        _delay = delay ?? ((time, token) => Task.Delay(time, token));
        _maxReconnects = maxReconnects;
    }

    /// {
    ///   責務: [For: CoreApiClientの接続で、指定セッションのSSE購読を作る]
    ///   処理: [1: 受信済みのevent_seqを Last-Event-ID にしてCoreへ購読を開く]
    ///   引数: [client: Coreへの接続, sessionId: 対象セッション]
    ///   戻り値: [購読のオブジェクト]
    /// }
    public static SessionEventStream For(CoreApiClient client, Guid sessionId)
    {
        ArgumentNullException.ThrowIfNull(client);
        return new SessionEventStream((after, token) => client.OpenSessionEventsAsync(sessionId, after, token));
    }

    /// {
    ///   責務: [WatchAsync: SSEの事象を型付きで流し、切断時は上限まで再接続する]
    ///   処理: [
    ///     1: 購読を開く(失敗は再試行可能なら待って再試行),
    ///     2: 行を読んでフレームを型付きイベントにする,
    ///     3: 同じevent_seqの重複stateは捨てる,
    ///     4: 終端状態で終わる,
    ///     5: 接続が切れたら進展なしの回数を数え、上限を超えたら失敗にする
    ///   ]
    ///   引数: [after: 受信済みの最後のevent_seq(無ければnull), cancellationToken: 中断]
    ///   戻り値: [型付きイベントの非同期列]
    ///   エラー: [
    ///     CoreApiException: 再試行しない失敗(404・409など),
    ///     IOException: 再接続の上限を超えた切断,
    ///     InvalidDataException: 契約外のイベント,
    ///     OperationCanceledException: 中断
    ///   ]
    ///   補足: [イベントを1件でも受けたら連続失敗の数を0に戻す]
    /// }
    public async IAsyncEnumerable<SessionStreamEvent> WatchAsync(
        ulong? after = null, [EnumeratorCancellation] CancellationToken cancellationToken = default)
    {
        ulong? last = after;
        var failures = 0;
        while (true)
        {
            HttpResponseMessage? response = null;
            StreamReader? reader = null;
            try
            {
                response = await _open(last, cancellationToken).ConfigureAwait(false);
                reader = new StreamReader(
                    await response.Content.ReadAsStreamAsync(cancellationToken).ConfigureAwait(false), Encoding.UTF8);
            }
            catch (Exception error) when (IsRecoverable(error))
            {
                reader?.Dispose();
                response?.Dispose();
                if (++failures > _maxReconnects) throw;
                await _delay(Backoff(failures), cancellationToken).ConfigureAwait(false);
                continue;
            }

            var parser = new SseFrameParser();
            try
            {
                while (true)
                {
                    string? line;
                    try
                    {
                        line = await reader.ReadLineAsync(cancellationToken).ConfigureAwait(false);
                    }
                    catch (Exception error) when (IsRecoverable(error))
                    {
                        // 読み取りの切断は、EOFと同じく再接続で扱う。
                        line = null;
                    }
                    if (line is null) break;

                    var frame = parser.Feed(line);
                    if (frame is null) continue;
                    var item = SessionEventParser.ParseFrame(frame);
                    if (item is null) continue;
                    // 再接続後に同じstateが届いても、利用者へは1回だけ渡す。
                    if (item.Kind == SessionStreamKind.State && last is ulong seen && item.EventSeq <= seen) continue;

                    failures = 0;
                    last = item.EventSeq;
                    yield return item;
                    if (item.Snapshot.IsTerminal) yield break;
                }
            }
            finally
            {
                reader.Dispose();
                response.Dispose();
            }

            // 終端前に切れた接続は、進展の有無にかかわらず再接続の対象にする。
            if (++failures > _maxReconnects)
                throw new IOException("Core session event stream was lost beyond the reconnect limit.");
            await _delay(Backoff(failures), cancellationToken).ConfigureAwait(false);
        }
    }

    /// {
    ///   責務: [IsRecoverable: 再試行してよい失敗かを判定する]
    ///   処理: [1: HTTP・IOの例外を再試行対象にする, 2: 503のCoreApiExceptionを再試行対象にする, 3: それ以外は再試行しない]
    ///   引数: [error: 発生した例外]
    ///   戻り値: [再試行してよければtrue]
    /// }
    private static bool IsRecoverable(Exception error) =>
        error is HttpRequestException or IOException or CoreApiException { StatusCode: HttpStatusCode.ServiceUnavailable };

    /// {
    ///   責務: [Backoff: 失敗の回数に応じた再接続前の待ち時間を求める]
    ///   処理: [1: 250msから2倍ずつ増やす, 2: 上限4秒で頭打ちにする]
    ///   引数: [attempt: 連続失敗の回数(1以上)]
    ///   戻り値: [待ち時間]
    /// }
    internal static TimeSpan Backoff(int attempt)
    {
        var milliseconds = BaseBackoff.TotalMilliseconds * Math.Pow(2, attempt - 1);
        return TimeSpan.FromMilliseconds(Math.Min(MaxBackoff.TotalMilliseconds, milliseconds));
    }
}
