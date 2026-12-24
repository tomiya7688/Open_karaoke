//! `audio.import` -> `analysis.song` chain (client chaining, issue #36) with a fake normalizer and
//! an in-process fake worker. Real `FFmpeg` and the real Python analysis stay Unverified.

use std::{
    path::PathBuf,
    sync::{Arc, Mutex},
    time::Duration,
};

use axum::{
    Json, Router,
    body::{Body, to_bytes},
    extract::State,
    http::{HeaderMap, Request, StatusCode},
    routing::{get, post},
};
use serde_json::{Value, json};
use tower::ServiceExt;
use uuid::Uuid;

use super::{AnalysisClient, Client, Ready, Session};
use crate::{
    AppState, Job, JobStatus, app, audio_import::NormalizedAudioMetadata,
    audio_job::AudioImportConfig,
};

const TOKEN: &str = "chain-test-token";
const WAV: &[u8] = b"RIFF fake normalized wav";

/// {
///   責務: [`Received`: 解析受付時点の記録(解析要求・読めた入力の中身・要約JSON)]
/// }
type Received = (Value, Vec<u8>, Value);

/// {
///   責務: [`FakeWorker`: Python解析サービスの代わりをする状態]
///   フィールド: [`root`: 共有成果物ルート, `instance_id`: 偽サービスの識別子, `job_id`: 偽Jobの識別子, `events`: 正規化と解析受付の発生順, `received`: 受け取った解析要求と、受付時点で読めた入力と要約]
/// }
#[derive(Clone)]
struct FakeWorker {
    root: PathBuf,
    instance_id: Uuid,
    job_id: Uuid,
    events: Arc<Mutex<Vec<&'static str>>>,
    received: Arc<Mutex<Vec<Received>>>,
}

impl FakeWorker {
    /// {
    ///   責務: [`FakeWorker::snapshot`: 解析サービス形式のJob応答を作る]
    ///   処理: [1: 識別子・状態・進捗・成果物を組み立てる]
    ///   引数: [`&self`, `status`: 状態, `artifacts`: 成果物参照]
    ///   戻り値: [応答JSON]
    /// }
    fn snapshot(&self, status: &str, artifacts: &[String]) -> Value {
        json!({
            "id": self.job_id,
            "instance_id": self.instance_id,
            "status": status,
            "progress": if status == "completed" { 1.0 } else { 0.0 },
            "stage": status,
            "artifacts": artifacts,
        })
    }

    /// {
    ///   責務: [`FakeWorker::result_ref`: 偽の解析結果の成果物参照を返す]
    ///   処理: [1: 識別子から相対パスを組み立てる]
    ///   引数: [`&self`]
    ///   戻り値: [共有ルートからの相対参照]
    /// }
    fn result_ref(&self) -> String {
        format!("jobs/{}/{}/song.json", self.instance_id, self.job_id)
    }
}

/// {
///   責務: [`submit`: `POST /analysis/song`を受け、受付時点で入力成果物が読めることを記録する]
///   処理: [1: tokenを確認する, 2: `input_artifact`を共有ルートで解決して読む, 3: 隣の`normalized.json`を読む, 4: 記録してqueuedを返す]
///   引数: [`worker`: 偽サービス, `headers`: 要求ヘッダ, `body`: 解析要求]
///   戻り値: [queuedのJob応答]
/// }
async fn submit(
    State(worker): State<FakeWorker>,
    headers: HeaderMap,
    Json(body): Json<Value>,
) -> Json<Value> {
    assert_eq!(headers["authorization"], format!("Bearer {TOKEN}").as_str());
    let input = worker.root.join(body["input_artifact"].as_str().unwrap());
    let audio = std::fs::read(&input).unwrap();
    let summary =
        serde_json::from_slice(&std::fs::read(input.with_file_name("normalized.json")).unwrap())
            .unwrap();
    worker.events.lock().unwrap().push("analysis");
    worker.received.lock().unwrap().push((body, audio, summary));
    Json(worker.snapshot("queued", &[]))
}

/// {
///   責務: [`poll`: `GET /jobs/{id}`に完了と結果成果物を返す]
///   処理: [1: 結果ファイルを共有ルートへ書く, 2: completedを返す]
///   引数: [`worker`: 偽サービス]
///   戻り値: [completedのJob応答]
/// }
async fn poll(State(worker): State<FakeWorker>) -> Json<Value> {
    let reference = worker.result_ref();
    let path = worker.root.join(&reference);
    std::fs::create_dir_all(path.parent().unwrap()).unwrap();
    std::fs::write(path, b"{}").unwrap();
    Json(worker.snapshot("completed", &[reference]))
}

/// {
///   責務: [`client_for`: 偽サービスをループバックで起動し、接続済みの`AnalysisClient`を作る]
///   処理: [1: 空きポートで待ち受ける, 2: 子プロセスを起動せず`Session`を直接組み立てる]
///   引数: [`worker`: 偽サービス]
///   戻り値: [`AnalysisClient`]
/// }
async fn client_for(worker: FakeWorker) -> AnalysisClient {
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let port = listener.local_addr().unwrap().port();
    let instance_id = worker.instance_id;
    let router = Router::new()
        .route("/analysis/song", post(submit))
        .route("/jobs/{id}", get(poll))
        .with_state(worker);
    tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });
    let client = AnalysisClient::default();
    *client.session.write().await = Some(Session {
        ready: Ready {
            port,
            pid: std::process::id(),
            parent_pid: None,
            instance_id,
            protocol_version: 1,
        },
        token: TOKEN.to_owned(),
        http: Client::builder().no_proxy().build().unwrap(),
    });
    client
}

