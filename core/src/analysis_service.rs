//! Supervised loopback Python process. A job pins one service instance and is never replayed.

use std::{
    path::{Path, PathBuf},
    process::Stdio,
    sync::Arc,
    time::Duration,
};

use reqwest::{Client, Method, redirect::Policy};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use tokio::{
    fs,
    process::{Child, Command},
    sync::{RwLock, oneshot},
    task::JoinHandle,
    time::{Instant, sleep},
};
use uuid::Uuid;

/// 応答遅れなど一時的に起きうる通信失敗を示すエラー文頭。状態確認の再試行判定に使う。
pub(crate) const TRANSIENT_UNAVAILABLE_PREFIX: &str = "analysis_unavailable: transient:";

#[derive(Clone)]
pub struct AnalysisConfig {
    pub python: PathBuf,
    pub artifact_root: PathBuf,
    pub startup_timeout: Duration,
    /// Python worker子プロセスのOS優先度(Issue #43 43.3)。既定は`Inherit`。
    pub worker_priority: crate::inference_policy::WorkerPriority,
    /// Python worker子プロセスのスレッド数上限(Issue #43 43.3)。`None`は現行挙動(環境変数を渡さない)。
    pub worker_threads: Option<std::num::NonZeroUsize>,
}

#[derive(Clone, Deserialize)]
struct Ready {
    port: u16,
    pid: u32,
    /// 起動した解析プロセスの親PID。venvのランチャー経由の時だけ、ランチャー(=Coreが起動した子)と一致する。
    #[serde(default)]
    parent_pid: Option<u32>,
    instance_id: Uuid,
    protocol_version: u32,
}

#[derive(Clone)]
pub(crate) struct Session {
    ready: Ready,
    token: String,
    http: Client,
}

#[derive(Clone, Default)]
pub struct AnalysisClient {
    session: Arc<RwLock<Option<Session>>>,
}

pub struct AnalysisService {
    client: AnalysisClient,
    stop: Option<oneshot::Sender<()>>,
    task: Option<JoinHandle<()>>,
}

struct Running {
    child: Child,
    ready_file: PathBuf,
    session: Session,
}

#[derive(Clone, Debug, Default, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct AnalysisRequest {
    pub model_id: Option<String>,
    pub input_artifact: Option<String>,
    #[serde(default)]
    pub options: serde_json::Map<String, Value>,
}

#[derive(Deserialize)]
pub(crate) struct RemoteError {
    pub code: String,
    pub message: String,
}

#[derive(Deserialize)]
pub(crate) struct RemoteJob {
    pub id: Uuid,
    pub instance_id: Uuid,
    pub status: String,
    pub progress: f32,
    pub stage: String,
    pub error: Option<RemoteError>,
    pub artifacts: Vec<String>,
    #[serde(flatten)]
    pub provenance: crate::model_plan::ModelProvenance,
}

impl Session {
    async fn request(
        &self,
        method: Method,
        path: &str,
        body: Option<Value>,
    ) -> Result<Value, String> {
        let mut request = self
            .http
            .request(
                method,
                format!("http://127.0.0.1:{}/{path}", self.ready.port),
            )
            .bearer_auth(&self.token);
        if let Some(body) = body {
            request = request.json(&body);
        }
        let response = request.send().await.map_err(|e| {
            // 接続拒否は相手プロセスが落ちている合図なので、一時的な失敗として扱わない。
            // タイムアウトやリセットなどは、重い処理中の応答遅れとして再試行できる。
            if e.is_connect() {
                format!("analysis_unavailable: {e}")
            } else {
                format!("{TRANSIENT_UNAVAILABLE_PREFIX} {e}")
            }
        })?;
        let status = response.status();
        let value: Value = response
            .json()
            .await
            .map_err(|e| format!("analysis_protocol: {e}"))?;
        if !status.is_success() {
            let code = value["error"]["code"].as_str().unwrap_or("analysis_error");
            let message = value["error"]["message"]
                .as_str()
                .unwrap_or("Analysis request failed");
            return Err(format!("{code}: {message}"));
        }
        Ok(value)
    }

