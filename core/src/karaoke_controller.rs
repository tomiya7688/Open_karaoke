//! Karaoke session controller (Issue #107 slice 107.3, composition only).
//!
//! The controller selects a song, reads it through a `SongSource`, leases the audio devices
//! through a `DeviceLeaseProvider` and drives `preparing -> ready` on the `KaraokeSessionHost`.
//! Real devices / CPAL workers are NOT wired here: both collaborators are traits so the
//! composition is tested with fakes. Wiring the real library and devices is a later slice.

#![allow(clippy::doc_markdown)] // JSON-style declaration comments name snake_case fields

use std::sync::{Arc, Mutex, MutexGuard, PoisonError};

use uuid::Uuid;

use crate::{
    audio_clock::ClockEpoch,
    karaoke_live::{LiveScoringHandle, LiveScoringProvider, MICROPHONE_UNAVAILABLE_CODE},
    karaoke_session::{EventOrigin, KaraokeError, KaraokeState, ScoringMode, SessionSnapshot},
    karaoke_session_api::KaraokeSessionHost,
    live_scoring::LiveScoreView,
};

/// Stable code recorded when the song cannot be read while preparing.
pub const SONG_UNAVAILABLE_CODE: &str = "song_unavailable";
/// Stable code recorded when the device lease cannot be taken.
pub const DEVICE_UNAVAILABLE_CODE: &str = "device_unavailable";

/// {
///   責務: [`PreparedSong`: SongSourceが検証して返した曲の情報]
///   フィールド: [duration_samples: 48kHz整数sampleの曲長(1以上)]
/// }
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct PreparedSong {
    pub duration_samples: u64,
}

/// {
///   責務: [`SongSource`: 保存曲を検証して読み取る抽象(実体はSongLibrary。本スライスはfakeで合成する)]
///   補足: [実装はブロックしてよいが、Controllerはregistryのlockを保持したまま呼ばない]
/// }
pub trait SongSource: Send + Sync {
    /// {
    ///   責務: [`open`: song_idの保存曲を検証し曲長を返す]
    ///   引数: [song_id]
    ///   戻り値: [`Result<PreparedSong, String>`: Errは診断メッセージ(秘密を含めない)]
    /// }
    ///
    /// # Errors
    /// Returns a diagnostic when the song is missing or invalid.
    fn open(&self, song_id: Uuid) -> Result<PreparedSong, String>;
}

/// {
///   責務: [`PlaybackReport`: 貸出が再生制御の1周期で観測した結果。Controllerが状態機械へ橋渡しする]
///   フィールド: [presented_song_sample: 出力が提示済みの曲位置(48kHz整数sample。観測できなければNone), fault: 再生を続けられない異常の診断コード(あればinterruptへ変換される)]
/// }
#[derive(Clone, Copy, Debug, Default, Eq, PartialEq)]
pub struct PlaybackReport {
    pub presented_song_sample: Option<u64>,
    pub fault: Option<&'static str>,
}

/// {
///   責務: [`DeviceLease`: 音声デバイスの排他貸出。dropで返却される]
///   フィールド: [なし(実装型が持つ)]
///   補足: [実デバイスの貸出だけが`sync_playback`で再生を制御する。既定実装は何もしないので、fakeはそのまま使える]
/// }
pub trait DeviceLease: Send {
    /// {
    ///   責務: [`sync_playback`: セッションの状態(play/pause/seek)を出力の再生状態へ合わせ、提示位置と異常を返す]
    ///   処理: [既定は何もしない(デバイスを持たない貸出)]
    ///   引数: [snapshot: 持ち主セッションの現在状態]
    ///   戻り値: [`PlaybackReport`]
    ///   副作用: [実装はfeederの再配置・stream play/pauseを行う。呼び出しはControllerのlock内で直列化される]
    /// }
    fn sync_playback(&mut self, _snapshot: &SessionSnapshot) -> PlaybackReport {
        PlaybackReport::default()
    }
}

