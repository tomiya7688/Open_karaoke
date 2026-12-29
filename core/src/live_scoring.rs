//! Issue #107 slice 107.6: wires the realtime pitch estimator, the clock mapping, the scoring
//! timeline and the session credit ledger together. Device-free; the audio callback never calls
//! this module (a worker drains the bounded microphone ring and pushes samples here).

#![allow(clippy::doc_markdown)] // JSON風宣言コメントがsnake_caseのフィールド名を含む

use serde::Serialize;

use crate::{
    audio_clock::{ClockEpoch, ClockError, ClockSession, LatencyCalibration},
    audio_engine::{AudioIo, TimestampedMicrophoneSample},
    karaoke_session::{
        ClockQuality, EventOrigin, KaraokeError, KaraokeSessionRegistry, ScoreEligibility,
    },
    karaoke_session_api::KaraokeSessionHost,
    scoring::{
        FrameOutcome, PitchObservation, ScoreResult, ScoringError, ScoringSession,
        estimator::{PitchEstimator, map_capture_frame},
    },
};

/// {
///   責務: [`Finality`: 結果が確定か暫定かを表す。練習・格下げ済み・遅延未測定は暫定、遅延が分かる連続の通し歌唱だけ確定]
///   フィールド: [provisional: 暫定(練習/seek等で格下げ/遅延`Unknown`), final_: 確定(通し歌唱)]
/// }
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Finality {
    Provisional,
    Final,
}

/// {
///   責務: [`CreditSink`: 採点済み区間を加点台帳へ登録する抽象。実体はセッションの台帳]
///   フィールド: []
/// }
pub trait CreditSink {
    /// {
    ///   責務: [credit: 曲上の半開区間[start, end)を登録し、新規に加点できた区間を返す]
    ///   処理: [1: 台帳へ委譲する]
    ///   引数: [start: 開始song sample, end: 終端song sample(排他)]
    ///   戻り値: [`Result<Vec<(u64, u64)>, KaraokeError>`: 新規区間(空なら全て重複)]
    ///   エラー: [台帳の拒否(`NotPlaying` `StaleEpoch` `InvalidRange` `LedgerFull`)]
    /// }
    ///
    /// # Errors
    /// Returns the ledger rejection; the ledger is unchanged on error.
    fn credit(&mut self, start: u64, end: u64) -> Result<Vec<(u64, u64)>, KaraokeError>;
}

/// {
///   責務: [`RegistryCredit`: `KaraokeSessionRegistry`の台帳を出所付きで`CreditSink`として使う]
///   フィールド: [registry: セッション登録簿, origin: 出所(instance/session/epoch)]
/// }
pub struct RegistryCredit<'a> {
    pub registry: &'a mut KaraokeSessionRegistry,
    pub origin: EventOrigin,
}

impl CreditSink for RegistryCredit<'_> {
    /// {
    ///   責務: [credit: 出所を検証して登録簿の台帳へ登録する]
    ///   処理: [1: 登録簿の`credit`へ委譲する]
    ///   引数: [start, end]
    ///   戻り値: [新規区間]
    ///   エラー: [登録簿の拒否]
    /// }
    ///
    /// # Errors
    /// Propagates the registry rejection.
    fn credit(&mut self, start: u64, end: u64) -> Result<Vec<(u64, u64)>, KaraokeError> {
        self.registry.credit(self.origin, start, end)
    }
}

/// {
///   責務: [`HostCredit`: Controllerと同じ`KaraokeSessionHost`経由で加点する`CreditSink`]
///   フィールド: [host: 歌唱セッションhost, origin: 出所(instance/session/epoch)]
///   補足: [lockは1回の登録の間だけ保持する。長い処理や音声callbackでは使わない]
/// }
pub struct HostCredit<'a> {
    pub host: &'a KaraokeSessionHost,
    pub origin: EventOrigin,
}

impl CreditSink for HostCredit<'_> {
    /// {
    ///   責務: [credit: hostへ委譲する]
    ///   処理: [1: `KaraokeSessionHost::credit`を呼ぶ]
    ///   引数: [start, end]
    ///   戻り値: [新規区間]
    ///   エラー: [hostの拒否]
    /// }
    ///
    /// # Errors
    /// Propagates the host rejection.
    fn credit(&mut self, start: u64, end: u64) -> Result<Vec<(u64, u64)>, KaraokeError> {
        self.host.credit(self.origin, start, end)
    }
}

