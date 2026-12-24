//! Tests for Issue #107 slice 107.3b (production wiring of the karaoke session controller).
//!
//! A real `SongLibrary` (registered through the same synthetic export as `song_import.rs`) and a
//! mock output device are used: the audio callback is simulated with `AudioIo::render_mock`, so
//! no sound device is needed. Latency, audibility and real hardware are NOT covered here.

#![allow(clippy::doc_markdown)] // JSON-style declaration comments name snake_case fields

#[path = "support/song_export.rs"]
mod fixture;

use std::{
    fs,
    path::PathBuf,
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, AtomicUsize, Ordering},
    },
    time::{Duration, Instant},
};

use open_karaoke_core::{
    Job,
    audio_engine::AudioIo,
    karaoke_controller::{ControllerError, KaraokeSessionController},
    karaoke_runtime::{
        AudioDeviceLeaseProvider, LibrarySongSource, PlaybackDevice, PlaybackDeviceOpener,
        build_controller,
    },
    karaoke_session::{
        CommandEnvelope, KaraokeCommand, KaraokeState, PositionSource, ScoringMode, SessionSnapshot,
    },
    karaoke_session_api::KaraokeSessionHost,
    song_library::{ImportControl, SongLibrary},
};
use uuid::Uuid;

/// フィクスチャの曲長(48kHz sample)。
const DURATION: u64 = 128;

/// {
///   責務: [`MockDevice`: callbackをテストが手で回す出力デバイス]
///   フィールド: [audio: queueと状態の共有口]
/// }
struct MockDevice {
    audio: AudioIo,
}

impl PlaybackDevice for MockDevice {
    /// {
    ///   責務: [`audio`: 共有口を返す]
    ///   処理: [1: cloneする]
    ///   引数: []
    ///   戻り値: [`AudioIo`]
    /// }
    fn audio(&self) -> AudioIo {
        self.audio.clone()
    }

    /// {
    ///   責務: [`play`: playingを立てる]
    ///   処理: [1: set_playing(true)]
    ///   引数: []
    ///   戻り値: [`Result<(), String>`]
    /// }
    fn play(&self) -> Result<(), String> {
        self.audio.set_playing(true);
        Ok(())
    }

    /// {
    ///   責務: [`pause`: playingを下ろす]
    ///   処理: [1: set_playing(false)]
    ///   引数: []
    ///   戻り値: [`Result<(), String>`]
    /// }
    fn pause(&self) -> Result<(), String> {
        self.audio.set_playing(false);
        Ok(())
    }
}

/// {
///   責務: [`MockOpener`: mockデバイスを開くopener。開いたAudioIoをテストへ公開し、開けない状況も作れる]
///   フィールド: [last: 直近に開いたAudioIo, opens: 開いた回数, fail: trueなら開けない]
/// }
#[derive(Default)]
struct MockOpener {
    last: Mutex<Option<AudioIo>>,
    opens: AtomicUsize,
    fail: AtomicBool,
}

impl MockOpener {
    /// {
    ///   責務: [`audio`: 直近に開いたデバイスのAudioIoを返す]
    ///   処理: [1: lockして取り出す]
    ///   引数: []
    ///   戻り値: [`AudioIo`: 未オープンならpanic(テストの前提違反)]
    /// }
    fn audio(&self) -> AudioIo {
        self.last
            .lock()
            .unwrap()
            .clone()
            .expect("device was opened")
    }
}

impl PlaybackDeviceOpener for MockOpener {
    /// {
    ///   責務: [`open`: mockデバイスを作る(failなら失敗)]
    ///   処理: [1: failを確認 2: AudioIoを作って記録し返す]
    ///   引数: []
    ///   戻り値: [`Result<Box<dyn PlaybackDevice>, String>`]
    /// }
    fn open(&self) -> Result<Box<dyn PlaybackDevice>, String> {
        if self.fail.load(Ordering::SeqCst) {
            return Err("No output audio device found".to_owned());
        }
        let audio = AudioIo::new(48_000).map_err(|error| error.to_string())?;
        *self.last.lock().unwrap() = Some(audio.clone());
        self.opens.fetch_add(1, Ordering::SeqCst);
        Ok(Box::new(MockDevice { audio }))
    }
}

/// {
///   責務: [`Env`: 実ライブラリ・mock出力・controllerをまとめる]
///   フィールド: [_root: 一時領域, songs: 公開先, library, host, controller, opener, instance, song: 登録済みの曲ID]
/// }
struct Env {
    _root: tempfile::TempDir,
    songs: PathBuf,
    library: SongLibrary,
    host: KaraokeSessionHost,
    controller: KaraokeSessionController,
    opener: Arc<MockOpener>,
    instance: Uuid,
    song: Uuid,
}

