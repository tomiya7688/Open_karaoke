//! Karaoke session runtime wiring (Issue #107, slice 107.3b).
//!
//! Connects the device-free [`crate::karaoke_controller`] to the real song library and the
//! default output device: `LibrarySongSource` validates stored songs, `AudioDeviceLeaseProvider`
//! leases the output exclusively, and the lease bridges the session state (play / pause / seek /
//! stop) to the audio queue, the WAV feeder and the clock epoch. Microphone scoring and the
//! capture anchor are opt-in only ([`build_controller_with_scoring`], disabled by default); no
//! real microphone implementation exists yet (it waits for the real-device gate).

#![allow(clippy::doc_markdown)] // JSON-style declaration comments name snake_case fields

use std::{
    fs::File,
    io,
    path::PathBuf,
    sync::{
        Arc, Mutex, PoisonError,
        atomic::{AtomicBool, Ordering},
        mpsc::{self, Sender},
    },
    thread::{self, JoinHandle},
    time::Duration,
};

use uuid::Uuid;

use crate::{
    audio_clock::{
        ClockAnchor, ClockDomain, ClockEpoch, ClockError, ClockSession, LatencyCalibration,
    },
    audio_device::{AudioDeviceStreams, WasapiMode},
    audio_engine::{AudioIo, TimestampedMicrophoneSample},
    audio_wav::{WavFeeder, parse_wav},
    karaoke_controller::{
        DeviceLease, DeviceLeaseProvider, KaraokeSessionController, PlaybackReport, PreparedSong,
        SongSource,
    },
    karaoke_live::{LiveParts, LiveScoringProvider, WorkerLiveProvider},
    karaoke_session::{KaraokeState, SessionSnapshot},
    karaoke_session_api::KaraokeSessionHost,
    live_scoring::{LiveScorer, MicrophoneSource},
    live_worker::WorkerConfig,
    scoring::{
        ScoringConfig, ScoringSession,
        estimator::{PitchEstimator, YinConfig, YinEstimator},
    },
    song_data::NotesDocument,
    song_library::{AccompanimentFile, SongLibrary},
};

/// 出力queueの容量(frame)。1秒分で、feederが先読みできる量に収める。
pub const OUTPUT_QUEUE_FRAMES: usize = 48_000;
/// 定期駆動の既定周期。提示位置の報告遅れ(pause後の再開位置の巻き戻り)がこの長さ以内に収まる。
pub const DEFAULT_PUMP_INTERVAL: Duration = Duration::from_millis(20);

/// 出力stream/queueの異常を表すinterruptコード。
pub const OUTPUT_STREAM_ERROR_CODE: &str = "output_stream_error";
/// 伴奏WAVを開けない・形式が曲と合わない時のinterruptコード。
pub const ACCOMPANIMENT_UNAVAILABLE_CODE: &str = "accompaniment_unavailable";
/// 伴奏WAVの読込・送信が途中で失敗した時のinterruptコード。
pub const ACCOMPANIMENT_READ_FAILED_CODE: &str = "accompaniment_read_failed";
/// clock世代を更新できなかった時のinterruptコード。
pub const CLOCK_EPOCH_REJECTED_CODE: &str = "clock_epoch_rejected";

/// {
///   責務: [`bind_unknown_capture_anchor`: 再生時計と同じsessionへ、遅延未測定のcapture anchorを結ぶ]
///   処理: [1: sessionの現在epochでcapture domainのanchorを作る(drift 0、latencyはUnknown固定) 2: `ClockSession::bind`で結ぶ]
///   引数: [`clock`: 再生側と同じ`ClockSession`, `capture_stream_sample`: capture側の論理sample, `song_sample`: 同時刻の曲sample]
///   戻り値: [`Result<ClockAnchor, ClockError>`: 結んだanchor。同epochで二重に結ぶと`DomainAlreadyAnchored`]
///   副作用: [clockのcapture anchorを設定する。再生(output)側は変えない]
///   補足: [遅延Dは未測定なのでUnknownのまま。resolve結果もUnknownを保つため、実機ゲートを越えて有効化する用途には使わない]
/// }
///
/// # Errors
/// Returns the `ClockSession::bind` error (stale epoch or already anchored).
pub fn bind_unknown_capture_anchor(
    clock: &mut ClockSession,
    capture_stream_sample: u64,
    song_sample: u64,
) -> Result<ClockAnchor, ClockError> {
    let anchor = ClockAnchor {
        epoch: clock.epoch(),
        domain: ClockDomain::Capture,
        stream_sample: capture_stream_sample,
        song_sample,
        drift_ppm: 0,
        latency: LatencyCalibration::Unknown,
    };
    clock.bind(anchor)?;
    Ok(anchor)
}

