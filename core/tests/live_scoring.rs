//! Device-free synthetic tests for Issue #107 slice 107.6 (realtime pitch + scoring wiring).
//! A synthetic sine only: no accuracy, latency or audibility claim is made here.

use open_karaoke_core::audio_clock::{
    ClockAnchor, ClockDomain, ClockEpoch, ClockSession, LatencyCalibration,
};
use open_karaoke_core::audio_engine::TimestampedMicrophoneSample;
use open_karaoke_core::karaoke_session::{
    CommandEnvelope, DowngradeReason, EventOrigin, KaraokeCommand, KaraokeSessionRegistry,
    ScoreEligibility, ScoringMode, SessionSnapshot,
};
use open_karaoke_core::live_scoring::{
    CreditSink, Finality, LiveScorer, LiveScoringError, MicrophoneSource, PumpReport,
    RegistryCredit,
};
use open_karaoke_core::scoring::estimator::{PitchEstimator, YinConfig, YinEstimator};
use open_karaoke_core::scoring::{FrameOutcome, ScoringConfig, ScoringSession};
use open_karaoke_core::song_data::{Note, NotesDocument};
use uuid::Uuid;

const DURATION: u64 = 48_000 * 10;

/// { 責務: [A3(220 Hz, MIDI 57)の1ノート譜面を返す] }
fn notes() -> NotesDocument {
    NotesDocument {
        format_version: 1,
        analysis_version: 1,
        notes: vec![Note {
            id: "a3".to_owned(),
            start_sample: 9_600,
            end_sample: 33_600,
            midi_note: 57,
            pitch_confidence: Some(0.9),
            lyric_segment_id: None,
        }],
    }
}

/// { 責務: [capture位置 `stream_base` がsong 0に対応するCapture anchorの時計を作る] }
fn clock(stream_base: u64) -> ClockSession {
    clock_with(
        stream_base,
        LatencyCalibration::Estimated {
            compensation_samples: 0,
        },
    )
}

/// { 責務: [遅延品質`latency`を指定して、`stream_base`がsong 0に対応する時計を作る] }
fn clock_with(stream_base: u64, latency: LatencyCalibration) -> ClockSession {
    let mut clock = ClockSession::default();
    clock
        .bind(ClockAnchor {
            epoch: clock.epoch(),
            domain: ClockDomain::Capture,
            stream_sample: stream_base,
            song_sample: 0,
            drift_ppm: 0,
            latency,
        })
        .unwrap();
    clock
}

/// { 責務: [無音→220 Hz正弦波→無音の1回分のmic sampleを、`base`から始まる位置で作る] }
#[allow(clippy::cast_precision_loss, clippy::cast_possible_truncation)]
fn sing(epoch: ClockEpoch, base: u64) -> Vec<TimestampedMicrophoneSample> {
    (0..40_000_u64)
        .map(|offset| {
            let voiced = (9_600..33_600).contains(&offset);
            TimestampedMicrophoneSample {
                epoch,
                stream_sample: base + offset,
                sample: if voiced {
                    (0.3 * (std::f64::consts::TAU * 220.0 * offset as f64 / 48_000.0).sin()) as f32
                } else {
                    0.0
                },
            }
        })
        .collect()
}

/// { 責務: [採点器を作る(YIN + A3譜面)] }
fn scorer(epoch: ClockEpoch) -> LiveScorer<YinEstimator> {
    let estimator = YinEstimator::new(YinConfig::default()).unwrap();
    let session = ScoringSession::new(
        &notes(),
        ScoringConfig::default(),
        estimator.version(),
        epoch,
    )
    .unwrap();
    LiveScorer::new(estimator, session)
}

/// { 責務: [Playing状態のセッションを登録簿に作り、(登録簿, instance, snapshot)を返す] }
fn playing(mode: ScoringMode) -> (KaraokeSessionRegistry, Uuid, SessionSnapshot) {
    let instance = Uuid::new_v4();
    let mut reg = KaraokeSessionRegistry::new(instance);
    let snap = reg.create(Uuid::new_v4(), DURATION, mode).unwrap();
    assert!(
        reg.session_mut(snap.session_id)
            .unwrap()
            .finish_preparing(Ok(()))
    );
    let snap = command(&mut reg, instance, snap.session_id, KaraokeCommand::Play);
    (reg, instance, snap)
}

