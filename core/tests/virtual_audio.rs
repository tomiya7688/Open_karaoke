#![allow(clippy::doc_markdown)] // JSON風宣言コメントとPulseAudio等の固有名
//! Linux virtual-device tests (feature `virtual-audio`, run with `-- --ignored`).
//!
//! They need a running PulseAudio with a 48 kHz null sink as the default sink and its monitor as the
//! default source, and ALSA's default PCM routed to PulseAudio (`scripts/virtual_audio_env.sh`).
//! The null sink has no hardware: callback threads, queues and sample counters are real, but the
//! latency and the capture/output clock relation are virtual. These tests make no latency claim.

#![cfg(all(target_os = "linux", feature = "virtual-audio"))]

use std::{
    sync::Arc,
    time::{Duration, Instant},
};

use open_karaoke_core::{
    audio_clock::{ClockAnchor, ClockDomain, ClockSession, LatencyCalibration},
    audio_device::{AudioDeviceStreams, WasapiMode, enumerate_devices},
    audio_engine::{AudioIo, TimestampedMicrophoneSample},
    karaoke_controller::{
        DeviceLease, DeviceLeaseProvider, KaraokeSessionController, PreparedSong, SongSource,
    },
    karaoke_session::{CommandEnvelope, EventOrigin, KaraokeCommand, ScoringMode},
    karaoke_session_api::KaraokeSessionHost,
    live_scoring::LiveScorer,
    live_worker::{LiveWorker, WorkerConfig},
    scoring::{
        ScoringConfig, ScoringSession,
        estimator::{PitchEstimator, YinConfig, YinEstimator},
    },
    song_data::{Note, NotesDocument},
};
use uuid::Uuid;

const RATE: u64 = 48_000;
const RATE_FRAMES: usize = 48_000;

