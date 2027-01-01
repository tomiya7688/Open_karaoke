# #107 Core所有の KaraokeSession 設計

> 状態: 107.1（純粋な状態機械）と107.2（認証付きtransport API、デバイス無し）を実装。107.3（Controller合成、fakeのみ）を実装。107.4（提示timestamp→`clock_quality`、合成のみ）を実装。107.6（`LiveScorer`によるリアルタイム音程・採点の接続、歌唱セッションへの接続はmock マイクで検証。実マイク・Windowsは未確認）を実装。107.5・107.7は**未実装**。数値・実機品質の主張はしない。
> 参照のみ: [karaoke_session_design.md](../karaoke_session_design.md)（上位設計。本書は内容を再掲せず、差異は下記「上位設計との差」に記す）。

## 目的と責務の分け方
再生・マイク・採点・クロックを横断する「1つの歌唱セッション」の**状態とコマンド順序の正本**をCoreに置く。
本スライスはデバイス・スレッド・HTTPを持たない純粋型だけを作る。理由: 状態遷移・冪等性・epoch排除は音声デバイス無しで決定的にテストでき、後続スライス（worker組成、transport）が同じ契約に乗れるため。

継承は使わず、後続のworker群は本型を**保持・委譲**する。`AudioIo`/`ClockSession`/`Mixer`/`WavFeeder` には触らない。

## 受入条件（Issue #107 を番号化。実装後に1件ずつ照合）
| # | 条件 | 107.1での扱い |
|---|---|---|
| AC1 | UIなしで 保存曲→再生状態→提示timestamp→停止 の一連が成立 | 実装（状態機械＋presented報告。保存曲の実体検証は107.3） |
| AC2 | preparing→ready→playing↔paused→finished/failed/interrupted の遷移と不正遷移の拒否 | 実装（全状態×全コマンド表をテスト） |
| AC3 | play/pause/seek/stop の冪等性と重複操作拒否 | 実装（no-op、`command_id`再送、同IDで別内容は拒否、履歴128件上限） |
| AC4 | `expected_revision` による競合拒否 | 実装（Stopのみ免除） |
| AC5 | epoch不一致の観測（進行位置・加点・割込み）を除外し件数を残す | 実装 |
| AC6 | 位置は**提示済み**timestampのみ。送信済みframe数から推測しない | 実装（frame数を受け取るAPIを作らない。後退を拒否） |
| AC7 | 機器抜去・stream errorは明示的に`interrupted`。自動復旧・自動再生をしない | 実装（状態機械側）。実デバイス検出は107.3 |
| AC8 | 再起動で旧Sessionを復活させない。旧instanceのコマンド/イベントを拒否 | 実装（`core_instance_id`照合、永続化しない） |
| AC9 | 2セッションの競合を処理（device lease相当は1つだけ） | 実装（registryが非終端セッション1つのみ許可）。実device leaseは107.3 |
| AC10 | practice/whole-songを区別。シーク後の重複加点禁止 | 実装（`ScoreEligibility`、加点区間の重複除去ledger） |
| AC11 | 状態イベントは上限付き。遅い購読者はgapを検知しsnapshotで復旧 | 実装（`SessionEventLog`）。SSE配線は107.2で実装 |
| AC12 | audio callbackはlock/alloc/network/Python無し | 本スライスはcallbackに接続しない（型に音声デバイス依存なし、`unsafe`禁止） |
| AC13 | APIは#41のversioningに従う | 追加のみ（`pub mod karaoke_session`）。既存公開APIは不変。URLは未確定のまま |
| AC14 | GUI/scoreに届くtimestamp/scoreにsource/quality情報 | 107.1: `PositionSource::Presented`と`ScoreEligibility`。107.4: snapshotの`clock_quality`を追加（実装、合成のみ） |