/// {
///   責務: [`MicrophoneSource`: 現epochのmic sampleを時刻付きで読む抽象。実体は`AudioIo`の有界ring]
///   フィールド: []
/// }
pub trait MicrophoneSource {
    /// {
    ///   責務: [read: 出力領域へ読めた分だけmic sampleを詰める]
    ///   処理: [1: 現epochのsampleだけを読む, 2: 枯渇したら読めた件数で返す]
    ///   引数: [output: 受け取り領域]
    ///   戻り値: [読み取った件数]
    /// }
    fn read(&self, output: &mut [TimestampedMicrophoneSample]) -> usize;
}

impl MicrophoneSource for AudioIo {
    /// {
    ///   責務: [read: `AudioIo`の有界ringから時刻付きで読む]
    ///   処理: [1: `read_microphone_timestamped`へ委譲する]
    ///   引数: [output: 受け取り領域]
    ///   戻り値: [読み取った件数]
    /// }
    fn read(&self, output: &mut [TimestampedMicrophoneSample]) -> usize {
        self.read_microphone_timestamped(output)
    }
}

/// {
///   責務: [`PumpReport`: 1回のpumpで処理した量。精度は主張しない]
///   フィールド: [read: 読んだsample数, frames: 完成したframe数, accepted: 採点に取り込んだframe数, fresh_samples: 新規に加点したsample数]
/// }
#[derive(Clone, Copy, Debug, Default, Eq, PartialEq)]
pub struct PumpReport {
    pub read: u64,
    pub frames: u64,
    pub accepted: u64,
    pub fresh_samples: u64,
}

/// {
///   責務: [`LiveScoringError`: 結線層の失敗。時計・採点・台帳のどこで拒否されたかを残す]
///   フィールド: []
/// }
#[derive(Clone, Debug, Eq, PartialEq)]
pub enum LiveScoringError {
    Clock(ClockError),
    Scoring(ScoringError),
    Credit(KaraokeError),
}

/// {
///   責務: [`ScoredFrame`: 1 frameの採点結果と加点の増分。精度は主張しない]
///   フィールド: [outcome: 採点timelineでの扱い, f0_hz: 有声frameの基本周波数(無声・旧epochはNone), latency: 遅延補正の品質, fresh_samples: 台帳で新規に加点できたsample数]
/// }
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct ScoredFrame {
    pub outcome: FrameOutcome,
    pub f0_hz: Option<f32>,
    pub latency: LatencyCalibration,
    pub fresh_samples: u64,
}

/// {
///   責務: [`LiveResult`: 採点結果と確定/暫定の区別]
///   フィールド: [finality: 確定か暫定か, result: 採点結果]
/// }
#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct LiveResult {
    pub finality: Finality,
    pub result: ScoreResult,
}

/// {
///   責務: [`LiveScorer`: 推定器・時刻写像・採点timeline・台帳を1つのworker用の部品として束ねる]
///   フィールド: [estimator: F0推定器, scoring: 採点セッション, latest: 直近に完成したframeの結果(表示用), unknown_latency_scored: 遅延`Unknown`のframeを1つでも採点へ取り込んだか]
///   補足: [継承を使わず保持・委譲する。ここではallocation/IO/lockを音声callbackへ持ち込まない(workerが呼ぶ)]
/// }
pub struct LiveScorer<E: PitchEstimator> {
    estimator: E,
    scoring: ScoringSession,
    latest: Option<ScoredFrame>,
    unknown_latency_scored: bool,
}

impl<E: PitchEstimator> LiveScorer<E> {
    /// {
    ///   責務: [new: 推定器と採点セッションを束ねる]
    ///   処理: [1: そのまま保持する]
    ///   引数: [estimator: 推定器, scoring: 採点セッション]
    ///   戻り値: [`Self`]
    /// }
    #[must_use]
    pub fn new(estimator: E, scoring: ScoringSession) -> Self {
        Self {
            estimator,
            scoring,
            latest: None,
            unknown_latency_scored: false,
        }
    }

    /// {
    ///   責務: [`begin_epoch`: 新しいtransport epochへ切り替え、旧epochのPCMを推定器に残さない]
    ///   処理: [1: 推定器のbufferを捨てる, 2: 採点側のepochを進める]
    ///   引数: [epoch: 新しい現epoch]
    ///   戻り値: [`Result<(), ScoringError>`]
    ///   エラー: [`ScoringError`: 採点側がepochを拒否した場合]
    /// }
    ///
    /// # Errors
    /// Propagates the scoring session rejection.
    pub fn begin_epoch(&mut self, epoch: ClockEpoch) -> Result<(), ScoringError> {
        self.estimator.reset();
        self.scoring.begin_epoch(epoch)
    }