/// { 責務: [現revisionでコマンドを送り、新しいsnapshotを返す] }
fn command(
    reg: &mut KaraokeSessionRegistry,
    instance: Uuid,
    session_id: Uuid,
    command: KaraokeCommand,
) -> SessionSnapshot {
    let current = reg.session_mut(session_id).unwrap().snapshot();
    reg.execute(CommandEnvelope {
        core_instance_id: instance,
        session_id,
        command_id: Uuid::new_v4(),
        expected_revision: current.state_revision,
        command,
    })
    .unwrap()
    .snapshot
}

/// { 責務: [snapshotから台帳の出所を作る] }
fn origin(instance: Uuid, snap: &SessionSnapshot) -> EventOrigin {
    EventOrigin {
        core_instance_id: instance,
        session_id: snap.session_id,
        epoch: snap.transport_epoch,
    }
}

/// { 責務: [1回分を流し、新規加点sample数の合計と受理frame数を返す] }
fn run(
    scorer: &mut LiveScorer<YinEstimator>,
    clock: &ClockSession,
    sink: &mut impl CreditSink,
    samples: &[TimestampedMicrophoneSample],
) -> (u64, u64) {
    let (mut fresh, mut accepted) = (0, 0);
    for sample in samples {
        if let Some(frame) = scorer.push(clock, sink, *sample).unwrap() {
            fresh += frame.fresh_samples;
            accepted += u64::from(matches!(frame.outcome, FrameOutcome::Accepted(_)));
        }
    }
    (fresh, accepted)
}

#[test]
fn practice_results_are_provisional_and_whole_song_results_are_final() {
    let (mut practice, instance, snap) = playing(ScoringMode::Practice);
    let clock = clock(0);
    let mut scorer = scorer(clock.epoch());
    let mut sink = RegistryCredit {
        registry: &mut practice,
        origin: origin(instance, &snap),
    };
    let (fresh, accepted) = run(&mut scorer, &clock, &mut sink, &sing(clock.epoch(), 0));
    assert!(accepted > 0 && fresh > 0);
    let result = scorer.finish(snap.score_eligibility);
    assert_eq!(snap.score_eligibility, ScoreEligibility::Practice);
    assert_eq!(result.finality, Finality::Provisional);
    assert!(result.result.notes[0].pitch.unwrap().score > 0.99);

    let (mut whole, instance, snap) = playing(ScoringMode::WholeSong);
    let clock = clock_for_whole();
    let mut scorer = scorer_for(&clock);
    let mut sink = RegistryCredit {
        registry: &mut whole,
        origin: origin(instance, &snap),
    };
    run(&mut scorer, &clock, &mut sink, &sing(clock.epoch(), 0));
    assert_eq!(snap.score_eligibility, ScoreEligibility::WholeSong);
    assert_eq!(
        scorer.finish(snap.score_eligibility).finality,
        Finality::Final
    );
}

/// { 責務: [通し歌唱用の時計(stream 0がsong 0)] }
fn clock_for_whole() -> ClockSession {
    clock(0)
}

/// { 責務: [時計の現epochで採点器を作る] }
fn scorer_for(clock: &ClockSession) -> LiveScorer<YinEstimator> {
    scorer(clock.epoch())
}

/// { 責務: [遅延`Unknown`の通し歌唱と、取り込み0件の結果の採点は暫定になることを確かめる] }
#[test]
fn unknown_latency_keeps_whole_song_scoring_provisional() {
    let (mut reg, instance, snap) = playing(ScoringMode::WholeSong);
    let clock = clock_with(0, LatencyCalibration::Unknown);
    let mut scorer = scorer(clock.epoch());
    assert_eq!(
        scorer.finish(snap.score_eligibility).finality,
        Finality::Provisional
    );
    let mut sink = RegistryCredit {
        registry: &mut reg,
        origin: origin(instance, &snap),
    };
    let (_, accepted) = run(&mut scorer, &clock, &mut sink, &sing(clock.epoch(), 0));
    assert!(accepted > 0);
    assert_eq!(snap.score_eligibility, ScoreEligibility::WholeSong);
    assert_eq!(
        scorer.finish(snap.score_eligibility).finality,
        Finality::Provisional
    );
}

