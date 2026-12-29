//! Device-free tests for Issue #107 slice 107.6 (live pitch / scoring wired into the session).
//! The microphone is a mock queue and the estimator is YIN on a synthetic sine. No accuracy,
//! latency or real-device claim is made here.

#![allow(clippy::doc_markdown)] // JSON風宣言コメントがsnake_caseのフィールド名を含む

use std::{
    collections::VecDeque,
    sync::{Arc, Mutex},
    time::{Duration, Instant},
};

use axum::{
    body::{Body, to_bytes},
    http::{Request, StatusCode},
};
use open_karaoke_core::{
    AppState, app,
    audio_clock::{ClockAnchor, ClockDomain, ClockEpoch, ClockSession, LatencyCalibration},
    audio_engine::TimestampedMicrophoneSample,
    karaoke_controller::{
        DeviceLease, DeviceLeaseProvider, KaraokeSessionController, PreparedSong, SongSource,
    },
    karaoke_live::{LiveParts, WorkerLiveProvider},
    karaoke_session::{CommandEnvelope, KaraokeCommand, ScoringMode, SessionSnapshot},
    karaoke_session_api::KaraokeSessionHost,
    live_scoring::{LiveScoreView, LiveScorer, LiveScoringStatus, MicrophoneSource},
    live_worker::WorkerConfig,
    scoring::{
        ScoringConfig, ScoringSession,
        estimator::{PitchEstimator, YinConfig, YinEstimator},
    },
    song_data::{Note, NotesDocument},
};
use serde_json::Value;
use tower::ServiceExt;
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

