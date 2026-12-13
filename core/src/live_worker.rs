//! Issue #107 slice 107.6: the worker thread that drains the microphone ring into a [`LiveScorer`].
//! Device-free (the source is a trait). The audio callback never touches this module; the worker
//! is a normal thread that owns the scorer and receives control commands over a channel, so the
//! clock and the credit origin are replaced atomically with the scorer epoch (no shared lock).

#![allow(clippy::doc_markdown)] // JSON風宣言コメントがsnake_caseのフィールド名を含む

use std::{
    sync::{
        Arc, Mutex, PoisonError,
        mpsc::{self, RecvTimeoutError, SyncSender},
    },
    thread::{self, JoinHandle},
    time::Duration,
};

use crate::{
    audio_clock::ClockSession,
    karaoke_session::{EventOrigin, ScoreEligibility},
    karaoke_session_api::KaraokeSessionHost,
    live_scoring::{
        HostCredit, LiveResult, LiveScorer, LiveScoringError, MicrophoneSource, PumpReport,
        ScoredFrame,
    },
    scoring::{ScoringError, estimator::PitchEstimator},
};

/// {
///   責務: [`WorkerConfig`: workerの読取間隔と1回の上限。無制限に読まない]
///   フィールド: [tick: 次のpumpまでの待ち時間, chunk: 1回に読む件数, max_samples_per_tick: 1 tickの読取上限]
/// }
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct WorkerConfig {
    pub tick: Duration,
    pub chunk: usize,
    pub max_samples_per_tick: usize,
}

impl Default for WorkerConfig {
    /// {
    ///   責務: [default: 10 ms間隔・512件・48000件上限の既定値]
    ///   処理: [1: 固定の既定値を返す]
    ///   引数: []
    ///   戻り値: [`Self`]
    /// }
    fn default() -> Self {
        Self {
            tick: Duration::from_millis(10),
            chunk: 512,
            max_samples_per_tick: 48_000,
        }
    }
}

/// {
///   責務: [`WorkerError`: workerへの指示の失敗。停止済みと採点側の拒否を区別する]
///   フィールド: [Stopped: workerが停止済みで指示が届かない, Scoring: 採点側がepochを拒否した]
/// }
#[derive(Clone, Debug, Eq, PartialEq)]
pub enum WorkerError {
    Stopped,
    Scoring(ScoringError),
}

/// {
///   責務: [`Command`: control threadからworkerへの指示]
///   フィールド: [Rebind: 時計・出所・採点epochを差し替える, Finish: 資格に応じた結果を返す]
/// }
enum Command {
    Rebind {
        clock: Box<ClockSession>,
        origin: EventOrigin,
        reply: SyncSender<Result<(), ScoringError>>,
    },
    Finish {
        eligibility: ScoreEligibility,
        reply: SyncSender<LiveResult>,
    },
}

/// {
///   責務: [`WorkerStats`: workerの累計と直近の失敗。精度は主張しない]
///   フィールド: [report: 累計のpump結果, last_error: 直近の失敗(rebindで消える), latest_frame: 直近に完成したframe(表示用)]
/// }
#[derive(Clone, Debug, Default, PartialEq)]
pub struct WorkerStats {
    pub report: PumpReport,
    pub last_error: Option<LiveScoringError>,
    pub latest_frame: Option<ScoredFrame>,
}

/// {
///   責務: [`LiveWorker`: 採点workerのハンドル。dropで停止してjoinする]
///   フィールド: [commands: 指示channel(drop時に閉じて停止), stats: 共有の統計, handle: thread]
/// }
pub struct LiveWorker {
    commands: Option<SyncSender<Command>>,
    stats: Arc<Mutex<WorkerStats>>,
    handle: Option<JoinHandle<()>>,
}

impl LiveWorker {
    /// {
    ///   責務: [spawn: 採点workerを起動する]
    ///   処理: [1: threadへscorer・源・host・時計・出所を移す, 2: tickごとにcommandを処理しpumpする]
    ///   引数: [scorer, source: mic源, host: 加点先, clock: 現epochの時計, origin: 加点の出所, config]
    ///   戻り値: [`std::io::Result<Self>`: thread生成に失敗したらErr]
    ///   副作用: [threadを1つ作る。音声callbackでは呼ばない]
    /// }
    ///
    /// # Errors
    /// Returns the OS error when the thread cannot be created.
    pub fn spawn<E, S>(
        scorer: LiveScorer<E>,
        source: Arc<S>,
        host: KaraokeSessionHost,
        clock: ClockSession,
        origin: EventOrigin,
        config: WorkerConfig,
    ) -> std::io::Result<Self>
    where
        E: PitchEstimator + Send + 'static,
        S: MicrophoneSource + Send + Sync + 'static,
    {
        let (commands, inbox) = mpsc::sync_channel::<Command>(8);
        let stats = Arc::new(Mutex::new(WorkerStats::default()));
        let shared = Arc::clone(&stats);
        let handle = thread::Builder::new()
            .name("live-scorer".to_owned())
            .spawn(move || {
                let mut scorer = scorer;
                let (mut clock, mut origin) = (clock, origin);
                loop {
                    match inbox.recv_timeout(config.tick) {
                        Ok(Command::Rebind {
                            clock: next,
                            origin: next_origin,
                            reply,
                        }) => {
                            let result = scorer.begin_epoch(next.epoch());
                            if result.is_ok() {
                                clock = *next;
                                origin = next_origin;
                                lock(&shared).last_error = None;
                            }
                            let _ = reply.send(result);
                        }
                        Ok(Command::Finish { eligibility, reply }) => {
                            // 結果を返す前に、ringに残った分を1 tick分だけ取り込む。
                            tick(&mut scorer, &source, &clock, origin, &host, config, &shared);
                            let _ = reply.send(scorer.finish(eligibility));
                        }
                        Err(RecvTimeoutError::Timeout) => {
                            tick(&mut scorer, &source, &clock, origin, &host, config, &shared);
                        }
                        Err(RecvTimeoutError::Disconnected) => break,
                    }
                }
            })?;
        Ok(Self {
            commands: Some(commands),
            stats,
            handle: Some(handle),
        })
    }