    async fn health(&self) -> Result<Value, String> {
        let value = self.request(Method::GET, "health", None).await?;
        if value["service"] != "open-karaoke-analysis"
            || value["status"] != "ok"
            || value["protocol_version"] != 1
            || value["pid"] != self.ready.pid
            || value["instance_id"] != self.ready.instance_id.to_string()
        {
            return Err("analysis_protocol: service identity mismatch".to_owned());
        }
        Ok(value)
    }

    pub(crate) async fn submit(
        &self,
        role: &str,
        request: &AnalysisRequest,
    ) -> Result<RemoteJob, String> {
        let body = serde_json::to_value(request).map_err(|e| e.to_string())?;
        let value = self
            .request(Method::POST, &format!("analysis/{role}"), Some(body))
            .await?;
        self.decode_job(value)
    }

    pub(crate) async fn job(&self, id: Uuid) -> Result<RemoteJob, String> {
        let value = self
            .request(Method::GET, &format!("jobs/{id}"), None)
            .await?;
        let job = self.decode_job(value)?;
        if job.id != id {
            return Err("analysis_protocol: job identity mismatch".to_owned());
        }
        Ok(job)
    }

    pub(crate) async fn cancel(&self, id: Uuid) -> Result<(), String> {
        self.request(Method::POST, &format!("jobs/{id}/cancel"), None)
            .await?;
        Ok(())
    }

    fn decode_job(&self, value: Value) -> Result<RemoteJob, String> {
        let job: RemoteJob =
            serde_json::from_value(value).map_err(|e| format!("analysis_protocol: {e}"))?;
        if job.instance_id != self.ready.instance_id || !(0.0..=1.0).contains(&job.progress) {
            return Err("analysis_protocol: invalid instance or progress".to_owned());
        }
        Ok(job)
    }
}

impl AnalysisClient {
    pub(crate) async fn lease(&self) -> Result<Session, String> {
        self.session
            .read()
            .await
            .clone()
            .ok_or_else(|| "analysis_unavailable: service is stopped or recovering".to_owned())
    }

    /// Read the authenticated health endpoint of the current child.
    ///
    /// # Errors
    /// Returns an error during recovery, after shutdown, or on a protocol mismatch.
    pub async fn health(&self) -> Result<Value, String> {
        self.lease().await?.health().await
    }

    /// List registered adapters without loading inference models.
    ///
    /// # Errors
    /// Returns an error when the service or its REST response is unavailable.
    pub async fn models(&self) -> Result<Value, String> {
        self.lease()
            .await?
            .request(Method::GET, "models", None)
            .await
    }

    /// List user-placed model packages found under `models/` with their availability.
    ///
    /// # Errors
    /// Returns an error when the service or its REST response is unavailable.
    pub async fn model_packages(&self) -> Result<Value, String> {
        self.lease()
            .await?
            .request(Method::GET, "model-packages", None)
            .await
    }

    /// Read the saved per-role model choice (stale choices are already dropped).
    ///
    /// # Errors
    /// Returns an error when the service or its REST response is unavailable.
    pub async fn model_selection(&self) -> Result<Value, String> {
        self.lease()
            .await?
            .request(Method::GET, "model-selection", None)
            .await
    }

    /// Save or clear (`model_id` null) the model choice of one role.
    ///
    /// # Errors
    /// Returns `code: message` from the service (for example `model_not_selectable`),
    /// or an error when the service is unavailable.
    pub async fn set_model_selection(
        &self,
        role: &str,
        model_id: Option<&str>,
    ) -> Result<Value, String> {
        self.lease()
            .await?
            .request(
                Method::POST,
                "model-selection",
                Some(serde_json::json!({"role": role, "model_id": model_id})),
            )
            .await
    }
}

impl AnalysisService {
    /// Start Python, authenticate its readiness handshake, and supervise its lifetime.
    ///
    /// # Errors
    /// Returns an error for invalid paths, spawn failure, protocol mismatch or startup timeout.
    pub async fn start(mut config: AnalysisConfig) -> Result<Self, String> {
        fs::create_dir_all(&config.artifact_root)
            .await
            .map_err(|e| e.to_string())?;
        config.artifact_root = fs::canonicalize(&config.artifact_root)
            .await
            .map_err(|e| e.to_string())?;
        let http = Client::builder()
            .no_proxy()
            .redirect(Policy::none())
            .timeout(Duration::from_secs(3))
            .build()
            .map_err(|e| e.to_string())?;
        let running = launch(&config, &http).await?;
        let client = AnalysisClient::default();
        *client.session.write().await = Some(running.session.clone());
        let (stop, receiver) = oneshot::channel();
        let task = tokio::spawn(supervise(config, http, running, client.clone(), receiver));
        Ok(Self {
            client,
            stop: Some(stop),
            task: Some(task),
        })
    }