    /// {
    ///   責務: [push: mic 1 sampleを推定器へ流し、frameが完成したら写像・採点・加点まで進める]
    ///   処理: [
    ///     1: 推定器へpush(未完成ならNone),
    ///     2: capture→song sampleへ整数のまま写像(旧epochは`StaleEpochDropped`、曲開始前は`PreRoll`),
    ///     3: 採点timelineへ取り込む(同じslotは最新優先で上書き=1 slot 1結果),
    ///     4: 取り込めたframeの区間[song_sample, +hop)を台帳へ登録し新規sample数を得る
    ///   ]
    ///   引数: [clock: 現epochの時計, credit: 加点台帳, sample: epoch/capture位置付きPCM]
    ///   戻り値: [`Result<Option<ScoredFrame>, LiveScoringError>`: frameが完成した場合のみSome]
    ///   エラー: [Clock(未anchor・overflow等) / Scoring / Credit(`NotPlaying`等。採点slotは書込済みで台帳は不変)]
    ///   補足: [台帳のInvalidRange(曲終端超過)は新規0として扱う。精度は主張しない]
    /// }
    ///
    /// # Errors
    /// Returns the clock, scoring or ledger rejection.
    pub fn push<C: CreditSink>(
        &mut self,
        clock: &ClockSession,
        credit: &mut C,
        sample: TimestampedMicrophoneSample,
    ) -> Result<Option<ScoredFrame>, LiveScoringError> {
        let scored = self.score_sample(clock, credit, sample)?;
        if scored.is_some() {
            self.latest = scored;
        }
        Ok(scored)
    }

    /// {
    ///   責務: [`latest_frame`: 直近に完成したframeの結果を返す(snapshot表示用)]
    ///   処理: [1: 保持している値を複製して返す]
    ///   引数: []
    ///   戻り値: [`Option<ScoredFrame>`: frameが1つも完成していなければNone]
    /// }
    #[must_use]
    pub const fn latest_frame(&self) -> Option<ScoredFrame> {
        self.latest
    }

    /// {
    ///   責務: [`score_sample`: `push`の本体。直近frameの保持は呼び出し側で行う(内部)]
    ///   処理: [`push`と同じ。採点へ取り込んだframeの遅延が`Unknown`なら記録する]
    ///   引数: [clock, credit, sample]
    ///   戻り値: [`Result<Option<ScoredFrame>, LiveScoringError>`]
    /// }
    fn score_sample<C: CreditSink>(
        &mut self,
        clock: &ClockSession,
        credit: &mut C,
        sample: TimestampedMicrophoneSample,
    ) -> Result<Option<ScoredFrame>, LiveScoringError> {
        let Some(captured) = self.estimator.push(sample) else {
            return Ok(None);
        };
        let f0_hz = match captured.observation {
            PitchObservation::Voiced { f0_hz, .. } => Some(f0_hz),
            PitchObservation::Unvoiced => None,
        };
        let (frame, mapped) = match map_capture_frame(clock, captured) {
            Ok(pair) => pair,
            Err(ClockError::StaleEpoch) => {
                return Ok(Some(ScoredFrame {
                    outcome: FrameOutcome::StaleEpochDropped,
                    f0_hz: None,
                    latency: LatencyCalibration::Unknown,
                    fresh_samples: 0,
                }));
            }
            Err(ClockError::BeforeSongStart) => {
                return Ok(Some(ScoredFrame {
                    outcome: FrameOutcome::PreRoll,
                    f0_hz,
                    latency: LatencyCalibration::Unknown,
                    fresh_samples: 0,
                }));
            }
            Err(error) => return Err(LiveScoringError::Clock(error)),
        };
        let outcome = self
            .scoring
            .push_frame(frame)
            .map_err(LiveScoringError::Scoring)?;
        let mut fresh_samples = 0;
        if matches!(outcome, FrameOutcome::Accepted(_)) {
            // 加点に失敗しても採点slotには残るため、台帳登録の前に記録する。
            self.unknown_latency_scored |= mapped.latency == LatencyCalibration::Unknown;
            let hop = u64::from(self.estimator.hop_samples());
            match credit.credit(frame.song_sample, frame.song_sample + hop) {
                Ok(fresh) => fresh_samples = fresh.iter().map(|(start, end)| end - start).sum(),
                Err(KaraokeError::InvalidRange) => {}
                Err(error) => return Err(LiveScoringError::Credit(error)),
            }
        }
        Ok(Some(ScoredFrame {
            outcome,
            f0_hz,
            latency: mapped.latency,
            fresh_samples,
        }))
    }