/// {
///   責務: [遅延`Measured`の通し歌唱は、取り込みが1件以上のときだけ確定になることを確かめる]
///   処理: [1: 取り込み0件の結果を暫定にする, 2: 取り込みを行い確定にする, 3: 格下げ資格の結果は測定済みの遅延でも暫定のままにする]
///   補足: [既存の判定を変えない。遅延`Unknown`の試験と対になる試験]
/// }
#[test]
fn measured_latency_finalizes_only_with_accepted_whole_song_frames() {
    let measured = LatencyCalibration::Measured {
        compensation_samples: 0,
        uncertainty_samples: 480,
    };
    let (mut reg, instance, snap) = playing(ScoringMode::WholeSong);
    let clock = clock_with(0, measured);
    let mut scorer = scorer(clock.epoch());
    assert_eq!(
        scorer.finish(ScoreEligibility::WholeSong).finality,
        Finality::Provisional,
        "a result with no accepted frames must stay provisional"
    );
    let mut sink = RegistryCredit {
        registry: &mut reg,
        origin: origin(instance, &snap),
    };
    let (_, accepted) = run(&mut scorer, &clock, &mut sink, &sing(clock.epoch(), 0));
    assert!(accepted > 0);
    assert_eq!(
        scorer.finish(snap.score_eligibility).finality,
        Finality::Final
    );
    assert_eq!(
        scorer
            .finish(ScoreEligibility::Downgraded(DowngradeReason::Seek))
            .finality,
        Finality::Provisional,
        "a downgraded eligibility must stay provisional even with a measured latency"
    );
}

#[test]
fn seeking_back_and_resinging_gives_one_result_per_slot_and_no_double_credit() {
    let (mut reg, instance, snap) = playing(ScoringMode::WholeSong);
    let mut clock = clock(0);
    let mut scorer = scorer(clock.epoch());
    let (first_fresh, first_accepted) = {
        let mut sink = RegistryCredit {
            registry: &mut reg,
            origin: origin(instance, &snap),
        };
        run(&mut scorer, &clock, &mut sink, &sing(clock.epoch(), 0))
    };
    assert!(first_fresh > 0 && first_accepted > 0);

    // 曲頭へシークして歌い直す: 資格は格下げ、新しいtransport epochと時計epochへ切り替える。
    let snap = command(
        &mut reg,
        instance,
        snap.session_id,
        KaraokeCommand::Seek { song_sample: 0 },
    );
    assert_eq!(
        snap.score_eligibility,
        ScoreEligibility::Downgraded(DowngradeReason::Seek)
    );
    let stale_clock_epoch = clock.epoch();
    let new_epoch = clock.begin_new_epoch().unwrap();
    clock
        .bind(ClockAnchor {
            epoch: new_epoch,
            domain: ClockDomain::Capture,
            stream_sample: 100_000,
            song_sample: 0,
            drift_ppm: 0,
            latency: LatencyCalibration::Unknown,
        })
        .unwrap();
    scorer.begin_epoch(new_epoch).unwrap();
    let mut sink = RegistryCredit {
        registry: &mut reg,
        origin: origin(instance, &snap),
    };

    // 旧epochのPCMは採点にも台帳にも入らない。
    let old = sing(stale_clock_epoch, 50_000);
    let mut stale = 0;
    for sample in &old {
        if let Some(frame) = scorer.push(&clock, &mut sink, *sample).unwrap() {
            assert_eq!(frame.outcome, FrameOutcome::StaleEpochDropped);
            assert_eq!(frame.fresh_samples, 0);
            stale += 1;
        }
    }
    assert!(stale > 0);

    let (second_fresh, second_accepted) =
        run(&mut scorer, &clock, &mut sink, &sing(new_epoch, 100_000));
    assert_eq!(
        second_fresh, 0,
        "re-singing credited the same samples twice"
    );
    assert!(second_accepted > 0);
    let result = scorer.finish(snap.score_eligibility);
    assert_eq!(result.finality, Finality::Provisional);
    assert_eq!(result.result.notes.len(), 1);
    assert!(result.result.notes[0].coverage <= 1.0);
    assert!(result.result.notes[0].pitch.unwrap().score > 0.99);
}

