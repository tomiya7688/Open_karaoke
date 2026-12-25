//! Device-free tests for the 107.6 worker thread. Synthetic sine only; no accuracy claim.

use std::{
    sync::{Arc, Mutex},
    time::{Duration, Instant},
};

use open_karaoke_core::{
    audio_clock::{ClockAnchor, ClockDomain, ClockSession, LatencyCalibration},
    audio_engine::TimestampedMicrophoneSample,
    karaoke_controller::{
        DeviceLease, DeviceLeaseProvider, KaraokeSessionController, PreparedSong, SongSource,
    },
    karaoke_session::{
        CommandEnvelope, EventOrigin, KaraokeCommand, ScoreEligibility, ScoringMode,
    },
    karaoke_session_api::KaraokeSessionHost,
    live_scoring::{Finality, LiveScorer, MicrophoneSource},
    live_worker::{LiveWorker, WorkerConfig, WorkerError},
    scoring::{
        ScoringConfig, ScoringSession,
        estimator::{PitchEstimator, YinConfig, YinEstimator},
    },
    song_data::{Note, NotesDocument},
};
use uuid::Uuid;

const DURATION: u64 = 48_000 * 10;

/// { 責務: [曲長だけを返す曲源] }
struct OneSong;
impl SongSource for OneSong {
    fn open(&self, _id: Uuid) -> Result<PreparedSong, String> {
        Ok(PreparedSong {
            duration_samples: DURATION,
        })
    }
}

/// { 責務: [常に借りられるデバイス貸出] }
struct FreeLeases;
struct Lease;
impl DeviceLease for Lease {}
impl DeviceLeaseProvider for FreeLeases {
    fn acquire(&self, _id: Uuid) -> Result<Box<dyn DeviceLease>, String> {
        Ok(Box::new(Lease))
    }
}

/// { 責務: [先頭から順に返すmic源(スレッド間で共有できる)] }
struct QueueMic {
    queue: Mutex<std::collections::VecDeque<TimestampedMicrophoneSample>>,
}
impl MicrophoneSource for QueueMic {
    fn read(&self, output: &mut [TimestampedMicrophoneSample]) -> usize {
        let mut queue = self.queue.lock().unwrap();
        let count = output.len().min(queue.len());
        for slot in &mut output[..count] {
            *slot = queue.pop_front().unwrap();
        }
        count
    }
}

/// { 責務: [A3(220 Hz)1ノートの譜面] }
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

/// { 責務: [capture位置0がsong 0に対応する時計(合成の遅延推定値0)] }
fn clock() -> ClockSession {
    let mut clock = ClockSession::default();
    clock
        .bind(ClockAnchor {
            epoch: clock.epoch(),
            domain: ClockDomain::Capture,
            stream_sample: 0,
            song_sample: 0,
            drift_ppm: 0,
            latency: LatencyCalibration::Estimated {
                compensation_samples: 0,
            },
        })
        .unwrap();
    clock
}

/// { 責務: [無音→220 Hz→無音のmic sample列] }
#[allow(clippy::cast_precision_loss, clippy::cast_possible_truncation)]
fn sing(epoch: open_karaoke_core::audio_clock::ClockEpoch) -> Vec<TimestampedMicrophoneSample> {
    (0..40_000_u64)
        .map(|offset| TimestampedMicrophoneSample {
            epoch,
            stream_sample: offset,
            sample: if (9_600..33_600).contains(&offset) {
                (0.3 * (std::f64::consts::TAU * 220.0 * offset as f64 / 48_000.0).sin()) as f32
            } else {
                0.0
            },
        })
        .collect()
}

/// { 責務: [条件が成り立つまで最大5秒待つ] }
fn wait_for(mut done: impl FnMut() -> bool) -> bool {
    let end = Instant::now() + Duration::from_secs(5);
    while Instant::now() < end {
        if done() {
            return true;
        }
        std::thread::sleep(Duration::from_millis(5));
    }
    done()
}

#[test]
fn worker_drains_the_source_credits_the_host_and_stops_on_drop() {
    let instance = Uuid::new_v4();
    let host = KaraokeSessionHost::new(instance);
    let controller =
        KaraokeSessionController::new(host.clone(), Arc::new(OneSong), Arc::new(FreeLeases));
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
    let clock = clock();
    let epoch = clock.epoch();
    let estimator = YinEstimator::new(YinConfig::default()).unwrap();
    let session = ScoringSession::new(
        &notes(),
        ScoringConfig::default(),
        estimator.version(),
        epoch,
    )
    .unwrap();
    let mic = Arc::new(QueueMic {
        queue: Mutex::new(sing(epoch).into()),
    });
    let origin = EventOrigin {
        core_instance_id: instance,
        session_id: playing.session_id,
        epoch: playing.transport_epoch,
    };
    let worker = LiveWorker::spawn(
        LiveScorer::new(estimator, session),
        Arc::clone(&mic),
        host.clone(),
        clock,
        origin,
        WorkerConfig {
            tick: Duration::from_millis(2),
            chunk: 256,
            max_samples_per_tick: 4_000,
        },
    )
    .unwrap();
    assert!(
        wait_for(|| worker.stats().report.read == 40_000),
        "全sampleを読む"
    );
    let stats = worker.stats();
    assert!(stats.report.fresh_samples > 0 && stats.last_error.is_none());
    let result = worker.finish(ScoreEligibility::WholeSong).unwrap();
    assert_eq!(result.finality, Finality::Final);
    assert!(worker.is_running());
    drop(worker);
    assert_eq!(
        Arc::strong_count(&mic),
        1,
        "dropでworkerが停止し、源の参照を返す"
    );
}