/// {
///   責務: [`env`: 曲を1つ登録した環境を作る]
///   処理: [1: 一時領域にライブラリを開く 2: 合成exportを登録する 3: 本番と同じ`build_controller`で組み立てる]
///   引数: []
///   戻り値: [`Env`]
/// }
fn env() -> Env {
    let root = tempfile::tempdir().unwrap();
    let artifacts = root.path().join("artifacts");
    let songs = root.path().join("songs");
    let library = SongLibrary::open(&artifacts, &songs).unwrap();
    let (source, export) = fixture::build(&artifacts);
    let job: Job = serde_json::from_value(source).unwrap();
    library
        .import(&job, &ImportControl::default(), |_, _| {})
        .unwrap();
    let song = Uuid::parse_str(export["bundle"]["song"]["song_id"].as_str().unwrap()).unwrap();
    let instance = Uuid::new_v4();
    let host = KaraokeSessionHost::new(instance);
    let opener = Arc::new(MockOpener::default());
    let controller = build_controller(host.clone(), library.clone(), opener.clone());
    Env {
        _root: root,
        songs,
        library,
        host,
        controller,
        opener,
        instance,
        song,
    }
}

/// {
///   責務: [`send`: 現revisionでコマンドを送り成功を要求する]
///   処理: [1: 現snapshotを読む 2: 封筒を作って実行する]
///   引数: [env, command]
///   戻り値: [`SessionSnapshot`: 結果]
/// }
fn send(env: &Env, session: Uuid, command: KaraokeCommand) -> SessionSnapshot {
    let current = env.host.snapshot(session).unwrap();
    env.host
        .execute(CommandEnvelope {
            core_instance_id: env.instance,
            session_id: session,
            command_id: Uuid::new_v4(),
            expected_revision: current.state_revision,
            command,
        })
        .unwrap()
        .snapshot
}

/// {
///   責務: [`advance_until`: callbackを模擬して少しずつ描画し、controllerを駆動しながら条件を待つ]
///   処理: [1: pump 2: 4frame描画(実PCMが無ければ無音で位置は進まない) 3: 条件が成り立てばその状態を返す。2秒で失敗]
///   引数: [env, session, done: 終了条件]
///   戻り値: [`SessionSnapshot`: 条件を満たした状態]
/// }
fn advance_until(
    env: &Env,
    session: Uuid,
    done: impl Fn(&SessionSnapshot) -> bool,
) -> SessionSnapshot {
    let started = Instant::now();
    loop {
        env.controller.pump();
        if let Some(audio) = env.opener.last.lock().unwrap().clone() {
            audio.render_mock(&mut [0.0; 8], 2);
        }
        let snapshot = env.host.snapshot(session).unwrap();
        if done(&snapshot) {
            return snapshot;
        }
        assert!(
            started.elapsed() < Duration::from_secs(2),
            "timed out in {:?} at {}",
            snapshot.state,
            snapshot.position_song_sample
        );
        std::thread::sleep(Duration::from_millis(2));
    }
}

/// R1: 作成 → play → 提示位置が進む → stop → 貸出が返り、次のセッションが作れる。
#[test]
fn r1_create_play_advance_stop_returns_the_lease() {
    let env = env();
    let ready = env
        .controller
        .start(env.song, ScoringMode::WholeSong)
        .unwrap();
    assert_eq!(ready.state, KaraokeState::Ready);
    assert_eq!(ready.duration_samples, DURATION);
    assert!(env.controller.holds_lease());

    let playing = send(&env, ready.session_id, KaraokeCommand::Play);
    assert_eq!(playing.state, KaraokeState::Playing);
    let moved = advance_until(&env, ready.session_id, |s| s.position_song_sample > 0);
    assert_eq!(moved.position_source, PositionSource::Presented);
    assert!(moved.position_song_sample <= DURATION);
    assert!(env.opener.audio().counters().playing);

    send(&env, ready.session_id, KaraokeCommand::Stop);
    assert!(!env.controller.pump());
    assert!(!env.controller.holds_lease());
    assert!(!env.opener.audio().counters().playing);

    // 貸出が返っているので、次のセッションがデバイスを借りられる。
    let again = env
        .controller
        .start(env.song, ScoringMode::Practice)
        .unwrap();
    assert_eq!(again.state, KaraokeState::Ready);
    assert_eq!(env.opener.opens.load(Ordering::SeqCst), 2);
}

