//! Issue #107 slice 107.6: connects the live pitch / scoring worker to the karaoke session.
//!
//! Device-free. The microphone, the pitch estimator and the clock are injected (closures), so the
//! production wiring that needs a real capture anchor stays out of this module (it waits for the
//! real-device gate). A failure to open the microphone never breaks the session: the session
//! continues without scoring and the live score is reported as `unavailable` (not eligible).

#![allow(clippy::doc_markdown)] // JSON風宣言コメントがsnake_caseのフィールド名を含む

use std::sync::Arc;

use crate::{
    audio_clock::ClockSession,
    karaoke_session::{EventOrigin, KaraokeState, SessionSnapshot},
    karaoke_session_api::KaraokeSessionHost,
    live_scoring::{LiveScoreView, LiveScorer, MicrophoneSource},
    live_worker::{LiveWorker, WorkerConfig},
    scoring::estimator::PitchEstimator,
};

/// 採点を始められなかった時の理由コード(マイク無し・初期化失敗)。内部の診断文は載せない。
pub const MICROPHONE_UNAVAILABLE_CODE: &str = "microphone_unavailable";
/// seek・再開後の採点の切り替えに失敗した時の理由コード。
pub const SCORING_REBIND_FAILED_CODE: &str = "scoring_rebind_failed";
/// 採点workerが停止していた時の理由コード。
pub const SCORING_WORKER_STOPPED_CODE: &str = "scoring_worker_stopped";

/// {
///   責務: [`LiveScoringHandle`: 1セッション分の採点接続。Controllerの貸出と同じ寿命で、各ポンプで同期し、返却時に結果を確定する]
///   フィールド: [なし(実装型が持つ)]
/// }
pub trait LiveScoringHandle: Send {
    /// {
    ///   責務: [`sync`: 再生の時計epochの変化へ追従し、最新の音程・採点をhostへ載せる]
    ///   処理: [1: 再生中でtransport_epochが変わっていれば時計を切り替える, 2: 最新frameをhostの現在値へ反映する]
    ///   引数: [snapshot: 現在のセッション状態]
    ///   戻り値: []
    ///   副作用: [hostの`live_score`を更新する。失敗してもセッションは壊さない]
    /// }
    fn sync(&mut self, snapshot: &SessionSnapshot);

    /// {
    ///   責務: [`finish`: 採点を締めて、資格(`score_eligibility`)に応じた結果を確定する]
    ///   処理: [1: workerへ結果を要求する, 2: 確定/暫定付きの結果をhostへ載せる]
    ///   引数: [snapshot: 終了時のセッション状態]
    ///   戻り値: []
    ///   副作用: [hostの`live_score`を`finished`にする。2回目以降は何もしない]
    /// }
    fn finish(&mut self, snapshot: &SessionSnapshot);
}

/// {
///   責務: [`LiveScoringProvider`: セッションごとに採点接続を作る抽象。マイクを開けない時はErr(セッションは採点なしで続く)]
///   フィールド: [なし(実装型が持つ)]
/// }
pub trait LiveScoringProvider: Send + Sync {
    /// {
    ///   責務: [`start`: 採点を開始する]
    ///   処理: [1: マイク・推定器・時計を用意する, 2: 採点workerを起動する]
    ///   引数: [host: 加点と現在値の載せ先, snapshot: 準備完了時のセッション状態]
    ///   戻り値: [`Result<Box<dyn LiveScoringHandle>, String>`: 失敗は診断(外へは出さない)]
    /// }
    ///
    /// # Errors
    /// Returns a diagnostic when scoring cannot start (for example the microphone is missing).
    fn start(
        &self,
        host: &KaraokeSessionHost,
        snapshot: &SessionSnapshot,
    ) -> Result<Box<dyn LiveScoringHandle>, String>;
}

/// {
///   責務: [`LiveParts`: 採点workerの部品。open関数が1セッション分を作る]
///   フィールド: [scorer: 推定器と採点を束ねたもの, source: mic源, clock: 開始時の時計]
/// }
pub struct LiveParts<E: PitchEstimator, S: MicrophoneSource> {
    pub scorer: LiveScorer<E>,
    pub source: Arc<S>,
    pub clock: ClockSession,
}

/// 部品を作る関数(マイクを開けなければErr)。
type OpenFn<E, S> =
    dyn Fn(&SessionSnapshot) -> Result<LiveParts<E, S>, String> + Send + Sync + 'static;
/// 再生のtransport epoch変化後の時計を作る関数(旧時計より新しいepochを返す)。
type NextClockFn =
    dyn Fn(&SessionSnapshot, &ClockSession) -> Result<ClockSession, String> + Send + Sync + 'static;

/// {
///   責務: [`WorkerLiveProvider`: `LiveWorker`でmic→YIN→採点→加点を行う採点接続の作り手]
///   フィールド: [open: 部品を作る(マイク初期化を含む), next_clock: epoch変化後の時計を作る, config: workerの間隔]
/// }
pub struct WorkerLiveProvider<E: PitchEstimator, S: MicrophoneSource> {
    open: Arc<OpenFn<E, S>>,
    next_clock: Arc<NextClockFn>,
    config: WorkerConfig,
}

impl<E: PitchEstimator, S: MicrophoneSource> WorkerLiveProvider<E, S> {
    /// {
    ///   責務: [`new`: 部品の作り方と時計の進め方から作り手を作る]
    ///   処理: [1: 保持する]
    ///   引数: [open, next_clock, config]
    ///   戻り値: [`Self`]
    /// }
    pub fn new(
        open: impl Fn(&SessionSnapshot) -> Result<LiveParts<E, S>, String> + Send + Sync + 'static,
        next_clock: impl Fn(&SessionSnapshot, &ClockSession) -> Result<ClockSession, String>
        + Send
        + Sync
        + 'static,
        config: WorkerConfig,
    ) -> Self {
        Self {
            open: Arc::new(open),
            next_clock: Arc::new(next_clock),
            config,
        }
    }
}

