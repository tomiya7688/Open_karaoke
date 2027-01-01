mod session;

use std::{
    io::{self, IsTerminal, Read, Write},
    net::SocketAddr,
    path::PathBuf,
    sync::Arc,
    time::Duration,
};

use open_karaoke_core::{
    AppState, CORE_API_VERSION,
    analysis_service::{AnalysisConfig, AnalysisService},
    audio_job::AudioImportConfig,
    ffmpeg_bundle::{MediaTools, verify_bundle},
    inference_policy::{WorkerPriority, parse_max_heavy_jobs, parse_offline_threads},
    karaoke_runtime::{
        CpalOutputOpener, DEFAULT_PUMP_INTERVAL, KaraokePump, LIVE_SCORING_ENV,
        UnimplementedMicrophone, build_controller_with_scoring, parse_live_scoring,
    },
    runtime_layout::{RUNTIME_MANIFEST_FILE, RuntimeLayout, RuntimeManifest},
    song_library::SongLibrary,
};
use session::CoreSession;
use tokio::{net::TcpListener, sync::oneshot};

/// {
///   責務: [`read_offline_threads_env`: 環境変数からworkerのスレッド数上限を読む(未設定は現行挙動)]
///   処理: [1: 未設定はNone, 2: 設定時は論理CPU数を基準に解釈, 3: 範囲外・非UTF-8・CPU数取得失敗は起動を拒否]
///   引数: []
///   戻り値: [`Result<Option<NonZeroUsize>, Box<dyn std::error::Error>>`: Noneは未設定]
/// }
fn read_offline_threads_env() -> Result<Option<std::num::NonZeroUsize>, Box<dyn std::error::Error>>
{
    match std::env::var("OPEN_KARAOKE_OFFLINE_THREADS") {
        Ok(text) => {
            let cpus = std::thread::available_parallelism()
                .map_err(|error| format!("OPEN_KARAOKE_OFFLINE_THREADS: {error}"))?;
            Ok(Some(parse_offline_threads(&text, cpus)?))
        }
        Err(std::env::VarError::NotPresent) => Ok(None),
        Err(error) => Err(format!("OPEN_KARAOKE_OFFLINE_THREADS: {error}").into()),
    }
}

/// {
///   責務: [workerのスレッド数上限と重い推論ジョブの同時数上限を環境変数から読む]
///   処理: [1: `OPEN_KARAOKE_OFFLINE_THREADS`を読む 2: `OPEN_KARAOKE_MAX_HEAVY_JOBS`を読む 3: 未設定はNone、不正値・UTF-8でない値は起動を拒否する]
///   引数: []
///   戻り値: [`Result<(Option<NonZeroUsize>, Option<NonZeroUsize>), Box<dyn std::error::Error>>`: 1つ目がスレッド上限、2つ目が重いジョブ上限。Noneは未設定または無制限]
/// }
fn read_worker_limits_env() -> Result<
    (
        Option<std::num::NonZeroUsize>,
        Option<std::num::NonZeroUsize>,
    ),
    Box<dyn std::error::Error>,