## 実装スライス
| # | 内容 | 依存 | 状態 |
|---|---|---|---|
| 107.1 | 純粋な状態機械・registry・イベントログ・加点ledger（`core/src/karaoke_session.rs`） | - | **実装** |
| 107.2 | 認証付きtransport API（状態取得・play/pause/seek/stop・上限付きSSE）を状態機械へ配線。デバイス無し（`core/src/karaoke_session_api.rs`） | 107.1 | **実装** |
| 107.3 | `KaraokeSessionController`: 曲の読取(`SongSource`)、device lease(`DeviceLeaseProvider`)、準備(preparing→ready)、stream error→`interrupt`、復旧。抽象とfakeでの合成のみ(`core/src/karaoke_controller.rs`)。実SongLibrary配線・実device lease・CPAL/worker組成は**後続**(下記) | #12 #13 | **合成を実装** |
| 107.3b | 実接続スライス: 実`SongLibrary`の検証(`LibrarySongSource`)、既定出力デバイスの排他貸出(`AudioDeviceLeaseProvider`)、状態→再生制御の橋渡しと定期駆動、`POST /karaoke-sessions`、本番組み立て(`core/src/karaoke_runtime.rs`)。マイク採点・出力デバイス選択は含めない | 107.3 | **実装(mock出力のみで検証)** |
| 107.4 | output presentation timestamp（`ClockSession`のanchor/遅延品質）をpresented報告へ接続、`clock_quality` | #40 | **実装（合成のみ）** |
| 107.5 | C# client契約（`CoreApiClient`の`GET karaoke-sessions/current`・`OpenSessionEventsAsync`・コマンド送信と、`PlaybackFollower`のSSE購読`SessionEventStream`・gap再同期・429/切断時のポーリングフォールバック・古いrevision/epochの破棄。テスト: `gui/OpenKaraoke.Client.Tests/PlaybackFollowerTests.cs`, `SessionEventStreamTests.cs`）を実装済み（mock Coreのみ）。SSE上限・購読数の実機実測は未 | #41 #36 | **実装済み（実機実測は未）** |
| 107.6 | リアルタイム音程・採点の接続（credit ledgerを利用）。`LiveScorer`（`core/src/live_scoring.rs`）が、mic PCM→YIN→整数sampleの時刻写像（旧epochは除外・曲開始前はPreRoll）→採点timeline（同じslotは最新優先で1結果）→加点台帳`CreditSink`（`RegistryCredit`）を束ねる。結果は資格で`Finality`を分け、練習・格下げ（seek等）は`provisional`、遅延品質が分かる連続の通しだけ`final`。採点へ取り込んだframeに遅延`Unknown`が1つでもある場合と、取り込みが0件の場合も`provisional`。デバイス無し・合成正弦波のみ（`core/tests/live_scoring.rs`）。音声callbackからは呼ばず、bounded ringを読むworkerが呼ぶ前提。`LiveScorer::pump`が`MicrophoneSource`（実体は`AudioIo`の`read_microphone_timestamped`）を上限付きで読み、採点・加点まで進める。加点は`HostCredit`（`KaraokeSessionHost::credit`経由）でController配下のセッションへ入り、中断後は拒否される。`LiveWorker`（`core/src/live_worker.rs`）がscorerを所有するthreadでtickごとに`pump`し、時計・出所の差し替え（`rebind`、seek/復旧後はepochを進めた時計）と結果取得（`finish`）はchannelの指示で行うため、時計の共有lockは持たない。失敗しても読んだ分の集計と推定器の時系列は欠かさず（`pump_into`）、直近の失敗は`WorkerStats.last_error`へ残して成功で消し、`finish`の前にringの残りを1 tick分取り込み、dropで停止・join（実マイク・CPALは未接続、fake源のみ）。**歌唱セッションへの接続**（`core/src/karaoke_live.rs`、テスト`core/tests/karaoke_live.rs`）: `KaraokeSessionController::with_live_scoring`で`LiveScoringProvider`（実装`WorkerLiveProvider`: マイク・推定器・時計をclosureで注入）を有効にすると、`prepare`（ready）で`LiveWorker`を起動し、各`pump`で`transport_epoch`が変わった再生中に新しい時計へ`rebind`（旧epochのframeは`stale_epoch_dropped`、曲開始前は`pre_roll`で採点・加点しない）、最新の音程frameを`KaraokeSessionHost::live_score`へ載せる。貸出の返却（stop・曲末・中断のどの経路でも）で`finish`し、その時点の`score_eligibility`と取り込んだframeの遅延品質で`final`/`provisional`を付ける。マイクを開けない・初期化に失敗した時はセッションを壊さず採点なし（`live_score.status=unavailable`、`eligible=false`、`reason=microphone_unavailable`）で再生を続ける。切替失敗は`scoring_rebind_failed`、worker停止は`scoring_worker_stopped`。`GET /karaoke-sessions/{id}`は既存のsnapshotへ`live_score`を**追加のみ**（採点未接続ならキー無し）。新しいendpointは無い。本番への配線（実マイク・capture anchor）は未接続 | #14 | **実装（mock マイクで検証。実マイクは未確認）** |
| 107.7 | GUI接続・hotplug復旧UI・実機ゲート | #16 #40 #19 | 未 |

## 107.1 データ契約
場所: `core/src/karaoke_session.rs`、テスト: `core/tests/karaoke_session.rs`。