/// {
///   責務: [`PlaybackDevice`: 開いた出力デバイスの制御面。実体はCPAL stream、テストはmock]
///   フィールド: [なし(実装型が持つ)]
///   補足: [audio callbackに触れる操作は`AudioIo`側にあり、ここはplay/pauseだけを持つ]
/// }
pub trait PlaybackDevice: Send {
    /// {
    ///   責務: [`audio`: queueとcounterを持つ`AudioIo`のcloneを返す]
    ///   処理: [1: 共有状態のcloneを返す]
    ///   引数: []
    ///   戻り値: [`AudioIo`]
    /// }
    fn audio(&self) -> AudioIo;

    /// {
    ///   責務: [`play`: 出力streamを開始し、`AudioIo`のplayingを立てる]
    ///   処理: [1: 実装がstreamを開始する]
    ///   引数: []
    ///   戻り値: [`Result<(), String>`: 失敗は診断]
    /// }
    ///
    /// # Errors
    /// Returns a device diagnostic when the stream cannot start.
    fn play(&self) -> Result<(), String>;

    /// {
    ///   責務: [`pause`: 出力streamを止め、`AudioIo`のplayingを下ろす]
    ///   処理: [1: 実装がstreamを停止する]
    ///   引数: []
    ///   戻り値: [`Result<(), String>`: 失敗は診断]
    /// }
    ///
    /// # Errors
    /// Returns a device diagnostic when the stream cannot pause.
    fn pause(&self) -> Result<(), String>;
}

/// {
///   責務: [`PlaybackDeviceOpener`: 出力デバイスを開く抽象。本番は既定デバイス、テストはmock]
///   フィールド: [なし(実装型が持つ)]
/// }
pub trait PlaybackDeviceOpener: Send + Sync {
    /// {
    ///   責務: [`open`: 出力デバイスを開いて制御面を返す]
    ///   処理: [1: 実装がデバイスを開く]
    ///   引数: []
    ///   戻り値: [`Result<Box<dyn PlaybackDevice>, String>`: 開けなければ診断]
    /// }
    ///
    /// # Errors
    /// Returns a diagnostic when no usable output device exists.
    fn open(&self) -> Result<Box<dyn PlaybackDevice>, String>;
}

/// {
///   責務: [`DeviceCommand`: device threadへ送る制御要求。応答は1回のResult]
///   フィールド: [Play/Pause: 応答の送り先]
/// }
enum DeviceCommand {
    Play(Sender<Result<(), String>>),
    Pause(Sender<Result<(), String>>),
}

/// {
///   責務: [`ThreadedOutput`: CPAL streamを専用threadが所有する出力。streamがSendでないため制御面だけをSendにする]
///   フィールド: [audio: queue共有状態, commands: 制御要求の送信口(drop時に閉じる), thread: stream所有thread]
/// }
struct ThreadedOutput {
    audio: AudioIo,
    commands: Option<Sender<DeviceCommand>>,
    thread: Option<JoinHandle<()>>,
}

impl ThreadedOutput {
    /// {
    ///   責務: [`request`: device threadへ要求を送り結果を待つ(内部)]
    ///   処理: [1: 応答用channelを作って要求を送る 2: 結果を待つ]
    ///   引数: [make: 応答の送り先から要求を作る関数]
    ///   戻り値: [`Result<(), String>`: threadが終了済みなら診断]
    /// }
    fn request(
        &self,
        make: impl FnOnce(Sender<Result<(), String>>) -> DeviceCommand,
    ) -> Result<(), String> {
        let (reply, answer) = mpsc::channel();
        self.commands
            .as_ref()
            .ok_or_else(|| "Output device thread is closed".to_owned())?
            .send(make(reply))
            .map_err(|_| "Output device thread has stopped".to_owned())?;
        answer
            .recv()
            .map_err(|_| "Output device thread has stopped".to_owned())?
    }
}

impl PlaybackDevice for ThreadedOutput {
    /// {
    ///   責務: [`audio`: queue共有状態のcloneを返す]
    ///   処理: [1: cloneする]
    ///   引数: []
    ///   戻り値: [`AudioIo`]
    /// }
    fn audio(&self) -> AudioIo {
        self.audio.clone()
    }

    /// {
    ///   責務: [`play`: device threadにstream開始を依頼する]
    ///   処理: [1: Play要求を送り結果を待つ]
    ///   引数: []
    ///   戻り値: [`Result<(), String>`]
    /// }
    fn play(&self) -> Result<(), String> {
        self.request(DeviceCommand::Play)
    }