#[test]
fn worker_records_a_credit_failure_and_recovers_after_rebind() {
    let instance = Uuid::new_v4();
    let host = KaraokeSessionHost::new(instance);
    let controller =
        KaraokeSessionController::new(host.clone(), Arc::new(OneSong), Arc::new(FreeLeases));
    // Play前(Ready)のoriginなので加点はNotPlayingで拒否される。
    let ready = controller
        .start(Uuid::new_v4(), ScoringMode::WholeSong)
        .unwrap();
    let clock = clock();
    let epoch = clock.epoch();
    let estimator = YinEstimator::new(YinConfig::default()).unwrap();
    let session = ScoringSession::new(
        &notes(),
        ScoringConfig::default(),
        estimator.version(),
        epoch,
    )
    .unwrap();
    let mic = Arc::new(QueueMic {
        queue: Mutex::new(sing(epoch).into()),
    });
    let origin = EventOrigin {
        core_instance_id: instance,
        session_id: ready.session_id,
        epoch: ready.transport_epoch,
    };
    let worker = LiveWorker::spawn(
        LiveScorer::new(estimator, session),
        Arc::clone(&mic),
        host,
        clock.clone(),
        origin,
        WorkerConfig {
            tick: Duration::from_millis(2),
            chunk: 256,
            max_samples_per_tick: 4_000,
        },
    )
    .unwrap();
    assert!(
        wait_for(|| worker.stats().last_error.is_some()),
        "拒否が記録される"
    );
    assert!(
        matches!(
            worker.rebind(clock.clone(), origin),
            Err(WorkerError::Scoring(_))
        ),
        "同じepochへのrebindは拒否され、旧時計のまま"
    );
    let mut next = clock;
    let epoch = next.begin_new_epoch().unwrap();
    next.bind(ClockAnchor {
        epoch,
        domain: ClockDomain::Capture,
        stream_sample: 0,
        song_sample: 0,
        drift_ppm: 0,
        latency: LatencyCalibration::Unknown,
    })
    .unwrap();
    worker.rebind(next, origin).unwrap();
    assert!(
        worker.stats().last_error.is_none(),
        "rebindで直近の失敗が消える"
    );
    assert!(worker.is_running());
}

#[test]
fn worker_keeps_crediting_after_a_rebind_to_a_new_clock_epoch() {
    let instance = Uuid::new_v4();
    let host = KaraokeSessionHost::new(instance);
    let controller =
        KaraokeSessionController::new(host.clone(), Arc::new(OneSong), Arc::new(FreeLeases));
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
    let origin = EventOrigin {
        core_instance_id: instance,
        session_id: playing.session_id,
        epoch: playing.transport_epoch,
    };
    let first = clock();
    let estimator = YinEstimator::new(YinConfig::default()).unwrap();
    let session = ScoringSession::new(
        &notes(),
        ScoringConfig::default(),
        estimator.version(),
        first.epoch(),
    )
    .unwrap();
    let mic = Arc::new(QueueMic {
        queue: Mutex::new(std::collections::VecDeque::new()),
    });
    let worker = LiveWorker::spawn(
        LiveScorer::new(estimator, session),
        Arc::clone(&mic),
        host,
        first.clone(),
        origin,
        WorkerConfig {
            tick: Duration::from_millis(2),
            chunk: 256,
            max_samples_per_tick: 4_000,
        },
    )
    .unwrap();
    // 新しいclock epochへ切り替え、そのepochのsampleを流す。
    let mut next = first;
    let epoch = next.begin_new_epoch().unwrap();
    next.bind(ClockAnchor {
        epoch,
        domain: ClockDomain::Capture,
        stream_sample: 0,
        song_sample: 0,
        drift_ppm: 0,
        latency: LatencyCalibration::Unknown,
    })
    .unwrap();
    worker.rebind(next, origin).unwrap();
    mic.queue.lock().unwrap().extend(sing(epoch));
    assert!(wait_for(|| worker.stats().report.read == 40_000));
    let stats = worker.stats();
    assert!(stats.report.fresh_samples > 0, "rebind後も加点される");
    assert!(stats.last_error.is_none());
}