/// { 責務: [先頭から順に返すmockマイク(スレッド間で共有できる)] }
struct QueueMic {
    queue: Mutex<VecDeque<TimestampedMicrophoneSample>>,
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

/// { 責務: [captureの`stream_base`がsong 0に対応する時計(合成の遅延推定値0)。前進したepochを返す場合は`advance`] }
fn anchored(mut clock: ClockSession, advance: bool, stream_base: u64) -> ClockSession {
    let epoch = if advance {
        clock.begin_new_epoch().unwrap()
    } else {
        clock.epoch()
    };
    clock
        .bind(ClockAnchor {
            epoch,
            domain: ClockDomain::Capture,
            stream_sample: stream_base,
            song_sample: 0,
            drift_ppm: 0,
            latency: LatencyCalibration::Estimated {
                compensation_samples: 0,
            },
        })
        .unwrap();
    clock
}

/// { 責務: [無音→220 Hz→無音のmic sample列(`count`件、epoch/位置`base`付き)] }
#[allow(clippy::cast_precision_loss, clippy::cast_possible_truncation)]
fn sing(epoch: ClockEpoch, base: u64, count: u64) -> Vec<TimestampedMicrophoneSample> {
    (0..count)
        .map(|offset| TimestampedMicrophoneSample {
            epoch,
            stream_sample: base + offset,
            sample: if (9_600..33_600).contains(&offset) {
                (0.3 * (std::f64::consts::TAU * 220.0 * offset as f64 / 48_000.0).sin()) as f32
            } else {
                0.0
            },
        })
        .collect()
}

/// {
///   責務: [`Rig`: mockマイク・時計の記録・Controllerをまとめる]
///   フィールド: [host, controller, mic, epochs: 切り替えで作った時計のepoch(古い順)]
/// }
struct Rig {
    host: KaraokeSessionHost,
    controller: KaraokeSessionController,
    mic: Arc<QueueMic>,
    epochs: Arc<Mutex<Vec<ClockEpoch>>>,
}

/// {
///   責務: [`rig`: mockマイクで採点を接続したControllerを作る]
///   引数: [host, stream_base: song 0に対応するcapture位置, mic_fails: マイクを開けない]
///   戻り値: [`Rig`]
/// }
fn rig(host: KaraokeSessionHost, stream_base: u64, mic_fails: bool) -> Rig {
    let mic = Arc::new(QueueMic {
        queue: Mutex::new(VecDeque::new()),
    });
    let epochs = Arc::new(Mutex::new(Vec::new()));
    let (open_mic, record) = (Arc::clone(&mic), Arc::clone(&epochs));
    let provider = WorkerLiveProvider::new(
        move |_snapshot: &SessionSnapshot| {
            if mic_fails {
                return Err("no microphone".to_owned());
            }
            let clock = anchored(ClockSession::default(), false, stream_base);
            let estimator = YinEstimator::new(YinConfig::default()).unwrap();
            let scoring = ScoringSession::new(
                &notes(),
                ScoringConfig::default(),
                estimator.version(),
                clock.epoch(),
            )
            .map_err(|_| "scoring".to_owned())?;
            Ok(LiveParts {
                scorer: LiveScorer::new(estimator, scoring),
                source: Arc::clone(&open_mic),
                clock,
            })
        },
        move |_snapshot: &SessionSnapshot, previous: &ClockSession| {
            let next = anchored(previous.clone(), true, stream_base);
            record.lock().unwrap().push(next.epoch());
            Ok(next)
        },
        WorkerConfig {
            tick: Duration::from_millis(2),
            chunk: 256,
            max_samples_per_tick: 4_000,
        },
    );
    let controller =
        KaraokeSessionController::new(host.clone(), Arc::new(OneSong), Arc::new(FreeLeases))
            .with_live_scoring(Arc::new(provider));
    Rig {
        host,
        controller,
        mic,
        epochs,
    }
}

/// { 責務: [コマンドを現在のrevisionで送り、結果のsnapshotを返す] }
fn command(host: &KaraokeSessionHost, session: Uuid, command: KaraokeCommand) -> SessionSnapshot {
    let current = host.snapshot(session).unwrap();
    host.execute(CommandEnvelope {
        core_instance_id: current.core_instance_id,
        session_id: session,
        command_id: Uuid::new_v4(),
        expected_revision: current.state_revision,
        command,
    })
    .unwrap()
    .snapshot
}

/// { 責務: [pumpしながら条件を最大5秒待つ] }
fn pump_until(rig: &Rig, session: Uuid, mut done: impl FnMut(&LiveScoreView) -> bool) -> bool {
    let end = Instant::now() + Duration::from_secs(5);
    while Instant::now() < end {
        rig.controller.pump();
        if rig.host.live_score(session).is_some_and(|v| done(&v)) {
            return true;
        }
        std::thread::sleep(Duration::from_millis(5));
    }
    false
}

/// { 責務: [Playを送りpumpしてworkerを新epochへ切り替え、そのepochを返す] }
fn start_playing(rig: &Rig, session: Uuid) -> ClockEpoch {
    command(&rig.host, session, KaraokeCommand::Play);
    rig.controller.pump();
    let epochs = rig.epochs.lock().unwrap();
    *epochs.last().expect("Playで時計が切り替わる")
}

/// { 責務: [GETで応答JSONを取る] }
async fn get_session(router: &axum::Router, session: Uuid) -> Value {
    let response = router
        .clone()
        .oneshot(
            Request::builder()
                .uri(format!("/karaoke-sessions/{session}"))
                .header("x-open-karaoke-api-version", "1")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::OK);
    let bytes = to_bytes(response.into_body(), 1_048_576).await.unwrap();
    serde_json::from_slice(&bytes).unwrap()
}

#[tokio::test]
async fn pitch_frames_reach_the_snapshot_and_the_get_response_then_the_result_is_final() {
    let state = AppState::new();
    let rig = rig(state.karaoke_host(), 0, false);
    let router = app(state);
    let session = rig
        .controller
        .start(Uuid::new_v4(), ScoringMode::WholeSong)
        .unwrap()
        .session_id;
    let before = get_session(&router, session).await;
    assert_eq!(before["live_score"]["status"], "active");
    assert_eq!(before["live_score"]["latest_frame"], Value::Null);

    let epoch = start_playing(&rig, session);
    rig.mic.queue.lock().unwrap().extend(sing(epoch, 0, 40_000));
    assert!(
        pump_until(&rig, session, |v| v
            .latest_frame
            .is_some_and(|f| f.outcome == "accepted" && f.f0_hz.is_some())),
        "音程frameがsnapshotへ載る"
    );
    let body = get_session(&router, session).await;
    assert_eq!(body["state"], "playing", "既存のsnapshotの形は保たれる");
    assert!(body["live_score"]["latest_frame"]["f0_hz"].is_number());
    assert_eq!(body["live_score"]["eligible"], true);

    command(&rig.host, session, KaraokeCommand::Stop);
    rig.controller.pump();
    let finished = get_session(&router, session).await;
    assert_eq!(finished["live_score"]["status"], "finished");
    assert_eq!(finished["live_score"]["result"]["finality"], "final");
    assert!(finished["live_score"]["result"]["result"]["frames"]["accepted"].as_u64() > Some(0));
}

#[test]
fn a_seek_downgrades_the_eligibility_so_the_result_is_provisional() {
    let rig = rig(KaraokeSessionHost::new(Uuid::new_v4()), 0, false);
    let session = rig
        .controller
        .start(Uuid::new_v4(), ScoringMode::WholeSong)
        .unwrap()
        .session_id;
    start_playing(&rig, session);
    command(&rig.host, session, KaraokeCommand::Seek { song_sample: 0 });
    command(&rig.host, session, KaraokeCommand::Stop);
    rig.controller.pump();
    let view = rig.host.live_score(session).unwrap();
    assert_eq!(view.status, LiveScoringStatus::Finished);
    let result = view.result.unwrap();
    assert_eq!(
        serde_json::to_value(result.finality).unwrap(),
        "provisional"
    );
}

#[test]
fn pre_roll_frames_are_not_scored_or_credited() {
    // 曲の先頭はcapture位置20_000。それより前のframeはPreRoll。
    let rig = rig(KaraokeSessionHost::new(Uuid::new_v4()), 20_000, false);
    let session = rig
        .controller
        .start(Uuid::new_v4(), ScoringMode::WholeSong)
        .unwrap()
        .session_id;
    let epoch = start_playing(&rig, session);
    rig.mic.queue.lock().unwrap().extend(sing(epoch, 0, 15_000));
    assert!(pump_until(&rig, session, |v| {
        v.latest_frame
            .is_some_and(|f| f.outcome == "pre_roll" && f.fresh_samples == 0)
    }));
    command(&rig.host, session, KaraokeCommand::Stop);
    rig.controller.pump();
    let result = rig.host.live_score(session).unwrap().result.unwrap().result;
    assert_eq!(result.frames.accepted, 0, "PreRollは採点に入らない");
}

#[test]
fn frames_from_an_old_epoch_are_excluded() {
    let rig = rig(KaraokeSessionHost::new(Uuid::new_v4()), 0, false);
    let session = rig
        .controller
        .start(Uuid::new_v4(), ScoringMode::WholeSong)
        .unwrap()
        .session_id;
    let old = ClockSession::default().epoch();
    start_playing(&rig, session);
    // 切り替え前のepochのPCMだけが残っている。
    rig.mic.queue.lock().unwrap().extend(sing(old, 0, 20_000));
    assert!(pump_until(&rig, session, |v| {
        v.latest_frame
            .is_some_and(|f| f.outcome == "stale_epoch_dropped")
    }));
    command(&rig.host, session, KaraokeCommand::Stop);
    rig.controller.pump();
    let result = rig.host.live_score(session).unwrap().result.unwrap().result;
    assert_eq!(result.frames.accepted, 0);
}

#[tokio::test]
async fn a_microphone_failure_keeps_playing_without_scoring() {
    let state = AppState::new();
    let rig = rig(state.karaoke_host(), 0, true);
    let router = app(state);
    let session = rig
        .controller
        .start(Uuid::new_v4(), ScoringMode::WholeSong)
        .unwrap()
        .session_id;
    let ready = get_session(&router, session).await;
    assert_eq!(ready["state"], "ready");
    assert_eq!(ready["live_score"]["status"], "unavailable");
    assert_eq!(ready["live_score"]["eligible"], false);
    assert_eq!(ready["live_score"]["reason"], "microphone_unavailable");

    command(&rig.host, session, KaraokeCommand::Play);
    assert!(rig.controller.pump(), "貸出は保たれ再生は続く");
    let playing = get_session(&router, session).await;
    assert_eq!(playing["state"], "playing");
    assert_eq!(playing["live_score"]["status"], "unavailable");
    assert_eq!(playing["live_score"]["result"], Value::Null);
}