#[test]
fn credit_is_rejected_while_not_playing_and_the_ledger_is_unchanged() {
    let (mut reg, instance, snap) = playing(ScoringMode::Practice);
    let paused = command(&mut reg, instance, snap.session_id, KaraokeCommand::Pause);
    let clock = clock(0);
    let mut scorer = scorer(clock.epoch());
    let mut sink = RegistryCredit {
        registry: &mut reg,
        origin: origin(instance, &paused),
    };
    let mut rejected = None;
    for sample in sing(clock.epoch(), 0) {
        if let Err(error) = scorer.push(&clock, &mut sink, sample) {
            rejected = Some(error);
            break;
        }
    }
    assert!(
        matches!(rejected, Some(LiveScoringError::Credit(_))),
        "{rejected:?}"
    );
}

/// { 責務: [固定sample列を小分けに返すmic源] }
struct FakeMic {
    samples: Vec<TimestampedMicrophoneSample>,
    next: std::cell::Cell<usize>,
}

impl MicrophoneSource for FakeMic {
    fn read(&self, output: &mut [TimestampedMicrophoneSample]) -> usize {
        let start = self.next.get();
        let count = output.len().min(self.samples.len() - start);
        output[..count].copy_from_slice(&self.samples[start..start + count]);
        self.next.set(start + count);
        count
    }
}

#[test]
fn pump_matches_per_sample_push_and_respects_the_read_limit() {
    let (mut reg, instance, snap) = playing(ScoringMode::WholeSong);
    let epoch = clock(0).epoch();
    let clock = clock(0);
    let samples = sing(epoch, 0);
    let mic = FakeMic {
        samples: samples.clone(),
        next: 0.into(),
    };
    let mut sink = RegistryCredit {
        registry: &mut reg,
        origin: origin(instance, &snap),
    };
    let mut live = scorer(epoch);
    let first = live.pump(&mic, &clock, &mut sink, 1_000, 10_000).unwrap();
    assert_eq!(first.read, 10_000, "上限で止まる");
    let rest = live.pump(&mic, &clock, &mut sink, 1_000, 100_000).unwrap();
    assert_eq!(first.read + rest.read, 40_000);
    let mut reference = scorer(epoch);
    let (mut reg2, instance2, snap2) = playing(ScoringMode::WholeSong);
    let mut sink2 = RegistryCredit {
        registry: &mut reg2,
        origin: origin(instance2, &snap2),
    };
    let (fresh, accepted) = run(&mut reference, &clock, &mut sink2, &samples);
    assert_eq!(first.fresh_samples + rest.fresh_samples, fresh);
    assert_eq!(first.accepted + rest.accepted, accepted);
    assert_eq!(
        live.finish(ScoreEligibility::WholeSong),
        reference.finish(ScoreEligibility::WholeSong)
    );
}

#[test]
fn pump_on_empty_source_does_nothing() {
    let epoch = clock(0).epoch();
    let clock = clock(0);
    let mic = FakeMic {
        samples: vec![],
        next: 0.into(),
    };
    let (mut reg, instance, snap) = playing(ScoringMode::WholeSong);
    let mut sink = RegistryCredit {
        registry: &mut reg,
        origin: origin(instance, &snap),
    };
    let report = scorer(epoch)
        .pump(&mic, &clock, &mut sink, 64, 1_000)
        .unwrap();
    assert_eq!(report, PumpReport::default());
}

/// { 責務: [曲長だけを返す曲源] }
struct OneSong;

impl open_karaoke_core::karaoke_controller::SongSource for OneSong {
    fn open(
        &self,
        _song_id: Uuid,
    ) -> Result<open_karaoke_core::karaoke_controller::PreparedSong, String> {
        Ok(open_karaoke_core::karaoke_controller::PreparedSong {
            duration_samples: DURATION,
        })
    }
}

/// { 責務: [常に借りられるデバイス貸出] }
struct FreeLeases;
struct Lease;
impl open_karaoke_core::karaoke_controller::DeviceLease for Lease {}
impl open_karaoke_core::karaoke_controller::DeviceLeaseProvider for FreeLeases {
    fn acquire(
        &self,
        _s: Uuid,
    ) -> Result<Box<dyn open_karaoke_core::karaoke_controller::DeviceLease>, String> {
        Ok(Box::new(Lease))
    }
}