- 時間はすべて48kHz整数sample（曲タイムライン）。`duration_samples >= 1`。
- `KaraokeState`: `preparing | ready | playing | paused | interrupted | finished | stopped | failed`。終端は `finished/stopped/failed`。
- `KaraokeSession`（1セッションの状態）。所有者はregistryのみ。生成: `create`、破棄: 終端後に次の`create`で置換。並行アクセスはControllerの単一ループが直列化する前提（内部ロックは持たない）。
- `state_revision`: 状態遷移・シークのたびに+1。進行位置の更新や加点では増やさない。
- `transport_epoch`: 再生に影響する遷移（play/pause/seek/stop/interrupt/recover/finish/fail）ごとに+1。`preparing→ready`では増やさない（初期値1）。
- `CommandEnvelope { core_instance_id, session_id, command_id, expected_revision, command }`。
- 結果は `CommandOutcome { disposition: applied | no_op | replayed, snapshot }`。エラーは `KaraokeError`（`code()`で`not_ready` `terminal` `device_unavailable` `stale_revision` `stale_instance` `stale_epoch` `out_of_range` `command_id_conflict` `session_not_found` `session_busy` `not_playing` `position_regressed` `invalid_range` `ledger_full`）。エラーは状態を変えない。成功のみ`command_id`履歴に記録する。
- `Snapshot`: `session_id, core_instance_id, song_id, state, state_revision, transport_epoch, position_song_sample, position_source(none|committed|presented), duration_samples, scoring_mode, score_eligibility, error_code, stale_rejections`。
  - 107.6追加（`GET /karaoke-sessions/{id}`の応答とSSEの`live_score`イベント。`current`には載せない。追加のみ）: `live_score{status(unavailable|active|finished), eligible, reason, latest_frame{outcome(accepted|pre_roll|stale_epoch_dropped|outside_timeline), f0_hz, target_midi_note, cent_error, latency, fresh_samples}, result{finality(final|provisional), result}}`。`live_score`は採点が接続されたセッションだけに付く。

### 遷移表（AC2）
| 現状態 | play | pause | seek(s) | stop |
|---|---|---|---|---|
| preparing | `not_ready` | `not_ready` | `not_ready` | stopped（取消） |
| ready | playing | no-op | 位置更新（同位置はno-op） | stopped |
| playing | no-op | paused | 位置更新・新epoch（常にapplied） | stopped |
| paused | playing（新epoch） | no-op | 位置更新（同位置はno-op） | stopped |
| interrupted | `device_unavailable` | `device_unavailable` | `device_unavailable` | stopped |
| finished/stopped/failed | `terminal` | `terminal` | `terminal` | no-op（同じ終端snapshot） |

seekは `s < duration_samples` のみ（`out_of_range`）。内部イベント: `finish_preparing(ok|error)`、`report_presented(epoch, sample)`（playingのみ。`duration`到達で`finished`）、`interrupt(epoch)`（ready/playing/paused→interrupted、preparingはfailed）、`recover()`（interrupted→復旧前がreadyならready、それ以外はpaused。自動再生しない）、`fail(code)`。

### 冪等性と競合（AC3/AC4）
1. `command_id`が履歴にあり内容が同じ→前回の同じsnapshotを`replayed`で返す。内容が違う→`command_id_conflict`。
2. Stop以外は `expected_revision != state_revision` なら`stale_revision`（何も変えない）。Stopは「終端へ向かう安全な意図」のため、古いrevisionでも受理する（既に終端なら同じ終端snapshot）。
3. 履歴は128件の有界。枠外の古いIDの再送は、状態変更を伴う命令なら`expected_revision`が既に進んでいるため`stale_revision`、no-opなら再実行しても無害。したがって履歴の追い出しで二重適用は起きない。

### 加点とモード（AC10）
`ScoreEligibility`: `practice`（練習指定）、`whole_song`（連続）、`downgraded(seek|interrupted)`。whole-song指定は、再生開始後のseekまたは0以外へのseek、あるいは再生中/一時停止中のinterruptで練習扱いに格下げされ、戻らない。`credit(epoch, start, end)` はplayingかつepoch一致のとき、既に加点済みの区間を除いた**新規区間のみ**を返し台帳へ登録する（区間は結合、最大256区間、超過は`ledger_full`）。シークで戻って同じ区間を歌っても二重加点にならない。

### Registry（AC8/AC9）
`KaraokeSessionRegistry::new(core_instance_id)`。非終端セッションが存在する間の`create`は`session_busy`。終端なら置換。他のsession_idは`session_not_found`。永続化・復元はしないので、Core再起動後の新registryは旧セッションを知らない（旧instanceのコマンドは`stale_instance`）。

### イベントログ（AC11）
`SessionEvent { event_seq, core_instance_id, session_id, state_revision, transport_epoch, snapshot }` を遷移ごとに追加。容量64、超過は古い方から捨てる。`events_after(seq)` は連続して取れれば`events`、取りこぼしがあれば`gap{oldest_event_seq}`（クライアントはsnapshotで復旧）。