/// {
///   責務: [`origin_of`: snapshotから加点の出所を作る(内部)]
///   引数: [snapshot]
///   戻り値: [`EventOrigin`]
/// }
const fn origin_of(snapshot: &SessionSnapshot) -> EventOrigin {
    EventOrigin {
        core_instance_id: snapshot.core_instance_id,
        session_id: snapshot.session_id,
        epoch: snapshot.transport_epoch,
    }
}

impl<E, S> LiveScoringProvider for WorkerLiveProvider<E, S>
where
    E: PitchEstimator + Send + 'static,
    S: MicrophoneSource + Send + Sync + 'static,
{
    /// {
    ///   責務: [`start`: 部品を開いてworkerを起動し、採点中の現在値を載せる]
    ///   処理: [1: openでマイク等を用意する(失敗はErr), 2: `LiveWorker`を起動する, 3: 採点中(frameなし)をhostへ載せる]
    ///   引数: [host, snapshot]
    ///   戻り値: [`Result<Box<dyn LiveScoringHandle>, String>`]
    ///   副作用: [threadを1つ起動する]
    /// }
    fn start(
        &self,
        host: &KaraokeSessionHost,
        snapshot: &SessionSnapshot,
    ) -> Result<Box<dyn LiveScoringHandle>, String> {
        let parts = (self.open)(snapshot)?;
        let clock = parts.clock;
        let worker = LiveWorker::spawn(
            parts.scorer,
            parts.source,
            host.clone(),
            clock.clone(),
            origin_of(snapshot),
            self.config,
        )
        .map_err(|error| error.to_string())?;
        host.set_live_score(snapshot.session_id, LiveScoreView::active(None));
        Ok(Box::new(WorkerLiveHandle {
            worker,
            host: host.clone(),
            next_clock: Arc::clone(&self.next_clock),
            clock,
            bound_epoch: snapshot.transport_epoch,
            ended: false,
        }))
    }
}

/// {
///   責務: [`WorkerLiveHandle`: 起動済みworkerと、現在束縛している時計・transport epochを持つ採点接続]
///   フィールド: [worker, host, next_clock, clock: 現在の時計, bound_epoch: 束縛済みのtransport_epoch, ended: 確定済みまたは採点不能]
/// }
struct WorkerLiveHandle {
    worker: LiveWorker,
    host: KaraokeSessionHost,
    next_clock: Arc<NextClockFn>,
    clock: ClockSession,
    bound_epoch: u64,
    ended: bool,
}

impl WorkerLiveHandle {
    /// {
    ///   責務: [`give_up`: 以後の採点を止め、採点なし(資格なし)として報告する(内部)]
    ///   処理: [1: 終了印を立てる, 2: unavailableの現在値をhostへ載せる]
    ///   引数: [snapshot, code: 理由コード]
    ///   戻り値: []
    ///   副作用: [hostの現在値をunavailableにする。再生は止めない]
    /// }
    fn give_up(&mut self, snapshot: &SessionSnapshot, code: &str) {
        self.ended = true;
        self.host
            .set_live_score(snapshot.session_id, LiveScoreView::unavailable(code));
    }
}

impl LiveScoringHandle for WorkerLiveHandle {
    /// {
    ///   責務: [`sync`: epoch変化へ追従し、最新frameを現在値へ反映する]
    ///   処理: [1: 再生中でtransport_epochが変わったら、新しい時計でworkerを切り替える(失敗は採点なしで続行), 2: 最新frameを載せる]
    ///   引数: [snapshot]
    ///   戻り値: []
    /// }
    fn sync(&mut self, snapshot: &SessionSnapshot) {
        if self.ended {
            return;
        }
        if snapshot.state == KaraokeState::Playing && snapshot.transport_epoch != self.bound_epoch {
            let rebound = (self.next_clock)(snapshot, &self.clock)
                .ok()
                .and_then(|next| {
                    self.worker
                        .rebind(next.clone(), origin_of(snapshot))
                        .ok()
                        .map(|()| next)
                });
            let Some(next) = rebound else {
                self.give_up(snapshot, SCORING_REBIND_FAILED_CODE);
                return;
            };
            self.clock = next;
            self.bound_epoch = snapshot.transport_epoch;
        }
        if !self.worker.is_running() {
            self.give_up(snapshot, SCORING_WORKER_STOPPED_CODE);
            return;
        }
        let latest = self.worker.stats().latest_frame;
        self.host
            .set_live_score(snapshot.session_id, LiveScoreView::active(latest));
    }

    /// {
    ///   責務: [`finish`: 資格に応じた結果を確定してhostへ載せる]
    ///   処理: [1: workerへ`finish`を依頼する(残りのringを1 tick分取り込んでから), 2: 結果が無ければ採点なしにする]
    ///   引数: [snapshot]
    ///   戻り値: []
    /// }
    fn finish(&mut self, snapshot: &SessionSnapshot) {
        if self.ended {
            return;
        }
        self.ended = true;
        match self.worker.finish(snapshot.score_eligibility) {
            Some(result) => {
                let latest = self.worker.stats().latest_frame;
                self.host
                    .set_live_score(snapshot.session_id, LiveScoreView::finished(latest, result));
            }
            None => self.host.set_live_score(
                snapshot.session_id,
                LiveScoreView::unavailable(SCORING_WORKER_STOPPED_CODE),
            ),
        }
    }
}