/// {
///   責務: [`DeviceLeaseProvider`: 入出力デバイスを1セッションへ貸し出す抽象(実体はCPAL配線の後続スライス)]
/// }
pub trait DeviceLeaseProvider: Send + Sync {
    /// {
    ///   責務: [`acquire`: セッションのためにデバイスを借りる]
    ///   引数: [session_id]
    ///   戻り値: [`Result<Box<dyn DeviceLease>, String>`: 借りられなければErr(診断)]
    /// }
    ///
    /// # Errors
    /// Returns a diagnostic when the devices are busy or missing.
    fn acquire(&self, session_id: Uuid) -> Result<Box<dyn DeviceLease>, String>;
}

/// {
///   責務: [`ControllerError`: Controller操作の失敗。失敗は状態を壊さない]
///   フィールド: [Session: 状態機械の拒否, SongUnavailable: 曲を読めず、セッションは作られない]
/// }
#[derive(Clone, Debug, Eq, PartialEq)]
pub enum ControllerError {
    Session(KaraokeError),
    SongUnavailable(String),
}

impl ControllerError {
    /// {
    ///   責務: [`code`: transportへ載せる安定コード]
    ///   戻り値: [`&'static str`]
    /// }
    #[must_use]
    pub const fn code(&self) -> &'static str {
        match self {
            Self::Session(error) => error.code(),
            Self::SongUnavailable(_) => SONG_UNAVAILABLE_CODE,
        }
    }
}

impl From<KaraokeError> for ControllerError {
    fn from(error: KaraokeError) -> Self {
        Self::Session(error)
    }
}

/// {
///   責務: [`HeldLease`: 現在保持しているデバイス貸出とその持ち主セッション。採点接続も同じ寿命で持つ]
///   フィールド: [session_id, lease, host: 返却時に結果を載せる先, live: 採点接続(未接続・マイク不可ならNone)]
///   補足: [返却(drop)の時に、その時点のsnapshotの資格で採点を確定する。どの返却経路でも漏れない]
/// }
struct HeldLease {
    session_id: Uuid,
    lease: Box<dyn DeviceLease>,
    host: KaraokeSessionHost,
    live: Option<Box<dyn LiveScoringHandle>>,
}

impl Drop for HeldLease {
    /// {
    ///   責務: [`drop`: 返却時に採点を確定する]
    ///   処理: [1: 採点接続があれば取り出す, 2: 現在のsnapshotで`finish`する(snapshotが無ければ何もしない)]
    ///   引数: []
    ///   戻り値: []
    ///   副作用: [workerを止めてjoinし、hostの`live_score`を確定にする]
    /// }
    fn drop(&mut self) {
        if let Some(mut live) = self.live.take()
            && let Ok(snapshot) = self.host.snapshot(self.session_id)
        {
            live.finish(&snapshot);
        }
    }
}

/// {
///   責務: [`KaraokeSessionController`: 選曲・読取・準備・デバイス貸出を1世代のhostへ配線する]
///   フィールド: [host: 状態の正本, songs: 曲の読取, leases: デバイス貸出, held: 保持中の貸出(高々1つ)]
///   補足: [継承を使わず保持・委譲する。再起動すると新しいhost(新instance)と空のheldで始まり、旧Sessionは復活しない]
/// }
pub struct KaraokeSessionController {
    host: KaraokeSessionHost,
    songs: Arc<dyn SongSource>,
    leases: Arc<dyn DeviceLeaseProvider>,
    held: Mutex<Option<HeldLease>>,
    live: Option<Arc<dyn LiveScoringProvider>>,
}

impl KaraokeSessionController {
    /// {
    ///   責務: [`new`: hostと2つの抽象からControllerを作る]
    ///   引数: [host, songs, leases]
    ///   戻り値: [`Self`]
    /// }
    #[must_use]
    pub fn new(
        host: KaraokeSessionHost,
        songs: Arc<dyn SongSource>,
        leases: Arc<dyn DeviceLeaseProvider>,
    ) -> Self {
        Self {
            host,
            songs,
            leases,
            held: Mutex::new(None),
            live: None,
        }
    }