## 107.2 transport API（実装済み）
場所: `core/src/karaoke_session_api.rs`、テスト: `core/tests/karaoke_session_api.rs`。既存の公開APIは変えず追加のみ（`pub mod karaoke_session_api`、`AppState::karaoke_host()` / `with_core_instance_id()`、`KaraokeSession::last_event_seq()`、`KaraokeSessionRegistry::current_snapshot()`、`SessionEvent`にSerialize）。認証・Origin・版検査は既存の層（実行ファイルでは`CoreSession`）が担い、本ルートは他の保護対象ルートと同じ`route_layer`の内側に置く。

| Method | Path | 内容 |
|---|---|---|
| GET | `/karaoke-sessions/current` | 現行セッションのsnapshot。無ければ404 `session_not_found` |
| GET | `/karaoke-sessions/{id}` | 指定セッションのsnapshot（未知は404） |
| POST | `/karaoke-sessions/{id}/commands` | 本文 `{core_instance_id, command_id, expected_revision, command:{type:play\|pause\|seek\|stop, song_sample?}}`。成功は `{disposition, snapshot}`。`expected_revision`はStopのみ省略可 |
| GET | `/karaoke-sessions/{id}/events[?after=N]` | SSE。`Last-Event-ID`でも再開位置を指定可。両方ある時の順序は「SSEの再開位置の優先順位」 |

- 失敗は `{"error","code"}`。`code`は`KaraokeError::code()`。HTTP: 未知session=404、`out_of_range`等の値不正=422、状態競合（stale_revision/stale_instance/command_id_conflict/not_ready/terminal/device_unavailable/session_busy）=409。未知フィールド・未知のtype・seekの`song_sample`欠落は4xx。失敗は状態を変えない。
- クライアントは**セッション作成・準備完了・提示位置・採点区間・中断を報告できない**（routeを作らない）。これらは将来のControllerが`KaraokeSessionHost`経由で行い、位置は提示済みtimestampだけ（AC6）。host経由の変更は同じlock内でイベントを配信し、配信漏れ・順序入替えを防ぐ。
- SSE: `after`なしは最初にevent名`snapshot`（現在状態と最新`event_seq`）、`after`ありは続きの`state`イベント、ログから落ちていれば`gap`（`oldest_event_seq`と現在snapshot）を送る。`after`（`Last-Event-ID`含む）が最新の`event_seq`より先の場合も、状態がずれているとみなして`gap`を送る。以降は`state`をliveで送る。各eventの`id`は`event_seq`。終端状態のeventを送ったら、下記の採点値を送り終えてから閉じる。購読開始と過去分の取得は同じlockで行い取りこぼさない。遅い購読者（liveの容量64を超過）は静かに落とさずストリームを閉じ、クライアントは再接続して`snapshot`/`gap`で復旧する。
- SSEの採点更新: 採点が接続されたセッションは、現在値と変化をevent名`live_score`（本文`{session_id, live_score}`、`live_score`は`GET`と同じ形）で流す。`id`は付けず、`event_seq`と再開位置を変えない。最新値だけを保持して途中の値はまとめ、同じ値は再送しない（件数64のイベントログには入れない）。終端状態を送った後は、`status`が`active`でなくなった値を送って閉じる。確定しなければ5秒で閉じて購読枠を返す。
- SSEの同時購読は全セッション合計8本（超過は429 `too_many_subscriptions`）。8は暫定で、実測は107.5。Core停止中（`begin_shutdown`後）のコマンド・購読は503。
- 世代: 実行ファイルは`CoreSession`のinstance_idを`with_core_instance_id`で渡す。再起動後の新しいhostは旧セッションを知らず、旧世代宛のコマンドは`stale_instance`（AC8）。

### SSEの再開位置の優先順位

方針は「`Last-Event-ID`を優先し、無い時だけ`?after=`を使う」です。`events`はこの順序で実装済みです。

| 指定 | 現在の実装（`events`） | 方針 |
|---|---|---|
| `?after=`だけ | `?after=`から再開 | 同じ |
| `Last-Event-ID`だけ | ヘッダーから再開（数値でなければ400 `invalid_last_event_id`） | 同じ |
| 両方 | ヘッダーから再開（数値でなければ400。`?after=`は読まない） | ヘッダーから再開（数値でなければ400） |
| どちらも無し | 現在の`snapshot`から | 同じ |

理由は次のとおりです。