    /// {
    ///   責務: [rebind: seek・復旧後の新しい時計と出所へ切り替え、scorerのepochも進める]
    ///   処理: [1: Rebindを送る, 2: workerの応答を待つ]
    ///   引数: [clock: 再anchor済みの時計, origin: 新しい出所]
    ///   戻り値: [`Result<(), WorkerError>`: 失敗時、時計と出所は旧いまま]
    ///   エラー: [`Stopped`: worker停止済み, `Scoring`: 採点側のepoch拒否]
    ///   補足: [拒否されても推定器のbufferは捨てられる(旧epochのPCMは使わない)]
    /// }
    ///
    /// # Errors
    /// Returns `Stopped` for a dead worker or the scoring session rejection.
    pub fn rebind(&self, clock: ClockSession, origin: EventOrigin) -> Result<(), WorkerError> {
        let (reply, answer) = mpsc::sync_channel(1);
        let sent = self.commands.as_ref().is_some_and(|commands| {
            commands
                .send(Command::Rebind {
                    clock: Box::new(clock),
                    origin,
                    reply,
                })
                .is_ok()
        });
        if !sent {
            return Err(WorkerError::Stopped);
        }
        answer
            .recv()
            .map_err(|_| WorkerError::Stopped)?
            .map_err(WorkerError::Scoring)
    }

    /// {
    ///   責務: [finish: 現時点の結果を確定/暫定付きで返す]
    ///   処理: [1: Finishを送る, 2: 応答を待つ]
    ///   引数: [eligibility]
    ///   戻り値: [`Option<LiveResult>`: worker停止済みならNone]
    /// }
    #[must_use]
    pub fn finish(&self, eligibility: ScoreEligibility) -> Option<LiveResult> {
        let (reply, answer) = mpsc::sync_channel(1);
        self.commands
            .as_ref()?
            .send(Command::Finish { eligibility, reply })
            .ok()?;
        answer.recv().ok()
    }

    /// {
    ///   責務: [stats: 累計と直近の失敗を複製して返す]
    ///   処理: [1: lockして複製する]
    ///   引数: []
    ///   戻り値: [`WorkerStats`]
    /// }
    #[must_use]
    pub fn stats(&self) -> WorkerStats {
        lock(&self.stats).clone()
    }

    /// {
    ///   責務: [is_running: threadが生きているか]
    ///   処理: [1: join handleが終了済みか確認する]
    ///   引数: []
    ///   戻り値: [`bool`]
    /// }
    #[must_use]
    pub fn is_running(&self) -> bool {
        self.handle.as_ref().is_some_and(|h| !h.is_finished())
    }
}

impl Drop for LiveWorker {
    /// {
    ///   責務: [drop: channelを閉じてworkerを停止しjoinする]
    ///   処理: [1: senderを捨てる, 2: threadをjoinする(panicは握りつぶさず無視)]
    ///   引数: []
    ///   戻り値: []
    /// }
    fn drop(&mut self) {
        self.commands = None;
        if let Some(handle) = self.handle.take() {
            let _ = handle.join();
        }
    }
}

/// {
///   責務: [tick: 1回のpumpを実行し、読んだ分は失敗しても統計へ残す。成功したら直近の失敗を消す]
///   処理: [1: `pump_into`で集計, 2: 失敗なら`last_error`へ, 成功で読めていれば消す]
///   引数: [scorer, source, clock, origin, host, config, shared: 統計]
/// }
fn tick<E: PitchEstimator, S: MicrophoneSource>(
    scorer: &mut LiveScorer<E>,
    source: &Arc<S>,
    clock: &ClockSession,
    origin: EventOrigin,
    host: &KaraokeSessionHost,
    config: WorkerConfig,
    shared: &Mutex<WorkerStats>,
) {
    let mut report = PumpReport::default();
    let mut credit = HostCredit { host, origin };
    let outcome = scorer.pump_into(
        source.as_ref(),
        clock,
        &mut credit,
        config.chunk,
        config.max_samples_per_tick,
        &mut report,
    );
    let mut stats = lock(shared);
    stats.report.read += report.read;
    stats.report.frames += report.frames;
    stats.report.accepted += report.accepted;
    stats.report.fresh_samples += report.fresh_samples;
    stats.latest_frame = scorer.latest_frame();
    match outcome {
        Ok(()) if report.read > 0 => stats.last_error = None,
        Ok(()) => {}
        Err(error) => stats.last_error = Some(error),
    }
}

/// {
///   責務: [lock: 毒状態でも統計を読めるようにlockを得る]
///   処理: [1: lockし、毒状態なら中身をそのまま使う]
///   引数: [mutex]
///   戻り値: [`MutexGuard`]
/// }
fn lock(mutex: &Mutex<WorkerStats>) -> std::sync::MutexGuard<'_, WorkerStats> {
    mutex.lock().unwrap_or_else(PoisonError::into_inner)
}