    /// {
    ///   責務: [`with_live_scoring`: 歌唱中の音程・採点の接続を有効にする(未指定なら採点しない)]
    ///   処理: [1: 作り手を保持する]
    ///   引数: [provider]
    ///   戻り値: [`Self`]
    /// }
    #[must_use]
    pub fn with_live_scoring(mut self, provider: Arc<dyn LiveScoringProvider>) -> Self {
        self.live = Some(provider);
        self
    }

    /// {
    ///   責務: [`start_live`: 貸出と同時に採点接続を作る(内部)]
    ///   処理: [1: 作り手が無ければ何もしない, 2: 開始に失敗(マイク無し等)したら、採点なし・資格なしを現在値へ載せる(セッションは続く)]
    ///   引数: [snapshot: 準備完了時の状態]
    ///   戻り値: [`Option<Box<dyn LiveScoringHandle>>`]
    /// }
    fn start_live(&self, snapshot: &SessionSnapshot) -> Option<Box<dyn LiveScoringHandle>> {
        let provider = self.live.as_ref()?;
        if let Ok(handle) = provider.start(&self.host, snapshot) {
            return Some(handle);
        }
        self.host.set_live_score(
            snapshot.session_id,
            LiveScoreView::unavailable(MICROPHONE_UNAVAILABLE_CODE),
        );
        None
    }

    /// {
    ///   責務: [`lock_held`: 貸出保持のlockを得る(内部)]
    /// }
    fn lock_held(&self) -> MutexGuard<'_, Option<HeldLease>> {
        self.held.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// {
    ///   責務: [`select_song`: 曲を読み取り、preparingのセッションを作る]
    ///   処理: [1: SongSourceで検証し曲長を得る 2: 失敗ならセッションを作らない 3: hostにpreparingを作る]
    ///   引数: [song_id, scoring_mode]
    ///   戻り値: [`Result<SessionSnapshot, ControllerError>`: preparingのsnapshot]
    ///   エラー: [`SongUnavailable` / `Session(SessionBusy | InvalidDuration)`]
    /// }
    ///
    /// # Errors
    /// Returns `SongUnavailable` when the song cannot be read, or the session rejection.
    pub fn select_song(
        &self,
        song_id: Uuid,
        scoring_mode: ScoringMode,
    ) -> Result<SessionSnapshot, ControllerError> {
        self.reconcile();
        let song = self
            .songs
            .open(song_id)
            .map_err(ControllerError::SongUnavailable)?;
        Ok(self
            .host
            .create(song_id, song.duration_samples, scoring_mode)?)
    }

    /// {
    ///   責務: [`prepare`: デバイスを借りてpreparingをreadyへ進める。借りられなければfailed]
    ///   処理: [1: 貸出を要求 2: 成功はready 3: 失敗はfailed(device_unavailable) 4: 取消済み(preparingでない)なら貸出を返す]
    ///   引数: [session_id]
    ///   戻り値: [`Result<SessionSnapshot, ControllerError>`: 結果のsnapshot(failedもOk)]
    ///   エラー: [`Session(SessionNotFound)`]
    /// }
    ///
    /// # Errors
    /// Returns `SessionNotFound` when the id is not the current session.
    pub fn prepare(&self, session_id: Uuid) -> Result<SessionSnapshot, ControllerError> {
        self.host.snapshot(session_id)?;
        // 貸出の取得から保持までを1つのlockで直列化し、並行するprepare/recover/reconcileとの競合を防ぐ。
        let mut held = self.lock_held();
        match self.leases.acquire(session_id) {
            Ok(lease) => {
                let moved = self.host.finish_preparing(session_id, Ok(()))?;
                if moved {
                    let live = self.start_live(&self.host.snapshot(session_id)?);
                    *held = Some(HeldLease {
                        session_id,
                        lease,
                        host: self.host.clone(),
                        live,
                    });
                }
            }
            Err(_) => {
                self.host
                    .finish_preparing(session_id, Err(DEVICE_UNAVAILABLE_CODE))?;
            }
        }
        Ok(self.host.snapshot(session_id)?)
    }