> {
    let worker_threads = read_offline_threads_env()?;
    let max_heavy_jobs = match std::env::var("OPEN_KARAOKE_MAX_HEAVY_JOBS") {
        Ok(text) => parse_max_heavy_jobs(&text)?,
        Err(std::env::VarError::NotPresent) => None,
        Err(error) => return Err(format!("OPEN_KARAOKE_MAX_HEAVY_JOBS: {error}").into()),
    };
    Ok((worker_threads, max_heavy_jobs))
}

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    // Bootstrap before opening a socket or starting Python. Refuse an interactive
    // terminal so a secret is never requested or echoed at a shell prompt.
    if io::stdin().is_terminal() {
        return Err("Launch Core through a desktop/CLI launcher with redirected stdin".into());
    }
    let session = CoreSession::read_from(&mut io::stdin().lock())?;
    let instance_id = session.instance_id();
    let (parent_closed, owner_lifetime) = oneshot::channel();
    std::thread::spawn(move || {
        // The first line is the entire protocol. EOF or unexpected further input
        // revokes the process lifetime; the launcher keeps the pipe open to own it.
        let _ = io::stdin().read(&mut [0_u8; 1]);
        let _ = parent_closed.send(());
    });

    let bind: SocketAddr = std::env::var("OPEN_KARAOKE_BIND")
        .unwrap_or_else(|_| "127.0.0.1:32145".to_owned())
        .parse()?;
    if !bind.ip().is_loopback() {
        return Err("Core must bind to loopback".into());
    }
    let listener = TcpListener::bind(bind).await?;
    let port = listener.local_addr()?.port();
    let executable = std::env::current_exe()?;
    let directory = executable
        .parent()
        .ok_or("Executable directory is missing")?;
    let python = RuntimeLayout::new(directory)
        .resolve_python(std::env::var_os("OPEN_KARAOKE_PYTHON").map(PathBuf::from));
    let layout = RuntimeLayout::new(directory);
    let media_tools = MediaTools::resolve(
        &layout,
        std::env::var_os("OPEN_KARAOKE_FFMPEG").map(PathBuf::from),
        std::env::var_os("OPEN_KARAOKE_FFPROBE").map(PathBuf::from),
    );
    report_bundled_ffmpeg(&layout);
    let data = std::env::var_os("OPEN_KARAOKE_DATA_DIR")
        .map(PathBuf::from)
        .or_else(|| std::env::var_os("LOCALAPPDATA").map(|p| PathBuf::from(p).join("OpenKaraoke")))
        .or_else(|| {
            std::env::var_os("HOME").map(|p| PathBuf::from(p).join(".local/share/OpenKaraoke"))
        })
        .ok_or("Set OPEN_KARAOKE_DATA_DIR to a writable application data directory")?;
    // 範囲外の値は暗黙に丸めず起動時に拒否する(未設定なら現行挙動)。
    // UTF-8でない値も未設定扱いにせず拒否する。
    let worker_priority = match std::env::var("OPEN_KARAOKE_WORKER_PRIORITY") {
        Ok(text) => WorkerPriority::parse(&text)?,
        Err(std::env::VarError::NotPresent) => WorkerPriority::Inherit,
        Err(error) => return Err(format!("OPEN_KARAOKE_WORKER_PRIORITY: {error}").into()),
    };
    let (worker_priority, warning) = worker_priority.effective();
    if let Some(warning) = warning {
        eprintln!("warning: {warning}");
    }
    let (worker_threads, max_heavy_jobs) = read_worker_limits_env()?;
    let live_scoring = read_live_scoring_env()?;
    let library = SongLibrary::open(data.join("artifacts"), data.join("songs"))?;
    let service = AnalysisService::start(AnalysisConfig {
        python,
        artifact_root: data.join("artifacts"),
        startup_timeout: Duration::from_secs(30),
        worker_priority,
        worker_threads,
    })
    .await
    .map_err(std::io::Error::other)?;
    let audio = AudioImportConfig::ffmpeg(
        data.join("artifacts"),
        media_tools.ffmpeg.clone(),
        media_tools.ffprobe.clone(),
    );
    // 取消・失敗で残った正規化成果物は7日で掃除する(取込済みの曲はコピー済みで影響しない)。
    // 起動(ready通知)を遅らせないよう裏で行い、長時間起動でも残らないよう1時間ごとに繰り返す。
    // 掃除タスクはCoreの終了まで走らせる(ハンドルは保持しない)。
    drop(audio.spawn_import_sweeper(IMPORT_SWEEP_INTERVAL, IMPORT_RETENTION));
    let state = AppState::with_analysis(service.client()).with_core_instance_id(instance_id);
    // 歌唱セッションの本番組み立て: 実ライブラリ + 既定の出力デバイス(選択UIは#110)。
    // 実マイク実装は実機ゲート後のため、採点を有効化しても現状は`unavailable`になる。
    let controller = Arc::new(build_controller_with_scoring(
        state.karaoke_host(),
        library.clone(),
        Arc::new(CpalOutputOpener::new()),
        live_scoring,
        Arc::new(UnimplementedMicrophone),
    ));
    let pump = KaraokePump::spawn(Arc::clone(&controller), DEFAULT_PUMP_INTERVAL)?;
    let state = state
        .with_karaoke_controller(controller)
        .with_song_library(library)
        .with_audio_import(audio)
        .with_media_tools(media_tools)
        .with_max_concurrent_heavy_jobs(max_heavy_jobs);
    let router = session.router(state.clone());
    if let Err(error) = publish_ready(port, instance_id) {
        // A launcher that exited during startup must not leave its worker behind.
        state.begin_shutdown().await;
        service.shutdown().await;
        return Err(error.into());
    }
    let result = tokio::select! {
        result = axum::serve(listener, router).into_future() => result,
        result = tokio::signal::ctrl_c() => result,
        _ = owner_lifetime => Ok(()),
    };
    // 駆動threadを止め、貸出中の出力を先に返す。
    drop(pump);
    state.begin_shutdown().await;
    service.shutdown().await;
    result?;
    Ok(())
}