#[test]
fn pump_credits_through_the_controller_host_and_stops_after_a_stream_error() {
    use open_karaoke_core::{
        karaoke_controller::KaraokeSessionController, karaoke_session_api::KaraokeSessionHost,
        live_scoring::HostCredit,
    };
    let instance = Uuid::new_v4();
    let host = KaraokeSessionHost::new(instance);
    let controller = KaraokeSessionController::new(
        host.clone(),
        std::sync::Arc::new(OneSong),
        std::sync::Arc::new(FreeLeases),
    );
    let ready = controller
        .start(Uuid::new_v4(), ScoringMode::WholeSong)
        .unwrap();
    let playing = host
        .execute(CommandEnvelope {
            core_instance_id: instance,
            session_id: ready.session_id,
            command_id: Uuid::new_v4(),
            expected_revision: ready.state_revision,
            command: KaraokeCommand::Play,
        })
        .unwrap()
        .snapshot;
    let clock = clock(0);
    let epoch = clock.epoch();
    let samples = sing(epoch, 0);
    let mic = FakeMic {
        samples: samples.clone(),
        next: 0.into(),
    };
    let mut sink = HostCredit {
        host: &host,
        origin: origin(instance, &playing),
    };
    let mut live = scorer(epoch);
    let report = live.pump(&mic, &clock, &mut sink, 512, 20_000).unwrap();
    assert!(report.fresh_samples > 0, "hostの台帳へ加点される");

    controller
        .stream_error(origin(instance, &playing), "stream_lost")
        .unwrap();
    let error = live.pump(&mic, &clock, &mut sink, 512, 20_000).unwrap_err();
    assert!(
        matches!(error, LiveScoringError::Credit(_)),
        "中断後は加点を拒否する: {error:?}"
    );
}

/// { 責務: [無音だけの`len`件のmic sampleを、`base`から始まる位置で作る(空の歌唱フレーム用)] }
#[allow(clippy::cast_possible_truncation)]
fn silence(epoch: ClockEpoch, base: u64, len: u64) -> Vec<TimestampedMicrophoneSample> {
    (0..len)
        .map(|offset| TimestampedMicrophoneSample {
            epoch,
            stream_sample: base + offset,
            sample: 0.0,
        })
        .collect()
}

/// { 責務: [無音だけの歌唱は有声frameを作らず、採点の本体へ音程を載せないことを確かめる] }
#[test]
fn silent_singing_yields_unvoiced_frames_without_pitch() {
    let (mut reg, instance, snap) = playing(ScoringMode::WholeSong);
    let clock = clock(0);
    let mut scorer = scorer(clock.epoch());
    let mut sink = RegistryCredit {
        registry: &mut reg,
        origin: origin(instance, &snap),
    };
    let mut frames = 0;
    for sample in silence(clock.epoch(), 0, 40_000) {
        if let Some(frame) = scorer.push(&clock, &mut sink, sample).unwrap() {
            assert_eq!(frame.f0_hz, None, "無音frameに基本周波数を付けない");
            frames += 1;
        }
    }
    assert!(frames > 0, "無音でもframeは完成する");
    let result = scorer.finish(snap.score_eligibility);
    assert!(result.result.notes[0].pitch.is_none_or(|p| p.score < 0.5));
}

/// { 責務: [取り込み0件(入力なし)の通し歌唱は、遅延が分かっていても暫定のままであることを確かめる] }
#[test]
fn zero_accepted_frames_stay_provisional_even_with_known_latency() {
    let (mut reg, instance, snap) = playing(ScoringMode::WholeSong);
    let clock = clock(0);
    let scorer = scorer(clock.epoch());
    let _sink = RegistryCredit {
        registry: &mut reg,
        origin: origin(instance, &snap),
    };
    assert!(scorer.latest_frame().is_none());
    let result = scorer.finish(snap.score_eligibility);
    assert_eq!(result.result.frames.accepted, 0);
    assert_eq!(result.finality, Finality::Provisional);
}

/// { 責務: [読取上限0の回は何も読まず、報告も採点もすべて0件のままであることを確かめる] }
#[test]
fn pump_with_zero_read_limit_reads_nothing() {
    let (mut reg, instance, snap) = playing(ScoringMode::WholeSong);
    let clock = clock(0);
    let epoch = clock.epoch();
    let mic = FakeMic {
        samples: sing(epoch, 0),
        next: 0.into(),
    };
    let mut sink = RegistryCredit {
        registry: &mut reg,
        origin: origin(instance, &snap),
    };
    let mut live = scorer(epoch);
    let report = live.pump(&mic, &clock, &mut sink, 1_000, 0).unwrap();
    assert_eq!(report, PumpReport::default());
    assert_eq!(mic.next.get(), 0, "上限0ではmicから読まない");
    assert!(live.latest_frame().is_none());
}