- 慣習: SSE（WHATWG HTML）の`EventSource`は、最後に受け取った`id`を再接続時の`Last-Event-ID`ヘッダーで送ります。URLのクエリは初回の開始位置、ヘッダーは最新の受信位置という役割になります。
- 再接続時の挙動: `EventSource`は同じURLへ再接続するため、初回に付けた`?after=N`が古いまま残ります。`?after=`を優先すると、受信済みの`state`を送り直すか、ログから落ちていれば不要な`gap`になります。ヘッダーを優先すれば最新の位置から続きます。`id`を1件も受けていなければヘッダーは無く、`?after=`が使われます。
- 既存の実装: サーバーは両方を読めます（`core/src/karaoke_session_api.rs`の`events`）。C# client（`CoreApiClient.OpenSessionEventsAsync`）は`Last-Event-ID`だけを送るため、順序の違いの影響を受けません。テストT7は片方ずつの確認です。両方を指定した場合は`both_resume_positions_prefer_last_event_id`で固定しています。

#### 変更内容（実装済み）

- `events`の判定順を、`Last-Event-ID`、`?after=`の順に入れ替えました。
- `Last-Event-ID`が有る時は`?after=`を解析しません（`?after=abc`でも400にしない）。`?after=`は`Last-Event-ID`が無い時だけ読み、不正値は400 `invalid_after`です。
- 宣言コメントと、両方を指定した場合（値が異なる場合と、ヘッダーが不正な場合、`?after=`が不正な場合）のテストを追加しました（`both_resume_positions_prefer_last_event_id`、`a_valid_last_event_id_ignores_an_unreadable_after`）。

### 107.2 受入条件の照合（テスト名 = `core/tests/karaoke_session_api.rs`）
| # | 条件 | テスト |
|---|---|---|
| T1 | 状態取得（current/id/未知） | `t1_snapshot_and_current_are_readable` |
| T2 | play/pause/seek/stopが状態機械に届く（AC1/AC2） | `t2_play_pause_seek_stop_reach_the_state_machine` |
| T3 | 冪等・競合・Stop免除（AC3/AC4） | `t3_idempotency_and_revision_conflicts_are_rejected` |
| T4 | 不正要求の拒否と状態不変 | `t4_invalid_requests_are_rejected_without_changing_state` |
| T5 | 位置は提示済みのみ（AC6） | `t5_position_comes_only_from_the_presented_report` |
| T6 | SSE snapshot→遷移→終端で閉じる（AC11） | `t6_sse_streams_snapshot_then_transitions_and_closes_on_terminal` |
| T7 | 再接続・gap（AC11） | `t7_reconnect_resumes_or_reports_a_gap` |
| T8 | 購読の上限と回復 | `t8_sse_subscriptions_are_bounded_and_recover` |
| T9 | 遅い購読者はclose→再取得 | `t9_slow_subscriber_is_closed_and_can_resync` |
| T10 | 旧世代を復活させない（AC8） | `t10_a_new_core_generation_does_not_know_the_old_session` |
| T11 | 停止中は503 | `t11_commands_and_subscriptions_are_refused_while_shutting_down` |
| T12 | 採点更新の順序とGETとの一致 | `t12_score_updates_are_streamed_in_order_and_match_get` |
| T13 | 作成→再生→停止の後に確定採点が届いて閉じる | `t13_final_score_follows_the_stopped_state_before_the_stream_closes` |
| T14 | 終端後の確定待ちは期限で閉じる | `t14_a_terminal_stream_does_not_wait_forever_for_the_final_score` |
| T15 | 最新より先の`after`は`gap`で再同期する（AC11） | `t15_a_future_resume_position_is_reported_as_a_gap` |

## 107.3 Controller（合成のみ・実装済み）
場所: `core/src/karaoke_controller.rs`、テスト: `core/tests/karaoke_controller.rs`。既存公開APIは変えず追加のみ(`pub mod karaoke_controller`、`KaraokeSessionHost::recover`)。デバイスは開かない。

- `SongSource::open(song_id) -> PreparedSong{duration_samples}`、`DeviceLeaseProvider::acquire(session_id) -> Box<dyn DeviceLease>`(dropで返却)。実装は後続スライスで SongLibrary / CPAL に差し替える。
- `select_song`: 曲を読めなければセッションを作らない(`song_unavailable`)。読めれば host に preparing を作る。非終端が残れば `session_busy`。
- `prepare`: 貸出に成功すれば ready、失敗は failed(`device_unavailable`)。preparing中に取消(stop)されていれば貸出を保持しない。`start` は両者の連続。
- `stream_error(origin, code)`: host の `interrupt` を呼び貸出を返す。自動復旧・自動再生しない。`recover(session_id)`: 貸出を取り直せた時だけ host の `recover`(ready/paused へ。失敗は interrupted のまま)。
- `reconcile()`: セッションが ready/playing/paused でなければ貸出を返す(クライアントのstop後など。`select_song`/`stream_error` は内部で呼ぶ)。貸出は同時に1つ。
- 再起動: 新しい host(新instance)と空の貸出で始まり、旧Sessionは復活せず、旧instance宛は `stale_instance`。