    /// {
    ///   責務: [`pause`: device threadにstream停止を依頼する]
    ///   処理: [1: Pause要求を送り結果を待つ]
    ///   引数: []
    ///   戻り値: [`Result<(), String>`]
    /// }
    fn pause(&self) -> Result<(), String> {
        self.request(DeviceCommand::Pause)
    }
}

impl Drop for ThreadedOutput {
    /// {
    ///   責務: [`drop`: 送信口を閉じてdevice threadを終わらせ、streamを解放する]
    ///   処理: [1: 送信口をdrop 2: threadをjoinする]
    ///   引数: []
    ///   戻り値: []
    /// }
    fn drop(&mut self) {
        self.commands = None;
        if let Some(handle) = self.thread.take() {
            let _ = handle.join();
        }
    }
}

/// {
///   責務: [`CpalOutputOpener`: 既定の出力デバイス(Windowsは共有モードWASAPI)を開く本番のopener。マイクは使わない]
///   フィールド: [capacity_frames: 出力queueの容量]
///   補足: [Windows以外(virtual-audio無し)ではopenが診断付きで失敗するだけで、ビルドは通る]
/// }
#[derive(Clone, Copy, Debug)]
pub struct CpalOutputOpener {
    capacity_frames: usize,
}

impl CpalOutputOpener {
    /// {
    ///   責務: [`new`: 既定容量のopenerを作る]
    ///   処理: [1: `OUTPUT_QUEUE_FRAMES`を設定する]
    ///   引数: []
    ///   戻り値: [`Self`]
    /// }
    #[must_use]
    pub const fn new() -> Self {
        Self {
            capacity_frames: OUTPUT_QUEUE_FRAMES,
        }
    }
}

impl Default for CpalOutputOpener {
    /// {
    ///   責務: [`default`: `new`と同じ]
    ///   処理: [1: `new`を呼ぶ]
    ///   引数: []
    ///   戻り値: [`Self`]
    /// }
    fn default() -> Self {
        Self::new()
    }
}

impl PlaybackDeviceOpener for CpalOutputOpener {
    /// {
    ///   責務: [`open`: 専用threadで既定デバイスのstreamを開き、制御面を返す]
    ///   処理: [1: threadを起動しstreamを開く 2: 開けたら`AudioIo`を受け取り、制御要求を処理し続ける 3: 送信口が閉じたらstreamを解放して終了する]
    ///   引数: []
    ///   戻り値: [`Result<Box<dyn PlaybackDevice>, String>`]
    ///   副作用: [threadを起動する。Dropでjoinする]
    /// }
    fn open(&self) -> Result<Box<dyn PlaybackDevice>, String> {
        let (ready_tx, ready_rx) = mpsc::channel::<Result<AudioIo, String>>();
        let (command_tx, command_rx) = mpsc::channel::<DeviceCommand>();
        let capacity = self.capacity_frames;
        let handle = thread::Builder::new()
            .name("karaoke-output".to_owned())
            .spawn(move || {
                // streamはこのthreadで作り、このthreadで解放する(streamはSendでない)。
                let streams =
                    match AudioDeviceStreams::open(None, None, WasapiMode::Shared, capacity) {
                        Ok(streams) => streams,
                        Err(error) => {
                            let _ = ready_tx.send(Err(error));
                            return;
                        }
                    };
                let _ = ready_tx.send(Ok(streams.audio()));
                while let Ok(command) = command_rx.recv() {
                    match command {
                        DeviceCommand::Play(reply) => {
                            let _ = reply.send(streams.play());
                        }
                        DeviceCommand::Pause(reply) => {
                            let _ = reply.send(streams.pause());
                        }
                    }
                }
            })
            .map_err(|error| error.to_string())?;
        match ready_rx.recv() {
            Ok(Ok(audio)) => Ok(Box::new(ThreadedOutput {
                audio,
                commands: Some(command_tx),
                thread: Some(handle),
            })),
            Ok(Err(error)) => {
                let _ = handle.join();
                Err(error)
            }
            Err(_) => {
                let _ = handle.join();
                Err("Output device thread exited before it was ready".to_owned())
            }
        }
    }
}

/// {
///   責務: [`checked_accompaniment`: 曲の伴奏WAVを解決し、形式(48kHz stereo float32)と曲長の一致を検証する]
///   処理: [1: ライブラリで伴奏の場所と曲長を解決 2: WAVヘッダを検査 3: WAVの曲長がメタデータと一致するか確認]
///   引数: [library, song_id]
///   戻り値: [`Result<AccompanimentFile, String>`: 診断にpathや内部情報を含めない]
/// }
fn checked_accompaniment(
    library: &SongLibrary,
    song_id: Uuid,
) -> Result<AccompanimentFile, String> {
    let file = library
        .accompaniment(song_id)
        .map_err(|error| error.to_string())?;
    let mut handle = File::open(&file.path).map_err(|_| "accompaniment_unreadable".to_owned())?;
    let wav = parse_wav(&mut handle).map_err(|error| format!("accompaniment_invalid: {error}"))?;
    if wav.duration_samples != file.duration_samples {
        return Err("accompaniment_invalid: duration differs from song metadata".to_owned());
    }
    Ok(file)
}