/// {
///   責務: [`run_job`: CoreへJobを投入し、終端状態になるまで待つ]
///   処理: [1: `POST /jobs`で202を確認する, 2: 10秒を上限に`GET /jobs/{id}`を繰り返す]
///   引数: [`router`: `Core`の`Router`, `body`: Job作成要求]
///   戻り値: [終端状態の`Job`]
/// }
async fn run_job(router: &Router, body: Value) -> Job {
    let request = |method: &str, path: String, body: Body| {
        Request::builder()
            .method(method)
            .uri(path)
            .header("content-type", "application/json")
            .header("x-open-karaoke-api-version", "1")
            .body(body)
            .unwrap()
    };
    let send = async |request: Request<Body>| {
        let response: axum::response::Response = router.clone().oneshot(request).await.unwrap();
        let status = response.status();
        let bytes = to_bytes(response.into_body(), 1024 * 1024).await.unwrap();
        (status, serde_json::from_slice::<Value>(&bytes).unwrap())
    };
    let (status, value) = send(request(
        "POST",
        "/jobs".to_owned(),
        Body::from(body.to_string()),
    ))
    .await;
    assert_eq!(status, StatusCode::ACCEPTED, "{value}");
    let id = value["id"].as_str().unwrap().to_owned();
    let wait = async {
        loop {
            let (_, value) = send(request("GET", format!("/jobs/{id}"), Body::empty())).await;
            let job: Job = serde_json::from_value(value).unwrap();
            if job.status.terminal() {
                break job;
            }
            tokio::time::sleep(Duration::from_millis(5)).await;
        }
    };
    tokio::time::timeout(Duration::from_secs(10), wait)
        .await
        .unwrap()
}

/// {
///   責務: [`imported_audio_becomes_the_analysis_input`: 入力→正規化成果物→解析入力の順序と参照が保たれることを検証する]
///   処理: [1: 偽の正規化と偽の解析サービスを持つCoreを作る, 2: `audio.import`を完了させる, 3: `original_48k.wav`の参照で`analysis.song`を実行する, 4: 順序・参照・受付時点の内容・解析成果物を確認する]
///   引数: [[]]
///   戻り値: [[]]
/// }
#[tokio::test]
async fn imported_audio_becomes_the_analysis_input() {
    let temp = tempfile::tempdir().unwrap();
    let source = temp.path().join("source.mp3");
    std::fs::write(&source, b"source bytes").unwrap();
    let artifacts = temp.path().join("artifacts");
    let worker = FakeWorker {
        root: artifacts.clone(),
        instance_id: Uuid::new_v4(),
        job_id: Uuid::new_v4(),
        events: Arc::default(),
        received: Arc::default(),
    };
    let events = Arc::clone(&worker.events);
    let expected_source = source.clone();
    let audio = AudioImportConfig::with_normalizer(
        artifacts,
        Arc::new(move |input, output, _| {
            assert_eq!(input, expected_source);
            std::fs::write(output, WAV).unwrap();
            events.lock().unwrap().push("normalize");
            Ok(NormalizedAudioMetadata {
                sample_rate: 48_000,
                channels: 2,
                duration_samples: 9600,
                audio_sha256: Some("ab".repeat(32)),
            })
        }),
    );
    let client = client_for(worker.clone()).await;
    let router = app(AppState::with_analysis(client).with_audio_import(audio));

    let imported = run_job(
        &router,
        json!({"kind":"audio.import","audio_import":{"source_path":source}}),
    )
    .await;
    assert_eq!(
        imported.status,
        JobStatus::Completed,
        "{:?}",
        imported.error
    );
    let input = imported
        .artifacts
        .iter()
        .find(|reference| reference.ends_with("/original_48k.wav"))
        .unwrap();
    assert_eq!(input, &format!("imports/{}/original_48k.wav", imported.id));

    let analyzed = run_job(
        &router,
        json!({"kind":"analysis.song","analysis":{"input_artifact":input,"options":{"title":"chain"}}}),
    )
    .await;
    assert_eq!(
        analyzed.status,
        JobStatus::Completed,
        "{:?}",
        analyzed.error
    );
    assert_eq!(analyzed.artifacts, [worker.result_ref()]);

    assert_eq!(*worker.events.lock().unwrap(), ["normalize", "analysis"]);
    let received = worker.received.lock().unwrap();
    assert_eq!(received.len(), 1);
    let (request, audio_bytes, summary) = &received[0];
    assert_eq!(request["input_artifact"], input.as_str());
    assert_eq!(request["options"]["title"], "chain");
    assert_eq!(audio_bytes, WAV);
    assert_eq!(summary["audio_artifact"], input.as_str());
    assert_eq!(summary["duration_samples"], 9600);
}