| # | 条件 | テスト(`core/tests/karaoke_controller.rs`) |
|---|---|---|
| T1 | 選曲→準備→ready→play(AC1/AC2) | `t1_select_prepare_reaches_ready_and_can_play` |
| T2 | 読めない曲はセッションを作らない | `t2_unreadable_song_creates_no_session` |
| T3 | 貸出競合でfailed(AC9) | `t3_second_session_fails_when_the_device_is_leased` |
| T4 | 2セッション目はbusy、終端後は可(AC9) | `t4_second_selection_is_busy_until_the_first_ends` |
| T5 | 準備中の取消で貸出を保持しない | `t5_cancelled_preparation_does_not_keep_the_lease` |
| T6 | stream errorでinterrupted・返却・自動復旧なし(AC7) | `t6_stream_error_interrupts_and_releases_without_auto_recovery` |
| T7 | 復旧は貸出を取れた時だけ・自動再生なし(AC7) | `t7_recover_requires_the_lease_and_never_autoplays` |
| T8 | 中断中以外の復旧は拒否 | `t8_recover_is_refused_unless_interrupted` |
| T9 | 再起動で旧Sessionを復活させない(AC8) | `t9_restart_does_not_resurrect_the_old_session` |
| T10 | stop後のreconcileで返却 | `t10_reconcile_releases_the_lease_after_a_client_stop` |

後続(未実装): MusicDecode/CaptureDispatcher/PlaybackMix worker 組成、CPAL stream error の実機での検出確認。実機品質は未測定。実 SongLibrary 検証・実 device lease・定期駆動は107.3bで実装した。

## 107.3b 実接続（実装済み・mock出力のみで検証）
場所: `core/src/karaoke_runtime.rs`(新規)、`karaoke_controller.rs`、`karaoke_session_api.rs`、`lib.rs`、`main.rs`、`song_library/mod.rs`。テスト: `core/tests/karaoke_runtime.rs`(R1-R10)、`core/tests/karaoke_session_api.rs`(R-API1-5)。