/// {
///   責務: [`LibrarySongSource`: `SongLibrary`を包み、曲の存在・曲長・伴奏WAVの形式を検証して返す`SongSource`]
///   フィールド: [library: 保存曲の正本]
/// }
#[derive(Clone)]
pub struct LibrarySongSource {
    library: SongLibrary,
}

impl LibrarySongSource {
    /// {
    ///   責務: [`new`: ライブラリから曲源を作る]
    ///   処理: [1: 保持する]
    ///   引数: [library]
    ///   戻り値: [`Self`]
    /// }
    #[must_use]
    pub const fn new(library: SongLibrary) -> Self {
        Self { library }
    }
}

impl SongSource for LibrarySongSource {
    /// {
    ///   責務: [`open`: 保存曲を検証して曲長を返す]
    ///   処理: [1: `checked_accompaniment`で曲・伴奏・曲長を検証する 2: 曲長が1以上なら返す]
    ///   引数: [song_id]
    ///   戻り値: [`Result<PreparedSong, String>`]
    ///   エラー: [曲欠落・メタデータ不正・伴奏欠落/形式不正/曲長不一致]
    /// }
    fn open(&self, song_id: Uuid) -> Result<PreparedSong, String> {
        let file = checked_accompaniment(&self.library, song_id)?;
        if file.duration_samples == 0 {
            return Err("song_invalid: empty duration".to_owned());
        }
        Ok(PreparedSong {
            duration_samples: file.duration_samples,
        })
    }
}

/// {
///   責務: [`AudioDeviceLeaseProvider`: 出力デバイスを同時に1セッションだけへ貸し出す`DeviceLeaseProvider`]
///   フィールド: [library: 伴奏の解決用, opener: デバイスを開く手段, busy: 貸出中か]
/// }
pub struct AudioDeviceLeaseProvider {
    library: SongLibrary,
    opener: Arc<dyn PlaybackDeviceOpener>,
    busy: Arc<AtomicBool>,
}

impl AudioDeviceLeaseProvider {
    /// {
    ///   責務: [`new`: ライブラリとopenerから貸出元を作る]
    ///   処理: [1: 空き状態で作る]
    ///   引数: [library, opener]
    ///   戻り値: [`Self`]
    /// }
    #[must_use]
    pub fn new(library: SongLibrary, opener: Arc<dyn PlaybackDeviceOpener>) -> Self {
        Self {
            library,
            opener,
            busy: Arc::new(AtomicBool::new(false)),
        }
    }
}

impl DeviceLeaseProvider for AudioDeviceLeaseProvider {
    /// {
    ///   責務: [`acquire`: デバイスを排他で借りる]
    ///   処理: [1: busyを立てる(既に立っていれば占有中として失敗) 2: openerで出力を開く(失敗ならbusyを戻す) 3: 貸出を返す]
    ///   引数: [_session_id: 持ち主(状態は`sync_playback`のsnapshotから読むので使わない)]
    ///   戻り値: [`Result<Box<dyn DeviceLease>, String>`]
    ///   エラー: [device_busy / デバイスを開けない診断]
    /// }
    fn acquire(&self, _session_id: Uuid) -> Result<Box<dyn DeviceLease>, String> {
        if self.busy.swap(true, Ordering::SeqCst) {
            return Err("device_busy".to_owned());
        }
        let guard = BusyGuard(Arc::clone(&self.busy));
        let device = self.opener.open()?;
        Ok(Box::new(AudioDeviceLease {
            device,
            library: self.library.clone(),
            feeder: None,
            placed_epoch: None,
            clock_epoch: None,
            accompaniment: None,
            _guard: guard,
        }))
    }
}

/// {
///   責務: [`BusyGuard`: dropで貸出中の印を下ろす]
///   フィールド: [0: 貸出中の印]
/// }
struct BusyGuard(Arc<AtomicBool>);

impl Drop for BusyGuard {
    /// {
    ///   責務: [`drop`: 貸出中の印を下ろす]
    ///   処理: [1: falseを書く]
    ///   引数: []
    ///   戻り値: []
    /// }
    fn drop(&mut self) {
        self.0.store(false, Ordering::SeqCst);
    }
}

