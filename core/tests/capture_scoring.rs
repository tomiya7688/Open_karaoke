//! Tests for the opt-in capture-anchor scoring wiring (Issue #107). The microphone is a fake
//! synthetic sine and the output is a mock. No accuracy, latency or real-device claim is made.

#![allow(clippy::doc_markdown)] // JSON風宣言コメントがsnake_caseのフィールド名を含む

use std::{
    collections::VecDeque,
    sync::{
        Arc, Mutex,
        atomic::{AtomicUsize, Ordering},
    },
    time::{Duration, Instant},
};

use open_karaoke_core::{
    audio_clock::ClockEpoch,
    audio_engine::{AudioIo, TimestampedMicrophoneSample},
    karaoke_controller::{
        DeviceLease, DeviceLeaseProvider, KaraokeSessionController, PreparedSong, SongSource,
    },
    karaoke_runtime::{
        CaptureMicrophone, MicrophoneOpener, PlaybackDevice, PlaybackDeviceOpener,
        UnimplementedMicrophone, build_controller_with_scoring, capture_scoring_provider,
        parse_live_scoring,
    },
    karaoke_session::{
        ClockQuality, CommandEnvelope, KaraokeCommand, ScoringMode, SessionSnapshot,
    },
    karaoke_session_api::KaraokeSessionHost,
    live_scoring::{LiveScoreView, LiveScoringStatus, MicrophoneSource},
    live_worker::WorkerConfig,
    song_data::{Note, NotesDocument},
    song_library::{ImportControl, SongLibrary},
};
use uuid::Uuid;

#[path = "support/song_export.rs"]
mod fixture;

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

/// {
///   責務: [`FakeMic`: 現在の世代を覚え、合成サイン波を返すfakeマイク]
///   フィールド: [queue: 未読sample, epoch: 現在の世代]
/// }
#[derive(Default)]
struct FakeMic {
    queue: Arc<Mutex<VecDeque<TimestampedMicrophoneSample>>>,
    epoch: Arc<Mutex<Option<ClockEpoch>>>,
}

impl MicrophoneSource for FakeMic {
    /// { 責務: [`read`: queueの先頭から読む] 引数: [output] 戻り値: [読んだ件数] }
    fn read(&self, output: &mut [TimestampedMicrophoneSample]) -> usize {
        let mut queue = self.queue.lock().unwrap();
        let count = output.len().min(queue.len());
        for slot in &mut output[..count] {
            *slot = queue.pop_front().unwrap();
        }
        count
    }
}

impl CaptureMicrophone for FakeMic {
    /// { 責務: [`restart`: 世代を記録し、capture位置0を返す] 引数: [epoch] 戻り値: [0] }
    fn restart(&self, epoch: ClockEpoch) -> Result<u64, String> {
        *self.epoch.lock().unwrap() = Some(epoch);
        Ok(0)
    }
}

/// {
///   責務: [`FakeOpener`: fakeマイクを開き、開いた回数を数える]
///   フィールド: [opens: 回数, mic: 共有するqueueと世代]
/// }
#[derive(Default)]
struct FakeOpener {
    opens: AtomicUsize,
    mic: FakeMic,
}

impl MicrophoneOpener for FakeOpener {
    type Source = FakeMic;

