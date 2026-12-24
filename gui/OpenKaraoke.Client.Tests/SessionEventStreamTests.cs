using System.Net;
using System.Net.Http;
using System.Text;
using OpenKaraoke.Client;
using static OpenKaraoke.Client.Tests.Program;

namespace OpenKaraoke.Client.Tests;

/// {
///   責務: [SessionEventStreamTests: SSEの解析・型付け・再接続方針を、ネットワークを使わずに検証する]
///   フィールド: []
///   補足: [実Coreとの接続は含まない(Unverified)。応答は固定の文字列で作る]
/// }
internal static class SessionEventStreamTests
{
    private const string SessionId = "11111111-1111-1111-1111-111111111111";
    private const string InstanceId = "22222222-2222-2222-2222-222222222222";

    /// {
    ///   責務: [Snapshot: 検証を通る歌唱セッションの状態JSONを作る]
    ///   処理: [1: 固定の識別子で状態を組む, 2: 状態名と版を埋める]
    ///   引数: [state: 状態名, revision: state_revision]
    ///   戻り値: [JSON文字列]
    /// }
    private static string Snapshot(string state, int revision) =>
        "{\"session_id\":\"" + SessionId + "\",\"core_instance_id\":\"" + InstanceId + "\"," +
        "\"song_id\":\"33333333-3333-3333-3333-333333333333\",\"state\":\"" + state + "\"," +
        $"\"state_revision\":{revision},\"transport_epoch\":0,\"position_song_sample\":0," +
        "\"position_source\":\"none\",\"clock_quality\":{\"kind\":\"unknown\"},\"duration_samples\":48000," +
        "\"scoring_mode\":\"practice\",\"score_eligibility\":{\"kind\":\"practice\"},\"stale_rejections\":0}";

    /// {
    ///   責務: [StateEvent: state欄のSSEフレームを作る]
    ///   処理: [1: event名stateとdataを並べる]
    ///   引数: [seq: event_seq, state: 状態名]
    ///   戻り値: [SSEの1フレーム文字列(空行つき)]
    /// }
    private static string StateEvent(int seq, string state) =>
        "event: state\ndata: {\"event_seq\":" + seq + ",\"core_instance_id\":\"" + InstanceId +
        "\",\"session_id\":\"" + SessionId + "\",\"state_revision\":" + seq + ",\"transport_epoch\":0," +
        "\"snapshot\":" + Snapshot(state, seq) + "}\n\n";

    /// {
    ///   責務: [Response: 固定のSSE本文を持つ応答を作る]
    ///   処理: [1: text/event-streamの本文を入れる]
    ///   引数: [text: SSE本文]
    ///   戻り値: [HTTP応答]
    /// }
    private static HttpResponseMessage Response(string text) => new(HttpStatusCode.OK)
    {
        Content = new StringContent(text, Encoding.UTF8, "text/event-stream"),
    };

    /// {
    ///   責務: [Collect: 購読の列を最後まで読んで一覧にする]
    ///   処理: [1: WatchAsyncを列挙し、順に追加する]
    ///   引数: [stream: 購読, after: 受信済みの最後のevent_seq]
    ///   戻り値: [受け取ったイベントの一覧]
    /// }
    private static async Task<List<SessionStreamEvent>> Collect(SessionEventStream stream, ulong? after = null)
    {
        var items = new List<SessionStreamEvent>();
        await foreach (var item in stream.WatchAsync(after)) items.Add(item);
        return items;
    }

    /// {
    ///   責務: [ParseTextTypes: SSE本文からstate・snapshot・gapを型付きで取り出し、対象外を捨てる]
    ///   処理: [1: CRLF・コメント・未知のevent名・末尾の未確定フレームを混ぜて解析する, 2: 種別・event_seq・gapの最古を確かめる]
    ///   引数: []
    ///   戻り値: []
    /// }
    public static void ParseTextTypes()
    {
        var text = ": keep-alive\r\n" +
            "event: state\r\ndata: {\"event_seq\":1,\"snapshot\":" + Snapshot("ready", 1) + "}\r\n\r\n" +
            "event: unknown\ndata: {}\n\n" +
            "event: snapshot\ndata: {\"event_seq\":2,\"snapshot\":" + Snapshot("playing", 2) + "}\n\n" +
            "event: gap\ndata: {\"oldest_event_seq\":1,\"event_seq\":5,\"snapshot\":" + Snapshot("paused", 5) + "}\n\n" +
            "event: state\ndata: {\"event_seq\":6";
        var events = SessionEventParser.ParseText(text);
        Check(events.Count == 3, $"Expected 3 typed events, got {events.Count}.");
        Check(events[0].Kind == SessionStreamKind.State && events[0].EventSeq == 1, "The first state event was not typed.");
        Check(events[1].Kind == SessionStreamKind.Snapshot && events[1].EventSeq == 2, "The snapshot event was not typed.");
        Check(events[2].Kind == SessionStreamKind.Gap && events[2].EventSeq == 5 && events[2].OldestEventSeq == 1,
            "The gap event lost its oldest_event_seq.");
        Check(events[2].Snapshot.State == "paused" && !events[2].Snapshot.IsTerminal, "The gap snapshot was not validated.");
    }

    /// {
    ///   責務: [ParseMultilineData: data欄が複数行のとき改行で連結されることを確かめる]
    ///   処理: [1: 2行のdataを持つフレームを解析し、JSONとして読めることを確かめる]
    ///   引数: []
    ///   戻り値: []
    /// }
    public static void ParseMultilineData()
    {
        var json = "{\"event_seq\":3,\"snapshot\":" + Snapshot("stopped", 3) + "}";
        var text = "event: snapshot\ndata: " + json.Replace(",\"snapshot\"", ",\ndata: \"snapshot\"") + "\n\n";
        var events = SessionEventParser.ParseText(text);
        Check(events.Count == 1 && events[0].EventSeq == 3 && events[0].Snapshot.IsTerminal,
            "Multi-line data was not joined before parsing.");
    }