    /// {
    ///   責務: [`start`: select_songとprepareを続けて行う]
    ///   引数: [song_id, scoring_mode]
    ///   戻り値: [`Result<SessionSnapshot, ControllerError>`]
    /// }
    ///
    /// # Errors
    /// Same as `select_song` and `prepare`.
    pub fn start(
        &self,
        song_id: Uuid,
        scoring_mode: ScoringMode,
    ) -> Result<SessionSnapshot, ControllerError> {
        let created = self.select_song(song_id, scoring_mode)?;
        self.prepare(created.session_id)
    }

    /// {
    ///   責務: [`stream_error`: 機器抜去・stream errorを明示的なinterruptとして報告し貸出を返す]
    ///   処理: [1: hostへinterrupt 2: 貸出を返す(自動復旧・自動再生はしない)]
    ///   引数: [origin, code]
    ///   戻り値: [`Result<SessionSnapshot, ControllerError>`]
    /// }
    ///
    /// # Errors
    /// Propagates the session rejection (stale instance / epoch).
    pub fn stream_error(
        &self,
        origin: EventOrigin,
        code: &str,
    ) -> Result<SessionSnapshot, ControllerError> {
        let snapshot = self.host.interrupt(origin, code)?;
        self.reconcile();
        Ok(snapshot)
    }

    /// {
    ///   責務: [`recover`: 中断したセッションの貸出を取り直して復旧する。自動再生しない]
    ///   処理: [1: interruptedか確認 2: 貸出を再取得(失敗はdevice_unavailableで中断のまま) 3: hostのrecover]
    ///   引数: [session_id]
    ///   戻り値: [`Result<SessionSnapshot, ControllerError>`]
    ///   エラー: [`Session(DeviceUnavailable | NotReady | Terminal | SessionNotFound)`]
    /// }
    ///
    /// # Errors
    /// Returns `DeviceUnavailable` when the devices cannot be leased again.
    pub fn recover(&self, session_id: Uuid) -> Result<SessionSnapshot, ControllerError> {
        let mut held = self.lock_held();
        let snapshot = self.host.snapshot(session_id)?;
        match snapshot.state {
            KaraokeState::Interrupted => {}
            state if state.is_terminal() => return Err(KaraokeError::Terminal.into()),
            _ => return Err(KaraokeError::NotReady.into()),
        }
        let lease = self
            .leases
            .acquire(session_id)
            .map_err(|_| KaraokeError::DeviceUnavailable)?;
        let recovered = self.host.recover(session_id)?;
        let live = self.start_live(&recovered);
        *held = Some(HeldLease {
            session_id,
            lease,
            host: self.host.clone(),
            live,
        });
        Ok(recovered)
    }

    /// {
    ///   責務: [`bind_clock_epoch`: sessionが受理するclock世代を更新する(#133)。clockを再anchorした呼び出し側がseek/interrupt/recoverの後に呼ぶ]
    ///   引数: [session_id, clock_epoch: 再anchor後のclock世代]
    ///   戻り値: [`Result<(), ControllerError>`]
    ///   エラー: [`Session(SessionNotFound)`]
    /// }
    ///
    /// # Errors
    /// Returns `SessionNotFound` when the id is not the current session.
    pub fn bind_clock_epoch(
        &self,
        session_id: Uuid,
        clock_epoch: ClockEpoch,
    ) -> Result<(), ControllerError> {
        Ok(self.host.set_clock_epoch(session_id, clock_epoch)?)
    }

    /// {
    ///   責務: [`recover_with_clock`: 復旧と同時に、再anchorしたclock世代をsessionへ束縛する(#133)]
    ///   処理: [1: `recover`で復旧する 2: 成功時のみclock世代を更新する(失敗時は旧世代のまま)]
    ///   引数: [session_id, clock_epoch: 復旧後のclock世代]
    ///   戻り値: [`Result<SessionSnapshot, ControllerError>`]
    /// }
    ///
    /// # Errors
    /// Same as `recover`.
    pub fn recover_with_clock(
        &self,
        session_id: Uuid,
        clock_epoch: ClockEpoch,
    ) -> Result<SessionSnapshot, ControllerError> {
        let recovered = self.recover(session_id)?;
        self.bind_clock_epoch(session_id, clock_epoch)?;
        Ok(recovered)
    }