    #[must_use]
    pub fn client(&self) -> AnalysisClient {
        self.client.clone()
    }

    /// Stop accepting new analysis, request cooperative shutdown, then reap the child.
    pub async fn shutdown(mut self) {
        if let Some(stop) = self.stop.take() {
            let _ = stop.send(());
        }
        if let Some(task) = self.task.take() {
            let _ = task.await;
        }
    }
}

impl Drop for AnalysisService {
    fn drop(&mut self) {
        // Also signals on early-return paths; the supervisor owns and reaps the child.
        if let Some(stop) = self.stop.take() {
            let _ = stop.send(());
        }
    }
}

/// Environment variable `CPython`'s Windows venv redirector passes to the base interpreter.
const VENV_LAUNCHER_ENV: &str = "__PYVENV_LAUNCHER__";

/// Base interpreter of a Windows venv `Scripts\python.exe`, read from `<venv>\pyvenv.cfg`.
/// `None` means `python` is not a resolvable venv redirector and is spawned as configured.
fn venv_base_interpreter(python: &Path) -> Option<PathBuf> {
    let scripts = python.parent()?;
    if !scripts
        .file_name()?
        .to_string_lossy()
        .eq_ignore_ascii_case("Scripts")
    {
        return None;
    }
    let config = std::fs::read_to_string(scripts.parent()?.join("pyvenv.cfg")).ok()?;
    let home = config.lines().find_map(|line| {
        let (key, value) = line.split_once('=')?;
        key.trim()
            .eq_ignore_ascii_case("home")
            .then(|| PathBuf::from(value.trim()))
    })?;
    let base = home.join(python.file_name()?);
    base.is_file().then_some(base)
}

/// {
///   責務: [`apply_worker_priority`: worker子プロセスの起動前にOS優先度を設定する]
///   処理: [1: Windowsではpriority classをcreation flagsへ設定, 2: inheritと非Windowsでは何もしない]
///   引数: [command: 起動前のコマンド, priority: 方針]
///   戻り値: []
///   副作用: [commandのcreation flagsを変更する]
/// }
fn apply_worker_priority(command: &mut Command, priority: crate::inference_policy::WorkerPriority) {
    #[cfg(windows)]
    {
        let flags = priority.creation_flags();
        if flags != 0 {
            command.creation_flags(flags);
        }
    }
    #[cfg(not(windows))]
    {
        let _ = (command, priority);
    }
}

/// {
///   責務: [`apply_worker_threads`: worker子プロセスへスレッド数上限を環境変数で渡す]
///   処理: [1: 未設定なら何もしない, 2: 設定があれば`WORKER_THREAD_ENV_VARS`の各変数へ同じ値を設定]
///   引数: [command: 起動前のコマンド, threads: スレッド数上限(Noneは未設定)]
///   戻り値: []
///   副作用: [commandの環境変数を変更する]
/// }
fn apply_worker_threads(command: &mut Command, threads: Option<std::num::NonZeroUsize>) {
    if let Some(threads) = threads {
        for name in crate::inference_policy::WORKER_THREAD_ENV_VARS {
            command.env(name, threads.to_string());
        }
    }
}