/// {
///   責務: [`AudioDeviceLease`: 1セッション分の出力貸出。セッション状態を再生状態・feeder・clock epochへ接続する]
///   フィールド: [
///     device: 開いた出力(feederより後に解放される),
///     library: 伴奏の解決用,
///     feeder: 現在のPCM送信worker(再生中だけ),
///     placed_epoch: feederを配置した時のsession transport_epoch,
///     clock_epoch: feederが使うAudioIoのclock世代,
///     accompaniment: 検証済みの伴奏(初回の再生で解決),
///     _guard: 貸出中の印(最後に下ろす)
///   ]
///   補足: [状態から毎回導く無記憶に近い設計。seek/再開はtransport_epochの変化で検出し、新clock世代で曲位置から送り直す]
/// }
struct AudioDeviceLease {
    device: Box<dyn PlaybackDevice>,
    library: SongLibrary,
    feeder: Option<WavFeeder>,
    placed_epoch: Option<u64>,
    clock_epoch: Option<ClockEpoch>,
    accompaniment: Option<PathBuf>,
    _guard: BusyGuard,
}

impl AudioDeviceLease {
    /// {
    ///   責務: [`fault`: 異常を報告する値を作る(内部)]
    ///   処理: [1: 提示位置なしでコードだけ持つ報告を返す]
    ///   引数: [code]
    ///   戻り値: [`PlaybackReport`]
    /// }
    const fn fault(code: &'static str) -> PlaybackReport {
        PlaybackReport {
            presented_song_sample: None,
            fault: Some(code),
        }
    }

    /// {
    ///   責務: [`halt`: feederを止め、出力streamを一時停止する(内部)]
    ///   処理: [1: feederをdropして止める 2: 配置情報を捨てる 3: 再生中ならpauseする]
    ///   引数: []
    ///   戻り値: [`Option<&'static str>`: pauseに失敗したら異常コード]
    ///   副作用: [pause後の再開は新しいclock世代で曲位置から送り直す]
    /// }
    fn halt(&mut self) -> Option<&'static str> {
        self.feeder = None;
        self.placed_epoch = None;
        if self.device.audio().counters().playing && self.device.pause().is_err() {
            return Some(OUTPUT_STREAM_ERROR_CODE);
        }
        None
    }

    /// {
    ///   責務: [`place_feeder`: 現在のtransport_epochの曲位置から新しいclock世代でPCM送信を始める(内部)]
    ///   処理: [1: 旧feederを止める 2: 伴奏を(初回は)検証して解決する 3: AudioIoのclock世代を進め旧PCMを捨てさせる 4: 曲位置からfeederを起動する]
    ///   引数: [snapshot]
    ///   戻り値: [`Result<(), &'static str>`: 異常コード]
    ///   副作用: [clock世代を進める。feeder threadを起動する]
    /// }
    fn place_feeder(&mut self, snapshot: &SessionSnapshot) -> Result<(), &'static str> {
        self.feeder = None;
        self.placed_epoch = None;
        let path = if let Some(path) = &self.accompaniment {
            path.clone()
        } else {
            let file = checked_accompaniment(&self.library, snapshot.song_id)
                .map_err(|_| ACCOMPANIMENT_UNAVAILABLE_CODE)?;
            if file.duration_samples != snapshot.duration_samples {
                return Err(ACCOMPANIMENT_UNAVAILABLE_CODE);
            }
            self.accompaniment = Some(file.path.clone());
            file.path
        };
        let audio = self.device.audio();
        let next = ClockEpoch::from_sequence(audio.clock_epoch().sequence().saturating_add(1));
        audio
            .set_clock_epoch(next)
            .map_err(|_| CLOCK_EPOCH_REJECTED_CODE)?;
        let feeder = WavFeeder::start_at(audio, next, snapshot.position_song_sample, &path)
            .map_err(|_| ACCOMPANIMENT_UNAVAILABLE_CODE)?;
        self.feeder = Some(feeder);
        self.clock_epoch = Some(next);
        self.placed_epoch = Some(snapshot.transport_epoch);
        Ok(())
    }

    /// {
    ///   責務: [`sync_playing`: playing状態の出力を整え、提示位置と異常を読む(内部)]
    ///   処理: [1: transport_epochが変わっていれば(再生開始・seek・再開)feederを置き直す 2: streamを開始する 3: 出力・feederの異常を調べる 4: 現epochの提示timestampを曲位置へ変換する]
    ///   引数: [snapshot]
    ///   戻り値: [`PlaybackReport`]
    /// }
    fn sync_playing(&mut self, snapshot: &SessionSnapshot) -> PlaybackReport {
        if self.placed_epoch != Some(snapshot.transport_epoch)
            && let Err(code) = self.place_feeder(snapshot)
        {
            return Self::fault(code);
        }
        let audio = self.device.audio();
        if !audio.counters().playing && self.device.play().is_err() {
            return Self::fault(OUTPUT_STREAM_ERROR_CODE);
        }
        if audio.counters().output_device_error {
            return Self::fault(OUTPUT_STREAM_ERROR_CODE);
        }
        if self
            .feeder
            .as_ref()
            .is_some_and(|feeder| feeder.status().failed)
        {
            return Self::fault(ACCOMPANIMENT_READ_FAILED_CODE);
        }
        // 提示済み位置は「最後に出した曲sample + 1」(曲末で曲長に一致してfinishedになる)。
        // 旧clock世代のtimestampは、置き直し直後の古い値なので使わない。
        let presented = audio
            .playback_timestamp()
            .filter(|timestamp| Some(timestamp.epoch) == self.clock_epoch)
            .map(|timestamp| timestamp.song_sample.saturating_add(1));
        PlaybackReport {
            presented_song_sample: presented,
            fault: None,
        }
    }
}