    /// {
    ///   責務: [pump: micの有界ringを上限付きで読み、採点・加点まで進める(workerが定期的に呼ぶ)]
    ///   処理: [1: `pump_into`で空の報告へ集計する, 2: 失敗時は報告を捨てて失敗だけ返す]
    ///   引数: [source, clock, credit, chunk: 1回に読む件数, max_samples: 読取上限]
    ///   戻り値: [`Result<PumpReport, LiveScoringError>`]
    ///   エラー: [最初の`push`失敗]
    /// }
    ///
    /// # Errors
    /// Returns the first push failure.
    pub fn pump<S: MicrophoneSource, C: CreditSink>(
        &mut self,
        source: &S,
        clock: &ClockSession,
        credit: &mut C,
        chunk: usize,
        max_samples: usize,
    ) -> Result<PumpReport, LiveScoringError> {
        let mut report = PumpReport::default();
        self.pump_into(source, clock, credit, chunk, max_samples, &mut report)?;
        Ok(report)
    }

    /// {
    ///   責務: [`pump_into`: pumpと同じだが、失敗しても読んだ分の集計を呼び出し側の報告へ残す]
    ///   処理: [
    ///     1: `chunk`単位で最大`max_samples`まで読む(読めなければ終了),
    ///     2: 各sampleを`push`へ渡し集計する。失敗してもchunkの残りは最後まで推定器へ流し(時系列を欠かさない)、最初の失敗だけ覚える,
    ///     3: 最後に覚えた失敗を返す
    ///   ]
    ///   引数: [source, clock, credit, chunk, max_samples, report: 集計先]
    ///   戻り値: [`Result<(), LiveScoringError>`]
    ///   エラー: [最初の`push`失敗(集計は`report`に残る)]
    ///   補足: [audio callbackからは呼ばない。確保はchunk buffer1つのみ]
    /// }
    ///
    /// # Errors
    /// Returns the first push failure after the whole read has been processed.
    pub fn pump_into<S: MicrophoneSource, C: CreditSink>(
        &mut self,
        source: &S,
        clock: &ClockSession,
        credit: &mut C,
        chunk: usize,
        max_samples: usize,
        report: &mut PumpReport,
    ) -> Result<(), LiveScoringError> {
        let chunk = chunk.max(1);
        let mut buffer = vec![
            TimestampedMicrophoneSample {
                epoch: clock.epoch(),
                stream_sample: 0,
                sample: 0.0,
            };
            chunk
        ];
        let mut first_error = None;
        let mut remaining = max_samples;
        while remaining > 0 {
            let want = chunk.min(remaining);
            let got = source.read(&mut buffer[..want]);
            if got == 0 {
                break;
            }
            remaining = remaining.saturating_sub(got);
            report.read += got as u64;
            for sample in &buffer[..got] {
                match self.push(clock, credit, *sample) {
                    Ok(Some(frame)) => {
                        report.frames += 1;
                        report.accepted +=
                            u64::from(matches!(frame.outcome, FrameOutcome::Accepted(_)));
                        report.fresh_samples += frame.fresh_samples;
                    }
                    Ok(None) => {}
                    Err(error) => {
                        first_error.get_or_insert(error);
                    }
                }
            }
        }
        first_error.map_or(Ok(()), Err)
    }

    /// {
    ///   責務: [finish: 現時点の結果を、資格に応じて確定/暫定として返す]
    ///   処理: [1: 採点結果を作る, 2: 資格がWholeSongで、取り込んだframeがあり、その遅延がすべて`Unknown`以外なら確定にする, 3: それ以外は暫定にする]
    ///   引数: [eligibility: セッションの`score_eligibility`]
    ///   戻り値: [`LiveResult`]
    ///   補足: [格下げ済み(seek・中断)と練習の結果は暫定。遅延`Unknown`のframeが混ざる結果と、取り込みが0件で遅延を確認できない結果も暫定]
    /// }
    #[must_use]
    pub fn finish(&self, eligibility: ScoreEligibility) -> LiveResult {
        let result = self.scoring.result();
        let finality = if eligibility == ScoreEligibility::WholeSong
            && result.frames.accepted > 0
            && !self.unknown_latency_scored
        {
            Finality::Final
        } else {
            Finality::Provisional
        };
        LiveResult { finality, result }
    }
}

/// {
///   責務: [`LiveScoringStatus`: 歌唱採点の状態。マイク無し・初期化失敗は`unavailable`で、再生は続く]
///   フィールド: [unavailable: 採点なし, active: 採点中, finished: 結果確定済み]
/// }
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum LiveScoringStatus {
    Unavailable,
    Active,
    Finished,
}