async fn launch(config: &AnalysisConfig, http: &Client) -> Result<Running, String> {
    let runtime = config.artifact_root.join(".runtime");
    fs::create_dir_all(&runtime)
        .await
        .map_err(|e| e.to_string())?;
    let ready_file = runtime.join(format!("{}.json", Uuid::new_v4()));
    let token = format!("{}{}", Uuid::new_v4(), Uuid::new_v4());
    // A venv redirector would spawn the base interpreter as a grandchild; start the base directly
    // as that venv so the handshake PID is our child's PID (#82).
    let mut command = if let Some(base) = cfg!(windows)
        .then(|| venv_base_interpreter(&config.python))
        .flatten()
    {
        let mut command = Command::new(base);
        command.env(VENV_LAUNCHER_ENV, &config.python);
        command
    } else {
        let mut command = Command::new(&config.python);
        command.env_remove(VENV_LAUNCHER_ENV);
        command
    };
    apply_worker_priority(&mut command, config.worker_priority);
    apply_worker_threads(&mut command, config.worker_threads);
    let mut child = command
        .args(["-m", "open_karaoke_analysis", "--artifact-root"])
        .arg(&config.artifact_root)
        .arg("--ready-file")
        .arg(&ready_file)
        .env("OPEN_KARAOKE_ANALYSIS_TOKEN", &token)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::inherit())
        .kill_on_drop(true)
        .spawn()
        .map_err(|e| format!("analysis_spawn: {e}"))?;
    let result = wait_ready(
        &mut child,
        &ready_file,
        &token,
        http,
        config.startup_timeout,
    )
    .await;
    match result {
        Ok(session) => Ok(Running {
            child,
            ready_file,
            session,
        }),
        Err(error) => {
            let _ = child.kill().await;
            let _ = child.wait().await;
            let _ = fs::remove_file(&ready_file).await;
            Err(error)
        }
    }
}

async fn wait_ready(
    child: &mut Child,
    ready_file: &Path,
    token: &str,
    http: &Client,
    timeout: Duration,
) -> Result<Session, String> {
    let deadline = Instant::now() + timeout;
    loop {
        if let Some(status) = child.try_wait().map_err(|e| e.to_string())? {
            return Err(format!("analysis_startup: child exited with {status}"));
        }
        if let Ok(bytes) = fs::read(ready_file).await {
            let ready: Ready =
                serde_json::from_slice(&bytes).map_err(|e| format!("analysis_handshake: {e}"))?;
            if ready.port == 0 || ready.protocol_version != 1 {
                return Err("analysis_handshake: invalid port or protocol version".to_owned());
            }
            // 本体のPIDか、Coreが起動した子(venvのランチャー)の直下の子であることだけを認める。
            // 無関係なプロセスの応答は、どちらの条件も満たさないため拒否される。
            let spawned = child.id();
            if spawned.is_none() || (Some(ready.pid) != spawned && ready.parent_pid != spawned) {
                return Err(format!(
                    "analysis_handshake: ready PID {} (parent {:?}) is not the spawned child {:?}",
                    ready.pid, ready.parent_pid, spawned
                ));
            }
            let session = Session {
                ready,
                token: token.to_owned(),
                http: http.clone(),
            };
            session.health().await?;
            return Ok(session);
        }
        if Instant::now() >= deadline {
            return Err("analysis_startup_timeout: no ready handshake".to_owned());
        }
        sleep(Duration::from_millis(50)).await;
    }
}

async fn stop_child(running: &mut Running) {
    // 待機後はidが失われるため、起動した子のPIDを先に控える。
    #[cfg(windows)]
    let launched = running.child.id();
    let _ = running
        .session
        .request(Method::POST, "shutdown", None)
        .await;
    if tokio::time::timeout(Duration::from_secs(5), running.child.wait())
        .await
        .is_err()
    {
        let _ = running.child.kill().await;
    }
    let _ = running.child.wait().await;
    // ランチャー経由の時は、ランチャーが先に終了していても本体が残り得るため、結果に関わらず本体を子孫ごと止める(既に無ければ無害)。
    #[cfg(windows)]
    if Some(running.session.ready.pid) != launched {
        let _ = Command::new("taskkill")
            .args(["/PID", &running.session.ready.pid.to_string(), "/T", "/F"])
            .output()
            .await;
    }
    let _ = fs::remove_file(&running.ready_file).await;
}