impl DeviceLease for AudioDeviceLease {
    /// {
    ///   責務: [`sync_playback`: セッション状態を出力へ反映する]
    ///   処理: [1: playingなら`sync_playing` 2: それ以外(ready/paused)は`halt`で止める]
    ///   引数: [snapshot]
    ///   戻り値: [`PlaybackReport`]
    /// }
    fn sync_playback(&mut self, snapshot: &SessionSnapshot) -> PlaybackReport {
        if snapshot.state == KaraokeState::Playing {
            return self.sync_playing(snapshot);
        }
        self.halt()
            .map_or_else(PlaybackReport::default, Self::fault)
    }
}

impl Drop for AudioDeviceLease {
    /// {
    ///   責務: [`drop`: 返却時にfeederを止め、出力を止める。deviceとbusyの印はその後に解放される]
    ///   処理: [1: `halt`する]
    ///   引数: []
    ///   戻り値: []
    /// }
    fn drop(&mut self) {
        let _ = self.halt();
    }
}

/// {
///   責務: [`build_controller`: 実ライブラリとopenerからController(本番の組み立て)を作る]
///   処理: [1: `LibrarySongSource`と`AudioDeviceLeaseProvider`を作る 2: hostへ配線する]
///   引数: [host: AppStateと共有する歌唱セッションhost, library, opener]
///   戻り値: [`KaraokeSessionController`]
/// }
#[must_use]
pub fn build_controller(
    host: KaraokeSessionHost,
    library: SongLibrary,
    opener: Arc<dyn PlaybackDeviceOpener>,
) -> KaraokeSessionController {
    KaraokeSessionController::new(
        host,
        Arc::new(LibrarySongSource::new(library.clone())),
        Arc::new(AudioDeviceLeaseProvider::new(library, opener)),
    )
}

/// 採点の有効化を指定する環境変数。
pub const LIVE_SCORING_ENV: &str = "OPEN_KARAOKE_LIVE_SCORING";

/// {
///   責務: [`parse_live_scoring`: 採点の有効化設定を解釈する]
///   処理: [1: 未設定と`0`は無効 2: `1`は有効 3: それ以外は拒否する]
///   引数: [`value`: 環境変数の値(未設定はNone)]
///   戻り値: [`Result<bool, String>`: 有効ならtrue、不正な値は診断]
/// }
///
/// # Errors
/// Returns a diagnostic for any value other than `0` or `1`.
pub fn parse_live_scoring(value: Option<&str>) -> Result<bool, String> {
    match value {
        None | Some("0") => Ok(false),
        Some("1") => Ok(true),
        Some(other) => Err(format!("{LIVE_SCORING_ENV} must be 0 or 1, got {other:?}")),
    }
}

/// {
///   責務: [`CaptureMicrophone`: capture位置とclock世代を切り替えられるmic源]
///   フィールド: [なし(実装型が持つ)]
/// }
pub trait CaptureMicrophone: MicrophoneSource + Send + Sync + 'static {
    /// {
    ///   責務: [`restart`: 以後のsampleを指定のclock世代にし、現在のcapture位置を返す]
    ///   処理: [1: 世代を切り替える 2: 現在の論理sample位置を返す]
    ///   引数: [`epoch`: 新しいclock世代]
    ///   戻り値: [`Result<u64, String>`: capture側の現在の論理sample]
    /// }
    ///
    /// # Errors
    /// Returns a device diagnostic when the capture cannot switch epochs.
    fn restart(&self, epoch: ClockEpoch) -> Result<u64, String>;
}