    /// { 責務: [`open`: 回数を数え、状態を共有するfakeを返す] 引数: [] 戻り値: [`FakeMic`] }
    fn open(&self) -> Result<FakeMic, String> {
        self.opens.fetch_add(1, Ordering::SeqCst);
        Ok(FakeMic {
            queue: Arc::clone(&self.mic.queue),
            epoch: Arc::clone(&self.mic.epoch),
        })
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
fn pump_until(
    controller: &KaraokeSessionController,
    host: &KaraokeSessionHost,
    session: Uuid,
    done: impl Fn(&LiveScoreView) -> bool,
) -> bool {
    let end = Instant::now() + Duration::from_secs(5);
    while Instant::now() < end {
        controller.pump();
        if host.live_score(session).is_some_and(|view| done(&view)) {
            return true;
        }
        std::thread::sleep(Duration::from_millis(5));
    }
    false
}

/// {
///   責務: [有効化した接続で、anchorを結んだ採点結果が返り、遅延Unknownのため暫定になることを検証する]
/// }
#[test]
fn enabled_capture_scoring_returns_a_provisional_score() {
    let host = KaraokeSessionHost::new(Uuid::new_v4());
    let opener = Arc::new(FakeOpener::default());
    let provider = capture_scoring_provider(
        |_| Ok(notes()),
        Arc::clone(&opener),
        WorkerConfig {
            tick: Duration::from_millis(2),
            chunk: 256,
            max_samples_per_tick: 4_000,
        },
    );
    let controller =
        KaraokeSessionController::new(host.clone(), Arc::new(OneSong), Arc::new(FreeLeases))
            .with_live_scoring(provider);
    let session = controller
        .start(Uuid::new_v4(), ScoringMode::WholeSong)
        .unwrap()
        .session_id;
    assert_eq!(opener.opens.load(Ordering::SeqCst), 1);
    let ready_epoch = opener.mic.epoch.lock().unwrap().unwrap();

    command(&host, session, KaraokeCommand::Play);
    controller.pump();
    let epoch = opener.mic.epoch.lock().unwrap().unwrap();
    assert_ne!(epoch, ready_epoch, "再生開始でanchorを結び直す");
    opener
        .mic
        .queue
        .lock()
        .unwrap()
        .extend(sing(epoch, 0, 40_000));
    assert!(pump_until(&controller, &host, session, |view| {
        view.latest_frame.is_some_and(|frame| {
            frame.outcome == "accepted"
                && frame.f0_hz.is_some()
                && frame.latency == ClockQuality::Unknown
        })
    }));

    command(&host, session, KaraokeCommand::Stop);
    controller.pump();
    let view = host.live_score(session).unwrap();
    assert_eq!(view.status, LiveScoringStatus::Finished);
    let result = view.result.unwrap();
    assert!(result.result.frames.accepted > 0);
    assert_eq!(
        serde_json::to_value(result.finality).unwrap(),
        "provisional"
    );
}

/// { 責務: [開くだけの出力mock] }
struct Output(AudioIo);
impl PlaybackDevice for Output {
    fn audio(&self) -> AudioIo {
        self.0.clone()
    }
    fn play(&self) -> Result<(), String> {
        Ok(())
    }
    fn pause(&self) -> Result<(), String> {
        Ok(())
    }
}

/// { 責務: [出力mockを開く] }
struct Outputs;
impl PlaybackDeviceOpener for Outputs {
    fn open(&self) -> Result<Box<dyn PlaybackDevice>, String> {
        Ok(Box::new(Output(
            AudioIo::new(48_000).map_err(|error| error.to_string())?,
        )))
    }
}

/// {
///   責務: [実ライブラリの本番組み立てで1曲を開始し、直後の`live_score`を返す]
///   引数: [enabled, microphone]
///   戻り値: [`Option<LiveScoreView>`]
/// }
fn start_built<M: MicrophoneOpener>(enabled: bool, microphone: Arc<M>) -> Option<LiveScoreView> {
    let root = tempfile::tempdir().unwrap();
    let artifacts = root.path().join("artifacts");
    let library = SongLibrary::open(&artifacts, root.path().join("songs")).unwrap();
    let (source, export) = fixture::build(&artifacts);
    let job = serde_json::from_value(source).unwrap();
    library
        .import(&job, &ImportControl::default(), |_, _| {})
        .unwrap();
    let song = Uuid::parse_str(export["bundle"]["song"]["song_id"].as_str().unwrap()).unwrap();
    let host = KaraokeSessionHost::new(Uuid::new_v4());
    let controller = build_controller_with_scoring(
        host.clone(),
        library,
        Arc::new(Outputs),
        enabled,
        microphone,
    );
    let session = controller
        .start(song, ScoringMode::WholeSong)
        .unwrap()
        .session_id;
    host.live_score(session)
}

#[test]
fn disabled_wiring_never_touches_the_microphone() {
    let opener = Arc::new(FakeOpener::default());
    assert_eq!(start_built(false, Arc::clone(&opener)), None);
    assert_eq!(opener.opens.load(Ordering::SeqCst), 0);
}

#[test]
fn enabled_wiring_opens_the_microphone_with_the_library_notes() {
    let opener = Arc::new(FakeOpener::default());
    let view = start_built(true, Arc::clone(&opener)).unwrap();
    assert_eq!(view.status, LiveScoringStatus::Active);
    assert_eq!(opener.opens.load(Ordering::SeqCst), 1);
}

#[test]
fn enabled_without_a_real_microphone_is_unavailable() {
    let view = start_built(true, Arc::new(UnimplementedMicrophone)).unwrap();
    assert_eq!(view.status, LiveScoringStatus::Unavailable);
}

#[test]
fn the_setting_is_disabled_unless_explicitly_one() {
    assert_eq!(parse_live_scoring(None), Ok(false));
    assert_eq!(parse_live_scoring(Some("0")), Ok(false));
    assert_eq!(parse_live_scoring(Some("1")), Ok(true));
    assert!(parse_live_scoring(Some("true")).is_err());
}