範囲(決定済み): 出力は**既定デバイスのみ**(選択UIは#110)。マイクは開いても読まず、**採点・capture anchorは配線しない**(実機ゲートまで。下記「未確定」のとおり)。GUI(C#)は対象外。

- 追加API: `POST /karaoke-sessions`、本文`{"song_id": <UUID>}`(未知の項目は422)。Controllerの`start`(select_song→prepare)を別threadで実行し、成功は**201**とsnapshot(ready)。デバイスを借りられない時は201でsnapshotが`failed`(`error_code=device_unavailable`)。曲が読めない・伴奏が不正は404(`song_unavailable`)、非終端のセッションが残っていれば409(`session_busy`)、Controller未設定は503(`karaoke_unavailable`)。認証・Origin・API版の検査は既存と同じ層(`api_guard`と実行ファイルの`CoreSession`)。採点モードは全曲採点で固定。
- `LibrarySongSource`: `SongLibrary::accompaniment`(公開済みbundleの検証・リンク拒否・通常ファイル確認)で伴奏を解決し、WAVヘッダ(48kHz stereo float32)と曲長がメタデータと一致することを確認する。不一致・欠落はセッションを作る前に拒否する。
- `AudioDeviceLeaseProvider`: `busy`フラグで同時1セッションに限る(占有中は`device_busy`→準備が`failed`)。`PlaybackDeviceOpener`で出力を開く。本番の`CpalOutputOpener`は、CPALの`Stream`が`Send`でないため**専用threadがstreamを所有**し、play/pauseを要求channelで受ける(dropで解放・join)。Windows以外(`virtual-audio`なし)ではopenが診断付きで失敗し、準備は`failed`になる。
- 再生制御の橋渡し(`DeviceLease::sync_playback`): セッションsnapshotから毎回導く。`playing`で`transport_epoch`が変わった時(再生開始・seek・再開)に、旧`WavFeeder`を止め、`AudioIo`のclock世代を1進めて旧PCMを捨てさせ、`WavFeeder::start_at`でsnapshotの位置から新世代のPCMを送り直してから`play`する。`ready`/`paused`は`halt`(feeder停止+stream pause)。再開は常にセッションが持つ位置からで、pause時に未報告だった最大1周期分(既定20ms)が再送される。
- 提示位置: 現clock世代の`playback_timestamp`の`song_sample + 1`を`report_presented`で報告する(曲末で曲長に一致してfinishedになる)。可聴遅延の補正はせず`clock_quality`は`unknown`のまま(実機未測定)。
- 異常: 出力stream errorフラグは`output_stream_error`、feederの読込失敗は`accompaniment_read_failed`、伴奏の欠落・形式不一致は`accompaniment_unavailable`、clock世代の更新失敗は`clock_epoch_rejected`で、いずれもControllerが`interrupt`して貸出を返す(自動復旧・自動再生なし)。
- 定期駆動: `KaraokeSessionController::pump`(状態の反映・異常検出・提示位置の報告・貸出の返却)を`KaraokePump`が20ms周期で呼ぶ(`main.rs`で起動、終了時に停止)。クライアントのstop・曲末・stream errorによる貸出返却もここで行う。
- 拡張点: `DeviceLease::sync_playback`(既定は何もしない。fakeは無変更)、`KaraokeSessionController::host`/`pump`、`AppState::with_karaoke_controller`(Controllerのhostを採用するので読取・コマンド・作成は同じ状態を見る。`with_core_instance_id`の後に呼ぶ)。

| # | 条件 | テスト |
|---|---|---|
| R1 | 作成→play→提示位置が進む→stop→貸出返却・次の作成が可 | `r1_create_play_advance_stop_returns_the_lease` |
| R2 | 曲末でfinished・貸出返却 | `r2_playing_to_the_end_finishes_and_returns_the_lease` |
| R3 | pauseで出力停止・位置固定、再開で進む | `r3_pause_halts_the_output_and_resume_continues` |
| R4 | seekでfeeder・clock世代を置き直す | `r4_seek_replaces_the_feeder_at_the_new_position` |
| R5 | 曲欠落はセッションを作らずデバイスも開かない | `r5_missing_song_creates_no_session_and_opens_no_device` |
| R6 | 伴奏の欠落・形式不正は作成前に拒否 | `r6_missing_or_invalid_accompaniment_is_rejected_before_a_session_exists` |
| R7 | デバイス占有でfailed(device_unavailable)、開放後は可 | `r7_a_leased_device_fails_the_second_session` |
| R8 | デバイスを開けないとfailed | `r8_unopenable_device_fails_the_session` |
| R9 | stream error→interrupted・返却、復旧しても自動再生なし | `r9_stream_error_interrupts_and_recovery_does_not_autoplay` |
| R10 | mockの出力先が伴奏を曲順・指定長で受け取り、seek・停止・再開の直後も旧PCM由来の無音を挟まず位置が一致する | `r10_sink_receives_the_accompaniment_in_order_across_seek_and_resume` |
| R-API1-5 | 作成201・二重作成409・不正本文422・未知曲404・未設定503・guard内 | `create_route_*`(`core/tests/karaoke_session_api.rs`) |

未確認: 実デバイス(WASAPI)での再生・音切れ・実機の提示timestamp、`CpalOutputOpener`の実機動作(Windows)、実マイクを開く副作用(`AudioDeviceStreams::open`は既定入力も開くが、開始も読取もしない)、長時間再生でのfeederの追従。テストの出力はmockで、`AudioIo::render_mock`でcallbackを模擬している。

## 107.6b 採点のオプトイン配線（fake マイクのみで検証）
場所: `core/src/karaoke_runtime.rs`、`main.rs`。テスト: `core/tests/capture_scoring.rs`。

- 既定は無効です。`OPEN_KARAOKE_LIVE_SCORING=1`の時だけ採点を接続します（未設定と`0`は無効、他の値は起動時に拒否します）。無効ならマイクを開きません。
- 時計: 準備完了時はanchor無しで、再生前の声は採点しません。再生開始・seek・再開でclock世代を進め、`bind_unknown_capture_anchor`で現在のcapture位置と曲位置を結びます。遅延は`Unknown`のため結果は常に`provisional`です。
- マイク: `MicrophoneOpener`と`CaptureMicrophone`（`MicrophoneSource`に世代切替を追加）で注入します。実マイク実装は無く、本番で有効化すると`live_score.status=unavailable`になります。
- 未確認: 実マイク、実機の遅延・精度。pause中に読んだsampleは、直前のanchorで採点slotへ入り得ます（加点は拒否されます。`karaoke_live`の既存挙動です）。

## 107.4 提示timestampとclock_quality（実装済み・合成のみ）
場所: `core/src/karaoke_session.rs`、テスト: `core/tests/karaoke_session_clock.rs`。既存公開APIは追加のみ（`ClockQuality`、`PresentedStreamSample`、`SessionSnapshot::clock_quality`、`KaraokeError::ClockRejected`、`report_presented_from_clock`（session/registry/host））。既存`report_presented`は品質`unknown`で動作不変。

- `PresentedStreamSample(u64)`: 出力が提示したstream sample。送信済み/書込済みframe数と型で区別する（AC6）。
- `report_presented_from_clock(epoch, &ClockSession, clock_epoch, presented)`: session epoch確認→Output anchorで曲sampleへ写す→既存の提示規則（playingのみ・後退/範囲外拒否・曲末でfinished）→位置と品質を更新。clockのepoch不一致は`stale_rejections`に計上し`clock_stale_epoch`、anchor無し・曲頭前は`clock_unavailable`（状態不変、0へclampしない）。
- `ClockQuality`: `LatencyCalibration`を1対1で写す（`unknown`/`estimated`/`measured{uncertainty_samples}`）。昇格しない。seekで確定した位置と提示前は`unknown`。revisionは増やさない（位置更新と同じ）。

| # | 条件 | テスト(`core/tests/karaoke_session_clock.rs`) |
|---|---|---|
| T1 | 未測定遅延は`unknown`（0遅延/測定済みにしない） | `t1_unknown_latency_is_reported_as_unknown_not_zero_or_measured` |
| T2 | estimated/measured(不確かさ)を昇格なしで保持 | `t2_estimated_and_measured_quality_are_preserved_without_promotion` |
| T3 | 位置は提示mapping由来で生stream数ではない(AC6) | `t3_position_follows_the_presented_mapping_not_the_raw_stream_count` |
| T4 | clock失敗は状態不変、古いclock epochは計上 | `t4_clock_failures_leave_state_unchanged_and_stale_clock_is_counted` |
| T5 | session規則(stale epoch/後退/範囲外/非playing)維持(AC5) | `t5_session_rules_still_apply_stale_epoch_regression_range_and_state` |
| T6 | seekで`unknown`に戻る、曲末到達で品質保持 | `t6_seek_resets_quality_and_reaching_the_end_keeps_it` |
| T7 | JSONに`clock_quality`(AC14) | `t7_plain_report_presented_has_unknown_quality_and_json_carries_the_field` |
| T8 | 他instance/sessionはclockを使う前に拒否(AC8) | `t8_registry_rejects_foreign_origin_before_using_the_clock` |

#133 session/clock epoch束縛（追加のみ）: `KaraokeSession::set_clock_epoch`/`clock_epoch`、registry/host`set_clock_epoch`、`KaraokeSessionController::bind_clock_epoch`/`recover_with_clock`。受理clock世代が設定済みなら`report_presented_from_clock`は不一致の`clock_epoch`を`stale_rejections`に計上して`clock_stale_epoch`で拒否（状態不変）。未設定は従来動作。seek/interrupt/recover時にclockを再anchorした呼び出し側が新世代を伝える責務は変わらず、伝え忘れは新世代も拒否する（fail closed）。テスト: `t9_seek_then_old_or_unbound_clock_epoch_is_rejected_until_rebound`、`t10_unbound_session_keeps_the_legacy_clock_only_check`、`t11_registry_set_clock_epoch_validates_origin_and_binds`、controller側`t11_recover_with_clock_binds_the_new_clock_epoch`。型による保証ではなく保持値による検証。

未確認: 実デバイスのpresentation timestamp供給、実測遅延・不確かさ、AudioIo/Controllerからの配線（後続、#40/#19の実機ゲート）。

## 上位設計(karaoke_session_design.md)との差
- 草案の`Stopped`を踏襲。`command_id`履歴は草案例どおり128。
- 草案は「Stop on terminalは同じsnapshot」。本書はさらにStopをrevision免除にした（理由は上記）。
- 草案のAPI表は#41のversioningに合わせて確定する。107.2のURLは暫定（`X-Open-Karaoke-Api-Version: 1`の下に追加のみ。変更時は#41の手順で版を上げる）。

## 未確定・検証方法
- 実デバイスのhotplug検出、可聴時刻の測定遅延: 107.3/107.4と#40/#19の実機ゲート。
- SSE上限・購読数: 107.5で測定して決める（イベントログ64・購読8は暫定）。
- Capture anchor（107.6の残り）: `LiveWorker`は`ClockDomain::Capture`のanchorが束縛済みの`ClockSession`を前提にするが、本番でそのanchorを作る経路はまだ無い。`AudioIo::counters()`は同時刻のhardware timestampではなく（`audio_clock.rs`の`observe_audio`の補足）、captureとoutputの時刻差は実デバイスの測定（#40/#19）でしか決められない。実機無しで「output位置＝capture位置」と仮定すると遅延を0と偽るため、実機ゲートまで本番へは配線しない（未測定は`LatencyCalibration::Unknown`のまま）。手順そのもの（クリックを出力して録音位置との差Dを測り、以後 `O(s)+D` でcapture anchorを決める）は、仮想デバイス（`virtual-audio` feature、`core/tests/virtual_audio.rs`）で、実callbackスレッド・実queue越しに「マイク→`LiveWorker`→YIN→採点→加点」まで通ることを確認済み。ただし遅延は仮想で、実機の遅延・精度の根拠にはならない。
- ring枯渇時の読み捨て: workerは採点できない間（pause・Ready）もringを読み続けて捨てる。ringが溢れるとcapture欠落（`input_overrun_frames`）でclock epochが無効化されるため、読み捨ては意図した動作で、バックオフは入れない。