/// {
///   責務: [`MicrophoneOpener`: セッションごとにmic源を開く抽象]
///   フィールド: [Source: 開いたmic源の型]
/// }
pub trait MicrophoneOpener: Send + Sync + 'static {
    /// 開いたmic源の型。
    type Source: CaptureMicrophone;

    /// {
    ///   責務: [`open`: mic源を開く]
    ///   処理: [1: 実装がマイクを開く]
    ///   引数: []
    ///   戻り値: [`Result<Self::Source, String>`: 開けなければ診断]
    /// }
    ///
    /// # Errors
    /// Returns a diagnostic when no usable microphone exists.
    fn open(&self) -> Result<Self::Source, String>;
}

/// {
///   責務: [`NoMicrophone`: 値を持たないmic源(実マイク未実装を型で表す)]
///   フィールド: []
/// }
pub enum NoMicrophone {}

impl MicrophoneSource for NoMicrophone {
    /// {
    ///   責務: [`read`: 値が存在しないため呼ばれない]
    ///   処理: [1: 網羅matchで終える]
    ///   引数: [_output: 受け取り領域]
    ///   戻り値: [`usize`]
    /// }
    fn read(&self, _output: &mut [TimestampedMicrophoneSample]) -> usize {
        match *self {}
    }
}

impl CaptureMicrophone for NoMicrophone {
    /// {
    ///   責務: [`restart`: 値が存在しないため呼ばれない]
    ///   処理: [1: 網羅matchで終える]
    ///   引数: [_epoch]
    ///   戻り値: [`Result<u64, String>`]
    /// }
    fn restart(&self, _epoch: ClockEpoch) -> Result<u64, String> {
        match *self {}
    }
}

/// {
///   責務: [`UnimplementedMicrophone`: 実マイク実装が無い本番用のopener。常に開けない]
///   フィールド: []
///   補足: [有効化しても`live_score`は`unavailable`になり、再生は続く]
/// }
#[derive(Clone, Copy, Debug, Default)]
pub struct UnimplementedMicrophone;

impl MicrophoneOpener for UnimplementedMicrophone {
    type Source = NoMicrophone;

    /// {
    ///   責務: [`open`: 未実装として失敗する]
    ///   処理: [1: 診断を返す]
    ///   引数: []
    ///   戻り値: [`Result<NoMicrophone, String>`: 常にErr]
    /// }
    fn open(&self) -> Result<NoMicrophone, String> {
        Err("real microphone capture is not implemented".to_owned())
    }
}

/// {
///   責務: [`OpenMicrophone`: 開いているmic源と持ち主のsession IDの組]
///   フィールド: [0: session ID, 1: mic源]
/// }
type OpenMicrophone<S> = Option<(Uuid, Arc<S>)>;

/// {
///   責務: [`capture_scoring_provider`: mic源と譜面からcapture anchor付きの採点接続の作り手を組み立てる]
///   処理: [
///     1: 開始時はmicを開き、譜面・YIN・採点を作る(時計はanchor無しで、再生前の声は採点しない),
///     2: 再生開始・seek・再開でclock世代を進め、`bind_unknown_capture_anchor`で現在のcapture位置と曲位置を結ぶ
///   ]
///   引数: [`notes`: 曲IDから譜面を読む関数, `microphone`: mic源のopener, `config`: workerの間隔]
///   戻り値: [`Arc<dyn LiveScoringProvider>`]
///   補足: [遅延は未測定のUnknownなので、結果は常に暫定になる]
/// }
pub fn capture_scoring_provider<M: MicrophoneOpener>(
    notes: impl Fn(Uuid) -> Result<NotesDocument, String> + Send + Sync + 'static,
    microphone: Arc<M>,
    config: WorkerConfig,
) -> Arc<dyn LiveScoringProvider> {
    // 開いたmicは、時計を切り替える側からも参照するためsession IDと共に保持する。
    let current: Arc<Mutex<OpenMicrophone<M::Source>>> = Arc::new(Mutex::new(None));
    let opened = Arc::clone(&current);
    Arc::new(WorkerLiveProvider::new(
        move |snapshot: &SessionSnapshot| {
            let document = notes(snapshot.song_id)?;
            let estimator =
                YinEstimator::new(YinConfig::default()).map_err(|error| format!("{error:?}"))?;
            let clock = ClockSession::default();
            let scoring = ScoringSession::new(
                &document,
                ScoringConfig::default(),
                estimator.version(),
                clock.epoch(),
            )
            .map_err(|error| format!("{error:?}"))?;
            let source = Arc::new(microphone.open()?);
            source.restart(clock.epoch())?;
            *opened.lock().unwrap_or_else(PoisonError::into_inner) =
                Some((snapshot.session_id, Arc::clone(&source)));
            Ok(LiveParts {
                scorer: LiveScorer::new(estimator, scoring),
                source,
                clock,
            })
        },
        move |snapshot: &SessionSnapshot, previous: &ClockSession| {
            let held = current.lock().unwrap_or_else(PoisonError::into_inner);
            let source = held
                .as_ref()
                .filter(|(session, _)| *session == snapshot.session_id)
                .map(|(_, source)| source)
                .ok_or_else(|| "microphone is not open".to_owned())?;
            let mut clock = previous.clone();
            let epoch = clock.begin_new_epoch().map_err(|error| error.to_string())?;
            let capture = source.restart(epoch)?;
            bind_unknown_capture_anchor(&mut clock, capture, snapshot.position_song_sample)
                .map_err(|error| error.to_string())?;
            Ok(clock)
        },
        config,
    ))
}