    /// {
    ///   責務: [`reconcile`: 貸出が現行セッションの稼働中(ready/playing/paused)でなければ返却する]
    ///   処理: [1: 保持中の持ち主を確認 2: 終端・中断・不在なら破棄(dropで返却)]
    ///   戻り値: [`bool`: 返却したか]
    ///   補足: [クライアントのstopなどhost経由の遷移後にも呼べる。select_song/stream_errorは内部で呼ぶ]
    /// }
    pub fn reconcile(&self) -> bool {
        let mut held = self.lock_held();
        let alive = held.as_ref().is_none_or(|entry| {
            self.host.snapshot(entry.session_id).is_ok_and(|snapshot| {
                matches!(
                    snapshot.state,
                    KaraokeState::Ready | KaraokeState::Playing | KaraokeState::Paused
                )
            })
        });
        if alive {
            return false;
        }
        *held = None;
        true
    }

    /// {
    ///   責務: [`host`: このControllerが状態を変えるhostを返す(AppStateが同じhostを共有するため)]
    ///   処理: [1: 内部hostをcloneする]
    ///   引数: []
    ///   戻り値: [`KaraokeSessionHost`: 内部registryを共有するclone]
    /// }
    #[must_use]
    pub fn host(&self) -> KaraokeSessionHost {
        self.host.clone()
    }

    /// {
    ///   責務: [`pump`: 保持中の貸出を1周期駆動し、状態機械の再生状態をデバイスへ反映して提示位置・異常を報告する]
    ///   引数: []
    ///   処理: [1: 持ち主の状態を読み、稼働中でなければ貸出を返す 2: `sync_playback`で出力を状態へ合わせる 3: 異常ならinterruptして貸出を返す 4: 提示位置を報告する(終端なら貸出を返す)]
    ///   戻り値: [`bool`: 貸出を保持しているか(返却した周期はfalse)]
    ///   副作用: [hostへinterrupt/presentedを報告する。自動復旧・自動再生はしない]
    ///   補足: [呼び出しは定期駆動(`KaraokePump`)とテストから。lockの順序はheld→hostで他の経路と同じ]
    /// }
    pub fn pump(&self) -> bool {
        let mut held = self.lock_held();
        let Some(session_id) = held.as_ref().map(|entry| entry.session_id) else {
            return false;
        };
        let alive = |state| {
            matches!(
                state,
                KaraokeState::Ready | KaraokeState::Playing | KaraokeState::Paused
            )
        };
        let Ok(snapshot) = self.host.snapshot(session_id) else {
            *held = None;
            return false;
        };
        if !alive(snapshot.state) {
            *held = None;
            return false;
        }
        let Some(entry) = held.as_mut() else {
            return false;
        };
        let report = entry.lease.sync_playback(&snapshot);
        let origin = EventOrigin {
            core_instance_id: snapshot.core_instance_id,
            session_id,
            epoch: snapshot.transport_epoch,
        };
        if let Some(code) = report.fault {
            // 中断の報告に失敗しても貸出は返す(旧世代の報告は拒否されるだけで状態を壊さない)。
            let _ = self.host.interrupt(origin, code);
            *held = None;
            return false;
        }
        if let Some(presented) = report.presented_song_sample {
            // 後退・停止中の報告は状態機械が拒否する。拒否は異常ではないので無視する。
            let _ = self.host.report_presented(origin, presented);
        }
        let after = self.host.snapshot(session_id);
        let still_alive = after.as_ref().is_ok_and(|after| alive(after.state));
        if !still_alive {
            *held = None;
        } else if let (Some(live), Ok(after)) =
            (held.as_mut().and_then(|entry| entry.live.as_mut()), &after)
        {
            // 再生の時計epochへ追従し、最新の音程・採点を現在値へ載せる。
            live.sync(after);
        }
        still_alive
    }

    /// {
    ///   責務: [`holds_lease`: 貸出を保持中か(テスト・診断用)]
    ///   戻り値: [`bool`]
    /// }
    #[must_use]
    pub fn holds_lease(&self) -> bool {
        self.lock_held().is_some()
    }
}