/// R2: 曲末まで再生するとfinishedになり、貸出が返る。
#[test]
fn r2_playing_to_the_end_finishes_and_returns_the_lease() {
    let env = env();
    let ready = env
        .controller
        .start(env.song, ScoringMode::WholeSong)
        .unwrap();
    send(&env, ready.session_id, KaraokeCommand::Play);
    let finished = advance_until(&env, ready.session_id, |s| {
        s.state == KaraokeState::Finished
    });
    assert_eq!(finished.position_song_sample, DURATION);
    assert!(!env.controller.holds_lease());
    assert!(!env.opener.audio().counters().playing);
}

/// R3: pauseで出力が止まり位置が固定され、再開すると進む。
#[test]
fn r3_pause_halts_the_output_and_resume_continues() {
    let env = env();
    let ready = env
        .controller
        .start(env.song, ScoringMode::WholeSong)
        .unwrap();
    send(&env, ready.session_id, KaraokeCommand::Play);
    advance_until(&env, ready.session_id, |s| s.position_song_sample >= 8);
    let paused = send(&env, ready.session_id, KaraokeCommand::Pause);
    assert_eq!(paused.state, KaraokeState::Paused);
    assert!(env.controller.pump());
    assert!(!env.opener.audio().counters().playing);
    // 停止中に描画しても位置は進まない。
    env.opener.audio().render_mock(&mut [0.0; 8], 2);
    env.controller.pump();
    assert_eq!(
        env.host
            .snapshot(ready.session_id)
            .unwrap()
            .position_song_sample,
        paused.position_song_sample
    );

    send(&env, ready.session_id, KaraokeCommand::Play);
    let resumed = advance_until(&env, ready.session_id, |s| {
        s.position_song_sample > paused.position_song_sample
    });
    assert!(resumed.position_song_sample > paused.position_song_sample);
    assert!(env.opener.audio().counters().playing);
}

/// R4: 再生中のseekでfeederが新しいclock世代・曲位置から送り直される。
#[test]
fn r4_seek_replaces_the_feeder_at_the_new_position() {
    let env = env();
    let ready = env
        .controller
        .start(env.song, ScoringMode::Practice)
        .unwrap();
    send(&env, ready.session_id, KaraokeCommand::Play);
    advance_until(&env, ready.session_id, |s| s.position_song_sample > 0);
    let before = env.opener.audio().clock_epoch();
    let seeked = send(
        &env,
        ready.session_id,
        KaraokeCommand::Seek { song_sample: 100 },
    );
    assert_eq!(seeked.position_song_sample, 100);
    let after = advance_until(&env, ready.session_id, |s| {
        s.position_source == PositionSource::Presented && s.position_song_sample > 100
    });
    assert!(after.position_song_sample <= DURATION);
    assert!(env.opener.audio().clock_epoch().sequence() > before.sequence());
}

/// R5: 登録の無い曲ではセッションを作らず、デバイスも開かない。
#[test]
fn r5_missing_song_creates_no_session_and_opens_no_device() {
    let env = env();
    let error = env
        .controller
        .start(Uuid::new_v4(), ScoringMode::WholeSong)
        .unwrap_err();
    assert!(matches!(error, ControllerError::SongUnavailable(_)));
    assert_eq!(error.code(), "song_unavailable");
    assert!(env.host.current_snapshot().is_none());
    assert_eq!(env.opener.opens.load(Ordering::SeqCst), 0);
}

/// R6: 伴奏ファイルの欠落・形式不正は、セッションを作る前に拒否される。
#[test]
fn r6_missing_or_invalid_accompaniment_is_rejected_before_a_session_exists() {
    let env = env();
    let path = env
        .songs
        .join(env.song.to_string())
        .join("audio/accompaniment.wav");
    // 同じ大きさの非WAVへ差し替える(公開物の大きさ検査は通り、WAV検査で落ちる)。
    let size = fs::metadata(&path).unwrap().len();
    fs::write(&path, vec![0_u8; usize::try_from(size).unwrap()]).unwrap();
    let invalid = env
        .controller
        .start(env.song, ScoringMode::WholeSong)
        .unwrap_err();
    assert!(matches!(invalid, ControllerError::SongUnavailable(_)));

    fs::remove_file(&path).unwrap();
    let missing = env
        .controller
        .start(env.song, ScoringMode::WholeSong)
        .unwrap_err();
    assert!(matches!(missing, ControllerError::SongUnavailable(_)));
    assert!(env.host.current_snapshot().is_none());
    assert_eq!(env.opener.opens.load(Ordering::SeqCst), 0);
    // 公開物の検査そのもの(SongLibrary)も欠落を拒否している。
    assert!(env.library.accompaniment(env.song).is_err());
}