/// {
///   責務: [`build_controller_with_scoring`: 本番の組み立てに、明示的に有効な時だけ採点を接続する]
///   処理: [1: `build_controller`で組み立てる 2: 無効ならそのまま返す(micに触れない) 3: 有効ならライブラリの譜面とmicで採点を接続する]
///   引数: [host, library, opener, `enabled`: 採点の有効化, `microphone`: mic源のopener]
///   戻り値: [`KaraokeSessionController`]
/// }
#[must_use]
pub fn build_controller_with_scoring<M: MicrophoneOpener>(
    host: KaraokeSessionHost,
    library: SongLibrary,
    opener: Arc<dyn PlaybackDeviceOpener>,
    enabled: bool,
    microphone: Arc<M>,
) -> KaraokeSessionController {
    let controller = build_controller(host, library.clone(), opener);
    if !enabled {
        return controller;
    }
    controller.with_live_scoring(capture_scoring_provider(
        move |song_id| {
            library
                .load(song_id)
                .map(|bundle| bundle.notes)
                .map_err(|error| error.to_string())
        },
        microphone,
        WorkerConfig::default(),
    ))
}

/// {
///   責務: [`KaraokePump`: Controllerの`pump`を一定周期で呼ぶ駆動thread。dropで止まる]
///   フィールド: [stop: 停止要求, thread: 駆動thread]
/// }
pub struct KaraokePump {
    stop: Arc<AtomicBool>,
    thread: Option<JoinHandle<()>>,
}

impl KaraokePump {
    /// {
    ///   責務: [`spawn`: 駆動threadを起動する]
    ///   処理: [1: 周期ごとに`pump`を呼ぶループを起動する(stream error・曲末・stopによる貸出返却もここで検出される)]
    ///   引数: [controller, interval: 周期]
    ///   戻り値: [`io::Result<Self>`]
    ///   副作用: [threadを起動する]
    /// }
    ///
    /// # Errors
    /// Returns the OS error when the thread cannot start.
    pub fn spawn(
        controller: Arc<KaraokeSessionController>,
        interval: Duration,
    ) -> io::Result<Self> {
        let stop = Arc::new(AtomicBool::new(false));
        let stopping = Arc::clone(&stop);
        let thread = thread::Builder::new()
            .name("karaoke-pump".to_owned())
            .spawn(move || {
                while !stopping.load(Ordering::Acquire) {
                    controller.pump();
                    thread::sleep(interval);
                }
            })?;
        Ok(Self {
            stop,
            thread: Some(thread),
        })
    }
}

impl Drop for KaraokePump {
    /// {
    ///   責務: [`drop`: 駆動threadを止めて待つ]
    ///   処理: [1: 停止要求を立てる 2: joinする]
    ///   引数: []
    ///   戻り値: []
    /// }
    fn drop(&mut self) {
        self.stop.store(true, Ordering::Release);
        if let Some(handle) = self.thread.take() {
            let _ = handle.join();
        }
    }
}

#[cfg(test)]
mod capture_anchor_tests {
    use super::*;

    /// {
    ///   責務: [`unknown_capture_anchor_stays_unmeasured`: Unknownのcapture anchorが未確定扱いのまま残ることを検証する]
    ///   処理: [1: 結ぶ 2: resolveのlatencyがUnknownで二重bindは拒否される]
    ///   引数: []
    ///   戻り値: []
    /// }
    #[test]
    fn unknown_capture_anchor_stays_unmeasured() {
        let mut clock = ClockSession::default();
        let anchor = bind_unknown_capture_anchor(&mut clock, 100, 0).unwrap();
        assert_eq!(anchor.latency, LatencyCalibration::Unknown);
        let mapped = clock
            .resolve(ClockDomain::Capture, clock.epoch(), 148)
            .unwrap();
        assert_eq!(mapped.song_sample, 48);
        assert_eq!(mapped.latency, LatencyCalibration::Unknown);
        assert_eq!(
            bind_unknown_capture_anchor(&mut clock, 0, 0),
            Err(ClockError::DomainAlreadyAnchored)
        );
    }
}