async fn supervise(
    config: AnalysisConfig,
    http: Client,
    mut running: Running,
    client: AnalysisClient,
    mut stop: oneshot::Receiver<()>,
) {
    let mut restarts = 0_u32;
    let mut failures = 0_u32;
    loop {
        tokio::select! {
            _ = &mut stop => break,
            () = sleep(Duration::from_millis(500)) => {}
        }
        let exited = !matches!(running.child.try_wait(), Ok(None));
        if !exited && running.session.health().await.is_ok() {
            failures = 0;
            continue;
        }
        failures += 1;
        if !exited && failures < 3 {
            continue;
        }
        *client.session.write().await = None;
        stop_child(&mut running).await;
        let mut replacement = None;
        while restarts < 3 {
            restarts += 1;
            tokio::select! {
                _ = &mut stop => return,
                () = sleep(Duration::from_millis(200 * u64::from(restarts))) => {}
            }
            match launch(&config, &http).await {
                Ok(next) => {
                    replacement = Some(next);
                    break;
                }
                Err(error) => eprintln!("Analysis restart {restarts} failed: {error}"),
            }
        }
        let Some(next) = replacement else {
            eprintln!("Analysis service exhausted its restart budget");
            return;
        };
        running = next;
        failures = 0;
        *client.session.write().await = Some(running.session.clone());
    }
    *client.session.write().await = None;
    stop_child(&mut running).await;
}

#[cfg(test)]
mod chain_tests;

#[cfg(test)]
mod tests {
    use super::{Command, venv_base_interpreter};
    use std::fs;

    fn venv(cfg: Option<&str>) -> (tempfile::TempDir, std::path::PathBuf) {
        let root = tempfile::tempdir().unwrap();
        let scripts = root.path().join("venv").join("Scripts");
        fs::create_dir_all(&scripts).unwrap();
        fs::create_dir_all(root.path().join("base")).unwrap();
        fs::write(root.path().join("base").join("python.exe"), b"").unwrap();
        if let Some(cfg) = cfg {
            fs::write(root.path().join("venv").join("pyvenv.cfg"), cfg).unwrap();
        }
        let python = scripts.join("python.exe");
        (root, python)
    }

    #[test]
    fn venv_redirector_resolves_to_home_interpreter() {
        let (root, python) = venv(None);
        let home = root.path().join("base");
        let cfg = format!(
            "Home = {}\ninclude-system-site-packages = false\n",
            home.display()
        );
        fs::write(root.path().join("venv").join("pyvenv.cfg"), cfg).unwrap();
        assert_eq!(
            venv_base_interpreter(&python),
            Some(home.join("python.exe"))
        );
    }

    #[test]
    fn non_venv_or_unresolvable_python_is_spawned_as_configured() {
        let (_root, python) = venv(None);
        assert_eq!(venv_base_interpreter(&python), None, "no pyvenv.cfg");
        let (_root, python) = venv(Some("version = 3.12\n"));
        assert_eq!(venv_base_interpreter(&python), None, "no home key");
        let (root, python) = venv(None);
        let missing = root.path().join("missing");
        let cfg = format!("home = {}\n", missing.display());
        fs::write(root.path().join("venv").join("pyvenv.cfg"), cfg).unwrap();
        assert_eq!(
            venv_base_interpreter(&python),
            None,
            "base interpreter missing"
        );
        assert_eq!(venv_base_interpreter(std::path::Path::new("python")), None);
        let (root, _python) = venv(Some("home = x\n"));
        let elsewhere = root.path().join("venv").join("bin").join("python.exe");
        assert_eq!(venv_base_interpreter(&elsewhere), None, "not Scripts");
    }

    /// {
    ///   責務: [`worker_threads_env_is_set_only_when_configured`: スレッド数上限が設定時だけ全変数へ渡ることを検証する]
    ///   処理: [1: Noneでは環境変数を設定しない, 2: Someでは全変数へ同じ値を設定する]
    ///   引数: []
    ///   戻り値: []
    /// }
    #[test]
    fn worker_threads_env_is_set_only_when_configured() {
        use std::ffi::OsStr;
        let mut unset = Command::new("python3");
        super::apply_worker_threads(&mut unset, None);
        assert_eq!(unset.as_std().get_envs().count(), 0);

        let mut set = Command::new("python3");
        super::apply_worker_threads(&mut set, std::num::NonZeroUsize::new(3));
        for name in crate::inference_policy::WORKER_THREAD_ENV_VARS {
            let value = set
                .as_std()
                .get_envs()
                .find(|(key, _)| *key == OsStr::new(name))
                .and_then(|(_, value)| value);
            assert_eq!(value, Some(OsStr::new("3")), "{name}");
        }
    }
}