/// { 責務: [曲長だけを返す曲源] }
struct OneSong;
impl SongSource for OneSong {
    fn open(&self, _id: Uuid) -> Result<PreparedSong, String> {
        Ok(PreparedSong {
            duration_samples: RATE * 10,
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

/// { 責務: [既定の仮想デバイスを開き、マイクと出力を動かして`AudioIo`を返す] }
fn open_default() -> (AudioDeviceStreams, AudioIo) {
    let streams = AudioDeviceStreams::open(None, None, WasapiMode::Shared, RATE_FRAMES * 10)
        .expect("virtual devices (see scripts/virtual_audio_env.sh)");
    assert!(
        streams.has_microphone(),
        "the monitor source must be the default microphone"
    );
    let audio = streams.audio();
    (streams, audio)
}

/// { 責務: [出力が空になるまで(上限付きで)待ち、その間に溜まったmicを全部読む] }
fn drain(audio: &AudioIo, until: Duration) -> Vec<TimestampedMicrophoneSample> {
    let end = Instant::now() + until;
    let mut all = Vec::new();
    let mut buffer = vec![
        TimestampedMicrophoneSample {
            epoch: audio.clock_epoch(),
            stream_sample: 0,
            sample: 0.0,
        };
        4096
    ];
    while Instant::now() < end {
        let count = audio.read_microphone_timestamped(&mut buffer);
        all.extend_from_slice(&buffer[..count]);
        std::thread::sleep(Duration::from_millis(5));
    }
    all
}

#[test]
#[ignore = "needs the virtual PulseAudio devices"]
fn virtual_devices_are_enumerated_at_48khz() {
    let devices = enumerate_devices().expect("enumerate");
    assert!(devices.iter().any(|d| d.supports_48khz), "{devices:?}");
    assert!(devices.iter().any(|d| d.is_default), "{devices:?}");
}

#[test]
#[ignore = "needs the virtual PulseAudio devices"]
#[allow(clippy::cast_precision_loss, clippy::cast_possible_truncation)]
fn clicks_through_the_real_callbacks_keep_their_spacing_without_overruns() {
    let (streams, audio) = open_default();
    streams.start_microphone().unwrap();
    // 出力: 0.5秒ごとに16 sampleのクリックを4回。
    let mut frames = vec![[0.0_f32; 2]; RATE_FRAMES * 3];
    for index in 1..=4_usize {
        for offset in 0..16 {
            frames[index * (RATE_FRAMES / 2) + offset] = [0.9, 0.9];
        }
    }
    assert_eq!(audio.enqueue_stereo(&frames).unwrap(), frames.len());
    streams.play().unwrap();
    let captured = drain(&audio, Duration::from_millis(4_500));
    let counters = audio.counters();
    assert!(
        !counters.output_device_error && !counters.input_device_error,
        "{counters:?}"
    );
    assert_eq!(
        counters.input_overrun_frames, 0,
        "mic ring overran: {counters:?}"
    );
    // クリックの立上り(静かな状態から0.3超へ)を拾う。
    let mut onsets = Vec::new();
    let mut quiet_since = 0_u64;
    for sample in &captured {
        if sample.sample.abs() > 0.3 {
            if sample.stream_sample.saturating_sub(quiet_since) > 4_800 || onsets.is_empty() {
                onsets.push(sample.stream_sample);
            }
            quiet_since = sample.stream_sample;
        }
    }
    assert_eq!(onsets.len(), 4, "clicks seen: {onsets:?}");
    for pair in onsets.windows(2) {
        let spacing = pair[1] - pair[0];
        // 仮想sinkでも途中で欠落・重複が無ければ、出力した間隔と数sample以内で一致する。
        assert!(
            spacing.abs_diff(24_000) <= 16,
            "spacing {spacing} in {onsets:?}"
        );
    }
    // 取り込んだsample位置は欠落なく連続している(欠落frameも数える設計の確認)。
    assert!(
        captured
            .windows(2)
            .all(|w| w[1].stream_sample == w[0].stream_sample + 1)
    );
}

/// { 責務: [曲内のsample位置`song`が出力で提示されたoutput sample位置を、直近の提示timestampから求める] }
fn output_of(audio: &AudioIo, song: u64) -> u64 {
    let ts = audio.playback_timestamp().expect("a presented timestamp");
    ts.output_sample + song - ts.song_sample
}

/// { 責務: [出力の提示がsong位置`song`に達するまで(上限付きで)待つ] }
fn wait_presented(audio: &AudioIo, song: u64) {
    let end = Instant::now() + Duration::from_secs(8);
    while Instant::now() < end {
        if audio
            .playback_timestamp()
            .is_some_and(|ts| ts.song_sample >= song)
        {
            return;
        }
        std::thread::sleep(Duration::from_millis(5));
    }
    panic!("playback did not reach song sample {song}");
}

/// 仮想ループでの較正手順(実機のloopback較正の手順と同じ形。ただし遅延は仮想で、実測の主張はしない):
/// 1) 曲位置4800にクリックを置いて再生し、録音上の位置Cとoutput位置Oの差Dを得る。
/// 2) 以後、曲位置sのmic上の位置を O(s)+D で決め、その時計でworkerに採点させる。
#[allow(
    clippy::cast_precision_loss,
    clippy::cast_possible_truncation,
    clippy::cast_possible_wrap,
    clippy::cast_sign_loss,
    clippy::too_many_lines
)]
fn scored_note(anchor_shift: i64) -> (u64, open_karaoke_core::scoring::NoteScore) {
    let (streams, audio) = open_default();
    streams.start_microphone().unwrap();
    let epoch = audio.clock_epoch();
    // 曲: [0, 48000) 較正(4800にクリック) / [48000, 144000) 無音→A3の音→無音。ノートは[57600, 81600)。
    let mut click_frames = vec![[0.0_f32; 2]; RATE_FRAMES];
    for offset in 0..16 {
        click_frames[4_800 + offset] = [0.9, 0.9];
    }
    audio.enqueue_stereo_at(epoch, 0, &click_frames).unwrap();
    streams.play().unwrap();
    wait_presented(&audio, RATE - 1);
    let captured = drain(&audio, Duration::from_millis(300));
    let click_capture = captured
        .iter()
        .find(|s| s.sample.abs() > 0.3)
        .expect("click captured")
        .stream_sample;
    let click_output = output_of(&audio, 4_800);
    let delay = click_capture as i64 - click_output as i64; // 録音位置 - 出力位置 (D)

    let mut tone = vec![[0.0_f32; 2]; RATE_FRAMES * 2];
    for offset in 0..24_000_usize {
        let value =
            (0.3 * (std::f64::consts::TAU * 220.0 * offset as f64 / RATE as f64).sin()) as f32;
        tone[9_600 + offset] = [value, value];
    }
    audio.enqueue_stereo_at(epoch, RATE, &tone).unwrap();
    wait_presented(&audio, RATE * 3 - 1);
    // 以後のmicはringに溜まっている(まだworkerは読んでいない)。anchorは較正のDで決める。
    // 音の区間自身の提示対応から曲位置0を外挿する(較正区間との間は出力が空で、対応は連続しない)。
    // 採点するノートは音の区間にあるため、この区間の対応で結べばよい。
    let song_zero_output = output_of(&audio, 0);
    let song_zero_capture = (song_zero_output as i64 + delay + anchor_shift) as u64;
    let mut clock = ClockSession::default();
    assert_eq!(
        clock.epoch(),
        epoch,
        "AudioIo and ClockSession must start in the same epoch"
    );
    clock
        .bind(ClockAnchor {
            epoch,
            domain: ClockDomain::Capture,
            stream_sample: song_zero_capture,
            song_sample: 0,
            drift_ppm: 0,
            latency: LatencyCalibration::Unknown,
        })
        .unwrap();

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
    let notes = NotesDocument {
        format_version: 1,
        analysis_version: 1,
        notes: vec![Note {
            id: "a3".to_owned(),
            start_sample: 57_600,
            end_sample: 81_600,
            midi_note: 57,
            pitch_confidence: Some(0.9),
            lyric_segment_id: None,
        }],
    };
    let estimator = YinEstimator::new(YinConfig::default()).unwrap();
    let session =
        ScoringSession::new(&notes, ScoringConfig::default(), estimator.version(), epoch).unwrap();
    let worker = LiveWorker::spawn(
        LiveScorer::new(estimator, session),
        Arc::new(audio.clone()),
        host,
        clock,
        EventOrigin {
            core_instance_id: instance,
            session_id: playing.session_id,
            epoch: playing.transport_epoch,
        },
        WorkerConfig {
            tick: Duration::from_millis(5),
            chunk: 512,
            max_samples_per_tick: 8_000,
        },
    )
    .unwrap();
    let end = Instant::now() + Duration::from_secs(8);
    while Instant::now() < end && worker.stats().report.fresh_samples == 0 {
        std::thread::sleep(Duration::from_millis(10));
    }
    std::thread::sleep(Duration::from_millis(500));
    let stats = worker.stats();
    assert!(
        stats.report.frames > 0 && stats.report.fresh_samples > 0,
        "{stats:?}"
    );
    let result = worker
        .finish(open_karaoke_core::karaoke_session::ScoreEligibility::WholeSong)
        .expect("worker alive")
        .result;
    drop(streams);
    (stats.report.fresh_samples, result.notes[0].clone())
}

/// { 責務: [較正どおりに結んだ時、ノート区間に歌が載って音程が合う(精度・遅延の主張ではない)] }
#[test]
#[ignore = "needs the virtual PulseAudio devices"]
fn live_worker_scores_a_note_through_the_virtual_loop_after_a_click_calibration() {
    let (fresh, note) = scored_note(0);
    assert!(fresh > 0, "the worker credited nothing");
    assert!(note.coverage > 0.5, "note was not covered: {note:?}");
    assert!(
        note.pitch.as_ref().is_some_and(|p| p.score > 0.9),
        "pitch off: {note:?}"
    );
}

/// { 責務: [対照: anchorを1秒ずらすと同じ録音でもノートを歌ったことにならない(上のテストが位置合わせを検査している証拠)] }
#[test]
#[ignore = "needs the virtual PulseAudio devices"]
fn a_mis_anchored_clock_does_not_score_the_note() {
    let (_, note) = scored_note(i64::from(48_000_i32));
    assert!(
        note.coverage < 0.1,
        "a one second shift must not cover the note: {note:?}"
    );
}