/// R7: デバイスが占有中なら2つ目のセッションはfailed(device_unavailable)になり、開放後に使える。
#[test]
fn r7_a_leased_device_fails_the_second_session() {
    let first = env();
    let provider = Arc::new(AudioDeviceLeaseProvider::new(
        first.library.clone(),
        first.opener.clone(),
    ));
    // 同じ貸出元を共有する2つ目のcontroller(別host)。
    let second_host = KaraokeSessionHost::new(Uuid::new_v4());
    let second = KaraokeSessionController::new(
        second_host,
        Arc::new(LibrarySongSource::new(first.library.clone())),
        provider.clone(),
    );
    let first_controller = KaraokeSessionController::new(
        first.host.clone(),
        Arc::new(LibrarySongSource::new(first.library.clone())),
        provider,
    );
    let held = first_controller
        .start(first.song, ScoringMode::WholeSong)
        .unwrap();
    assert_eq!(held.state, KaraokeState::Ready);
    let refused = second.start(first.song, ScoringMode::WholeSong).unwrap();
    assert_eq!(refused.state, KaraokeState::Failed);
    assert_eq!(refused.error_code.as_deref(), Some("device_unavailable"));
    assert_eq!(first.opener.opens.load(Ordering::SeqCst), 1);

    send(&first, held.session_id, KaraokeCommand::Stop);
    first_controller.pump();
    let granted = second.start(first.song, ScoringMode::WholeSong).unwrap();
    assert_eq!(granted.state, KaraokeState::Ready);
}

/// R8: デバイスを開けない時はfailed(device_unavailable)になり、貸出を残さない。
#[test]
fn r8_unopenable_device_fails_the_session() {
    let env = env();
    env.opener.fail.store(true, Ordering::SeqCst);
    let failed = env
        .controller
        .start(env.song, ScoringMode::WholeSong)
        .unwrap();
    assert_eq!(failed.state, KaraokeState::Failed);
    assert_eq!(failed.error_code.as_deref(), Some("device_unavailable"));
    assert!(!env.controller.holds_lease());
}

/// R9: stream errorはinterruptedになり貸出を返す。復旧しても自動再生はしない。
#[test]
fn r9_stream_error_interrupts_and_recovery_does_not_autoplay() {
    let env = env();
    let ready = env
        .controller
        .start(env.song, ScoringMode::WholeSong)
        .unwrap();
    send(&env, ready.session_id, KaraokeCommand::Play);
    advance_until(&env, ready.session_id, |s| s.position_song_sample > 0);
    env.opener.audio().mark_output_device_error();
    assert!(!env.controller.pump());
    let interrupted = env.host.snapshot(ready.session_id).unwrap();
    assert_eq!(interrupted.state, KaraokeState::Interrupted);
    assert_eq!(
        interrupted.error_code.as_deref(),
        Some("output_stream_error")
    );
    assert!(!env.controller.holds_lease());

    let recovered = env.controller.recover(ready.session_id).unwrap();
    assert_eq!(recovered.state, KaraokeState::Paused);
    assert_eq!(env.opener.opens.load(Ordering::SeqCst), 2);
    assert!(!env.opener.audio().counters().playing);
    // 復旧後にplayすると、新しいデバイスで中断前の位置から送り直される。
    send(&env, ready.session_id, KaraokeCommand::Play);
    let resumed = advance_until(&env, ready.session_id, |s| {
        s.position_song_sample > recovered.position_song_sample
    });
    assert_eq!(resumed.state, KaraokeState::Playing);
}

/// {
///   責務: [`ramp_frame`: 曲位置ごとに値が異なる伴奏の期待値を作る(順序の照合用)]
///   処理: [1: 位置/256を左、符号反転を右にする(f32で誤差なく表せる)]
///   引数: [position: 曲sample位置(128未満)]
///   戻り値: [`[f32; 2]`: stereoの期待値]
/// }
fn ramp_frame(position: u16) -> [f32; 2] {
    let value = f32::from(position) / 256.0;
    [value, -value]
}