/// {
///   責務: [歌唱採点のオプトイン設定を環境変数から読む]
///   処理: [1: 環境変数を読む 2: 未設定と0は無効、1は有効として解釈する 3: 不正な値・UTF-8でない値は起動時に拒否する]
///   引数: [なし（環境変数 `OPEN_KARAOKE_LIVE_SCORING` を参照する）]
///   戻り値: [`Result<bool, Box<dyn Error>>`: 有効ならtrue、不正な値はエラー]
/// }
///
/// # Errors
/// 0・1以外の値、またはUTF-8でない値の場合にエラーを返す。
fn read_live_scoring_env() -> Result<bool, Box<dyn std::error::Error>> {
    // 歌唱採点は明示的に有効化した時だけ接続する(未設定は無効)。
    match std::env::var(LIVE_SCORING_ENV) {
        Ok(text) => Ok(parse_live_scoring(Some(&text))?),
        Err(std::env::VarError::NotPresent) => Ok(parse_live_scoring(None)?),
        Err(error) => Err(format!("{LIVE_SCORING_ENV}: {error}").into()),
    }
}

/// { 処理: 同梱配置（manifestあり）の場合だけ同梱FFmpegを検査し、失敗はstderrへ警告する。
///   開発環境（manifestなし）では何もしない。起動は止めない（取り込み時に再検査される）。 }
/// 取り込み成果物を残す期間。公開済みの成果物もこの期間で消えるため、クライアントは超える参照を持てない。
const IMPORT_RETENTION: Duration = Duration::from_hours(7 * 24);
/// 取り込み成果物の掃除間隔(初回は起動直後)。
const IMPORT_SWEEP_INTERVAL: Duration = Duration::from_hours(1);

fn report_bundled_ffmpeg(layout: &RuntimeLayout) {
    let path = layout.manifest_path();
    if !path.is_file() {
        return;
    }
    let result = RuntimeManifest::load(&path)
        .map_err(|e| e.to_string())
        .and_then(|m| verify_bundle(layout, &m).map_err(|e| e.to_string()));
    if let Err(error) = result {
        eprintln!("warning: {RUNTIME_MANIFEST_FILE}: {error}");
    }
}

fn publish_ready(port: u16, instance_id: uuid::Uuid) -> io::Result<()> {
    // Readiness is credential-free and uses fallible I/O, not a broken-pipe panic.
    let mut output = io::stdout().lock();
    writeln!(
        output,
        "{}",
        serde_json::json!({
            "event": "core_ready",
            "api_version": CORE_API_VERSION,
            "instance_id": instance_id,
            "port": port,
        })
    )?;
    output.flush()
}