/// {
///   責務: [`LiveFrameView`: 最新frameのJSON表現。精度は主張しない]
///   フィールド: [
///     outcome: accepted/pre_roll/stale_epoch_dropped/outside_timeline,
///     f0_hz: 有声なら基本周波数,
///     target_midi_note: 該当ノート(休符・採点外はNone),
///     cent_error: 目標との誤差cent(無声・低信頼・採点外はNone),
///     latency: 遅延補正の品質,
///     fresh_samples: 新規に加点したsample数
///   ]
/// }
#[derive(Clone, Copy, Debug, PartialEq, Serialize)]
pub struct LiveFrameView {
    pub outcome: &'static str,
    pub f0_hz: Option<f32>,
    pub target_midi_note: Option<u8>,
    pub cent_error: Option<f64>,
    pub latency: ClockQuality,
    pub fresh_samples: u64,
}

impl From<ScoredFrame> for LiveFrameView {
    /// {
    ///   責務: [from: `ScoredFrame`をJSON表現へ写す]
    ///   処理: [1: outcomeを固定文字列へ, 2: 採点に取り込んだ場合だけ比較値を載せる, 3: 遅延を品質へ写す]
    ///   引数: [frame]
    ///   戻り値: [`Self`]
    /// }
    fn from(frame: ScoredFrame) -> Self {
        let (outcome, comparison) = match frame.outcome {
            FrameOutcome::Accepted(comparison) => ("accepted", Some(comparison)),
            FrameOutcome::StaleEpochDropped => ("stale_epoch_dropped", None),
            FrameOutcome::PreRoll => ("pre_roll", None),
            FrameOutcome::OutsideTimeline => ("outside_timeline", None),
        };
        Self {
            outcome,
            f0_hz: frame.f0_hz,
            target_midi_note: comparison.and_then(|c| c.target_midi_note),
            cent_error: comparison.and_then(|c| c.cent_error),
            latency: ClockQuality::from_latency(frame.latency),
            fresh_samples: frame.fresh_samples,
        }
    }
}

/// {
///   責務: [`LiveScoreView`: セッションsnapshotへ載せる現在の音程・採点。`GET /karaoke-sessions/{id}`の`live_score`]
///   フィールド: [
///     status: 採点の状態,
///     eligible: 採点結果を得られる状態か(unavailableはfalse),
///     reason: unavailableの理由コード,
///     latest_frame: 最新の音程frame,
///     result: finished後の採点結果(確定/暫定付き)
///   ]
/// }
#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct LiveScoreView {
    pub status: LiveScoringStatus,
    pub eligible: bool,
    pub reason: Option<String>,
    pub latest_frame: Option<LiveFrameView>,
    pub result: Option<LiveResult>,
}

impl LiveScoreView {
    /// {
    ///   責務: [`unavailable`: 採点なしの表現を作る]
    ///   処理: [1: 理由付きで資格なし(eligible=false)にする]
    ///   引数: [reason: 理由コード]
    ///   戻り値: [`Self`]
    /// }
    #[must_use]
    pub fn unavailable(reason: &str) -> Self {
        Self {
            status: LiveScoringStatus::Unavailable,
            eligible: false,
            reason: Some(reason.to_owned()),
            latest_frame: None,
            result: None,
        }
    }

    /// {
    ///   責務: [`active`: 採点中の表現を作る]
    ///   処理: [1: 最新frameをJSON表現へ写し、資格あり(eligible=true)にする]
    ///   引数: [latest: 最新frame]
    ///   戻り値: [`Self`]
    /// }
    #[must_use]
    pub fn active(latest: Option<ScoredFrame>) -> Self {
        Self {
            status: LiveScoringStatus::Active,
            eligible: true,
            reason: None,
            latest_frame: latest.map(LiveFrameView::from),
            result: None,
        }
    }

    /// {
    ///   責務: [`finished`: 確定した結果の表現を作る]
    ///   処理: [1: 最後のframeと結果を載せ、資格あり(eligible=true)にする]
    ///   引数: [latest: 最後のframe, result: 資格に応じた結果]
    ///   戻り値: [`Self`]
    /// }
    #[must_use]
    pub fn finished(latest: Option<ScoredFrame>, result: LiveResult) -> Self {
        Self {
            status: LiveScoringStatus::Finished,
            eligible: true,
            reason: None,
            latest_frame: latest.map(LiveFrameView::from),
            result: Some(result),
        }
    }
}