/// {
///   責務: [`write_ramp`: 公開済みの伴奏WAVのPCMを、同じ大きさのまま位置ごとに異なる値へ書き換える]
///   処理: [1: 末尾のdata領域(曲長分)を`ramp_frame`で上書きする]
///   引数: [env]
///   戻り値: []
///   副作用: [一時領域の伴奏ファイルを書き換える]
/// }
fn write_ramp(env: &Env) {
    let path = env
        .songs
        .join(env.song.to_string())
        .join("audio/accompaniment.wav");
    let mut bytes = fs::read(&path).unwrap();
    let start = bytes.len() - usize::try_from(DURATION).unwrap() * 8;
    let pcm = (0..u16::try_from(DURATION).unwrap())
        .flat_map(ramp_frame)
        .flat_map(f32::to_le_bytes);
    for (target, value) in bytes[start..].iter_mut().zip(pcm) {
        *target = value;
    }
    fs::write(&path, bytes).unwrap();
}

/// {
///   責務: [`wait_queued`: feeder threadがqueueへ指定数を積むまで待つ(描画結果を決定的にする)]
///   処理: [1: 占有slot数が一致するまで待つ。2秒で失敗]
///   引数: [audio, frames: 旧世代の残りを含む期待占有数]
///   戻り値: []
/// }
fn wait_queued(audio: &AudioIo, frames: usize) {
    let started = Instant::now();
    while audio.counters().output_queued_frames != frames {
        assert!(
            started.elapsed() < Duration::from_secs(2),
            "queued {} frames, expected {frames}",
            audio.counters().output_queued_frames
        );
        std::thread::sleep(Duration::from_millis(1));
    }
}

/// {
///   責務: [`render_and_check`: mockの出力先が受け取ったPCMの順序と長さ、反映された再生位置を照合する]
///   処理: [1: from..to分を1回で描画する 2: 値を`ramp_frame`とbit単位で比較する 3: pumpして位置がtoであることを確認する]
///   引数: [env, session, from: 期待する最初の曲sample, to: 期待する終端(含まない)]
///   戻り値: [`SessionSnapshot`: pump後の状態]
/// }
fn render_and_check(env: &Env, session: Uuid, from: u16, to: u16) -> SessionSnapshot {
    let mut output = vec![0.0_f32; usize::from(to - from) * 2];
    env.opener.audio().render_mock(&mut output, 2);
    let received: Vec<u32> = output.iter().map(|value| value.to_bits()).collect();
    let expected: Vec<u32> = (from..to).flat_map(ramp_frame).map(f32::to_bits).collect();
    assert_eq!(received, expected, "sink PCM for {from}..{to}");
    env.controller.pump();
    let snapshot = env.host.snapshot(session).unwrap();
    assert_eq!(snapshot.position_song_sample, u64::from(to));
    assert_eq!(snapshot.position_source, PositionSource::Presented);
    snapshot
}

/// R10: 出力先は伴奏を曲順に受け取り、seek・停止・再開の直後も旧PCMの無音を挟まず指定位置から続く。
#[test]
fn r10_sink_receives_the_accompaniment_in_order_across_seek_and_resume() {
    let env = env();
    write_ramp(&env);
    let session = env
        .controller
        .start(env.song, ScoringMode::Practice)
        .unwrap()
        .session_id;

    // 曲頭から再生する。
    send(&env, session, KaraokeCommand::Play);
    env.controller.pump();
    let audio = env.opener.audio();
    wait_queued(&audio, 128);
    render_and_check(&env, session, 0, 16);

    // 再生中のseek: 旧世代の残り112に新世代の64が積まれる。
    send(&env, session, KaraokeCommand::Seek { song_sample: 64 });
    env.controller.pump();
    wait_queued(&audio, 112 + 64);
    render_and_check(&env, session, 64, 72);

    // 停止して再開: 保持している位置から送り直す。
    send(&env, session, KaraokeCommand::Pause);
    env.controller.pump();
    send(&env, session, KaraokeCommand::Play);
    env.controller.pump();
    wait_queued(&audio, 56 + 56);
    render_and_check(&env, session, 72, 80);

    // 停止中のseek後の再開は、曲末まで流してfinishedになる。
    send(&env, session, KaraokeCommand::Pause);
    env.controller.pump();
    let seeked = send(&env, session, KaraokeCommand::Seek { song_sample: 100 });
    assert_eq!(seeked.position_song_sample, 100);
    env.controller.pump();
    send(&env, session, KaraokeCommand::Play);
    env.controller.pump();
    wait_queued(&audio, 48 + 28);
    let finished = render_and_check(&env, session, 100, 128);
    assert_eq!(finished.state, KaraokeState::Finished);
    assert!(!env.controller.holds_lease());
}