    /// {
    ///   責務: [RejectInvalid: 契約外のイベントを InvalidDataException で拒否することを確かめる]
    ///   処理: [1: 不正JSON, 2: 不明な状態名, 3: 外側のsession_idと状態の不一致, 4: gapにoldest_event_seqが無い, の4件を調べる]
    ///   引数: []
    ///   戻り値: []
    /// }
    public static void RejectInvalid()
    {
        var bad = new[]
        {
            "event: state\ndata: {not json\n\n",
            "event: snapshot\ndata: {\"event_seq\":1,\"snapshot\":" + Snapshot("bogus", 1) + "}\n\n",
            "event: state\ndata: {\"event_seq\":1,\"session_id\":\"44444444-4444-4444-4444-444444444444\"," +
                "\"snapshot\":" + Snapshot("ready", 1) + "}\n\n",
            "event: gap\ndata: {\"event_seq\":1,\"snapshot\":" + Snapshot("ready", 1) + "}\n\n",
        };
        foreach (var text in bad)
        {
            var rejected = false;
            try { SessionEventParser.ParseText(text); }
            catch (InvalidDataException) { rejected = true; }
            Check(rejected, "A contract-violating session event was accepted.");
        }
    }

    /// {
    ///   責務: [Reconnect: 切断後は最後のevent_seqを Last-Event-ID にして再接続し、重複を渡さないことを確かめる]
    ///   処理: [1: 1件で切れる接続、2: 重複の1を含み終端で終わる接続を用意する, 3: 2回目の要求がafter=1であることと、待ちが1回であることを確かめる]
    ///   引数: []
    ///   戻り値: []
    /// }
    public static async Task Reconnect()
    {
        var afters = new List<ulong?>();
        var delays = new List<TimeSpan>();
        var responses = new Queue<string>(new[]
        {
            StateEvent(1, "ready"),
            StateEvent(1, "ready") + StateEvent(2, "playing") + StateEvent(3, "finished"),
        });
        var stream = new SessionEventStream(
            (after, _) =>
            {
                afters.Add(after);
                return Task.FromResult(Response(responses.Dequeue()));
            },
            (time, _) =>
            {
                delays.Add(time);
                return Task.CompletedTask;
            });
        var items = await Collect(stream);
        Check(string.Join(",", items.Select(item => item.EventSeq)) == "1,2,3", "Reconnect did not deliver each event once in order.");
        Check(afters.Count == 2 && afters[0] is null && afters[1] == 1UL, "The reconnect did not resume after the last event_seq.");
        Check(delays.Count == 1 && delays[0] == TimeSpan.FromMilliseconds(250), "The first reconnect wait was not 250 ms.");
    }

    /// {
    ///   責務: [ReconnectLimit: 進展なしの切断が上限を超えたら失敗にすることを確かめる]
    ///   処理: [1: 常に接続例外を出す購読(上限2)を作る, 2: 試行が3回、待ちが2回、例外がHTTP例外であることを確かめる]
    ///   引数: []
    ///   戻り値: []
    /// }
    public static async Task ReconnectLimit()
    {
        var attempts = 0;
        var delays = new List<TimeSpan>();
        var stream = new SessionEventStream(
            (_, _) =>
            {
                attempts++;
                throw new HttpRequestException("refused");
            },
            (time, _) =>
            {
                delays.Add(time);
                return Task.CompletedTask;
            },
            maxReconnects: 2);
        var failed = false;
        try { await Collect(stream); }
        catch (HttpRequestException) { failed = true; }
        Check(failed, "The reconnect limit did not fail.");
        Check(attempts == 3, $"Expected 3 attempts, got {attempts}.");
        Check(delays.Count == 2 && delays[1] == TimeSpan.FromMilliseconds(500), "The backoff did not double.");
    }

    /// {
    ///   責務: [NoRetryOnClientError: 404のような再試行しない失敗は1回で投げることを確かめる]
    ///   処理: [1: 404を返す購読を作る, 2: 試行が1回で CoreApiException(404) になることを確かめる]
    ///   引数: []
    ///   戻り値: []
    /// }
    public static async Task NoRetryOnClientError()
    {
        var attempts = 0;
        var stream = new SessionEventStream((_, _) =>
        {
            attempts++;
            throw new CoreApiException(HttpStatusCode.NotFound);
        }, (_, _) => Task.CompletedTask);
        var error = await Throws<CoreApiException>(() => Collect(stream));
        Check(error.StatusCode == HttpStatusCode.NotFound && attempts == 1, "A 404 was retried.");
    }

    /// {
    ///   責務: [RetryServiceUnavailable: 503の一時的な失敗は再試行して読めることを確かめる]
    ///   処理: [1: 1回目を503、2回目を終端イベントにする, 2: 2回の試行と1件の結果を確かめる]
    ///   引数: []
    ///   戻り値: []
    /// }
    public static async Task RetryServiceUnavailable()
    {
        var attempts = 0;
        var stream = new SessionEventStream((_, _) =>
        {
            attempts++;
            if (attempts == 1) throw new CoreApiException(HttpStatusCode.ServiceUnavailable);
            return Task.FromResult(Response(StateEvent(1, "finished")));
        }, (_, _) => Task.CompletedTask);
        var items = await Collect(stream);
        Check(attempts == 2 && items.Count == 1 && items[0].Snapshot.IsTerminal, "A 503 was not retried once.");
    }
}
