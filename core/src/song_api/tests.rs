//! Seed completed analysis Jobs in-process; the product never exposes this fixture hook.
#![allow(clippy::doc_markdown)] // JSON風宣言コメントがsnake_caseやHTTP名を含む
#[path = "../../tests/support/song_export.rs"]
mod fixture;

use std::{sync::Arc, time::Duration};

use axum::{
    Router,
    body::{Body, to_bytes},
    http::{Request, StatusCode},
};
use serde_json::{Value, json};
use tokio::sync::broadcast;
use tower::ServiceExt;
use uuid::Uuid;

use crate::{
    AppState, Job, JobRecord, JobStatus, app,
    song_library::{ImportControl, SongLibrary},
};

async fn call(router: &Router, method: &str, path: &str, body: Value) -> (StatusCode, Value) {
    let response = router
        .clone()
        .oneshot(
            Request::builder()
                .method(method)
                .uri(path)
                .header("content-type", "application/json")
                .header("x-open-karaoke-api-version", "1")
                .body(Body::from(body.to_string()))
                .unwrap(),
        )
        .await
        .unwrap();
    let status = response.status();
    let bytes = to_bytes(response.into_body(), 16 * 1024 * 1024)
        .await
        .unwrap();
    (
        status,
        serde_json::from_slice(&bytes).unwrap_or(Value::Null),
    )
}

async fn setup() -> (tempfile::TempDir, AppState, Job) {
    let root = tempfile::tempdir().unwrap();
    let artifacts = root.path().join("artifacts");
    let library = SongLibrary::open(&artifacts, root.path().join("songs")).unwrap();
    let (source, _) = fixture::build(&artifacts);
    let source: Job = serde_json::from_value(source).unwrap();
    let state = AppState::new().with_song_library(library);
    state.jobs.write().await.insert(
        source.id,
        JobRecord {
            snapshot: source.clone(),
            cancelled: false,
            import_control: None,
            events: broadcast::channel(64).0,
        },
    );
    (root, state, source)
}

async fn import(router: &Router, source: Uuid) -> Job {
    let (status, value) = call(
        router,
        "POST",
        "/jobs",
        json!({
            "kind":"song.import", "song_import":{"analysis_job_id":source},
        }),
    )
    .await;
    assert_eq!(status, StatusCode::ACCEPTED, "{value}");
    let created: Job = serde_json::from_value(value).unwrap();
    assert_eq!(created.status, JobStatus::Queued);
    let wait = async {
        loop {
            let (status, value) =
                call(router, "GET", &format!("/jobs/{}", created.id), Value::Null).await;
            assert_eq!(status, StatusCode::OK);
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

#[tokio::test]
async fn import_job_publishes_audio_and_library_identity_then_reuses_it() {
    let (root, state, source) = setup().await;
    let router = app(state.clone());
    let done = import(&router, source.id).await;
    assert_eq!(done.status, JobStatus::Completed, "{:?}", done.error);
    let registered = done.imported_song.unwrap();
    assert!(!registered.reused && done.artifacts.is_empty());
    let (status, page) = call(&router, "GET", "/songs?limit=1", Value::Null).await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(page["songs"][0]["song_id"], registered.song_id.to_string());
    let (status, bundle) = call(
        &router,
        "GET",
        &format!("/songs/{}", registered.song_id),
        Value::Null,
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(bundle["song"]["title"], "合成・登録テスト");
    let directory = root
        .path()
        .join("songs")
        .join(registered.song_id.to_string());
    for name in ["original_48k.wav", "vocals.wav", "accompaniment.wav"] {
        assert!(directory.join("audio").join(name).is_file());
    }
    let retry = import(&router, source.id).await;
    assert_eq!(retry.imported_song.unwrap().song_id, registered.song_id);
    assert!(retry.imported_song.unwrap().reused);
    assert_eq!(
        state.snapshot(source.id).await.unwrap().artifacts,
        source.artifacts
    );
    assert!(
        state
            .snapshot(source.id)
            .await
            .unwrap()
            .imported_song
            .is_none()
    );
}

#[tokio::test]
async fn invalid_source_job_and_import_requests_have_explicit_errors() {
    let (_root, state, source) = setup().await;
    let router = app(state.clone());
    for (body, expected) in [
        (json!({"kind":"song.import"}), StatusCode::BAD_REQUEST),
        (
            json!({"kind":"test","song_import":{"analysis_job_id":source.id}}),
            StatusCode::BAD_REQUEST,
        ),
        (
            json!({"kind":"song.import","song_import":{"analysis_job_id":Uuid::new_v4()}}),
            StatusCode::NOT_FOUND,
        ),
        (
            json!({"kind":"song.import","song_import":{"analysis_job_id":source.id,"path":"../escape"}}),
            StatusCode::UNPROCESSABLE_ENTITY,
        ),
    ] {
        assert_eq!(call(&router, "POST", "/jobs", body).await.0, expected);
    }
    state
        .jobs
        .write()
        .await
        .get_mut(&source.id)
        .unwrap()
        .snapshot
        .status = JobStatus::Running;
    assert_eq!(
        call(
            &router,
            "POST",
            "/jobs",
            json!({"kind":"song.import","song_import":{"analysis_job_id":source.id}})
        )
        .await
        .0,
        StatusCode::CONFLICT
    );
    assert_eq!(
        call(&app(AppState::new()), "GET", "/songs", Value::Null)
            .await
            .0,
        StatusCode::SERVICE_UNAVAILABLE
    );
    assert_eq!(
        call(&router, "GET", "/songs?limit=0", Value::Null).await.0,
        StatusCode::BAD_REQUEST
    );
    assert_eq!(
        call(
            &router,
            "GET",
            &format!("/songs/{}", Uuid::new_v4()),
            Value::Null
        )
        .await
        .0,
        StatusCode::NOT_FOUND
    );
}

#[tokio::test]
async fn copy_failure_does_not_advertise_imported_song_or_mutate_source_job() {
    let (root, state, source) = setup().await;
    std::fs::remove_file(root.path().join("artifacts").join(&source.artifacts[0])).unwrap();
    let router = app(state.clone());
    let failed = import(&router, source.id).await;
    assert_eq!(failed.status, JobStatus::Failed);
    assert!(failed.imported_song.is_none() && failed.artifacts.is_empty());
    assert!(failed.error.is_some());
    assert_eq!(
        call(&router, "GET", "/songs", Value::Null).await.1["songs"],
        json!([])
    );
    assert_eq!(
        state.snapshot(source.id).await.unwrap().status,
        JobStatus::Completed
    );
}

#[tokio::test]
async fn bounded_io_and_shutdown_stop_new_work_and_revoke_pending_imports() {
    let (_root, state, source) = setup().await;
    let router = app(state.clone());
    let library = state.song_library.as_ref().unwrap();
    let permits = Arc::clone(&library.budget)
        .acquire_many_owned(4)
        .await
        .unwrap();
    assert_eq!(
        call(&router, "GET", "/songs", Value::Null).await.0,
        StatusCode::TOO_MANY_REQUESTS
    );
    assert_eq!(
        call(
            &router,
            "POST",
            "/jobs",
            json!({"kind":"song.import","song_import":{"analysis_job_id":source.id}})
        )
        .await
        .0,
        StatusCode::TOO_MANY_REQUESTS
    );
    drop(permits);
    let control = Arc::new(ImportControl::default());
    {
        let mut jobs = state.jobs.write().await;
        let record = jobs.get_mut(&source.id).unwrap();
        record.snapshot.status = JobStatus::Running;
        record.import_control = Some(Arc::clone(&control));
    }
    state.begin_shutdown().await;
    assert!(control.checkpoint().is_err());
    assert!(state.cancelled(source.id).await);
    assert_eq!(
        call(&router, "GET", "/songs", Value::Null).await.0,
        StatusCode::SERVICE_UNAVAILABLE
    );
    assert_eq!(
        call(&router, "POST", "/jobs", json!({"kind":"test"}))
            .await
            .0,
        StatusCode::SERVICE_UNAVAILABLE
    );
}

#[tokio::test]
async fn song_routes_keep_origin_and_version_guards() {
    let (_root, state, _) = setup().await;
    let router = app(state);
    for (name, value, expected) in [
        ("origin", "https://example.invalid", StatusCode::FORBIDDEN),
        (
            "x-open-karaoke-api-version",
            "2",
            StatusCode::UPGRADE_REQUIRED,
        ),
    ] {
        let request = Request::builder()
            .uri("/songs")
            .header(name, value)
            .body(Body::empty())
            .unwrap();
        assert_eq!(
            router.clone().oneshot(request).await.unwrap().status(),
            expected
        );
    }
}

/// {
///   責務: [`patch`: PATCHを送りstatus・本文・Cache対象外のヘッダー無しで結果を返す(in-process。no-storeとtokenはsession.rs側で検証)]
/// }
async fn patch(router: &Router, id: &str, body: Value) -> (StatusCode, Value) {
    call(router, "PATCH", &format!("/songs/{id}"), body).await
}

fn lyric_ops(text: &str) -> Value {
    json!([{"op":"update_lyric","id":"line-1","text":text,"start_sample":0,"end_sample":128}])
}

async fn imported(router: &Router, source: Uuid) -> String {
    let done = import(router, source).await;
    done.imported_song.unwrap().song_id.to_string()
}

/// 38.3 #1/#2: 保存・世代+1・再取得で保持・再読込で保持。
#[tokio::test]
async fn patch_saves_edit_advances_generation_and_get_reflects_it() {
    let (root, state, source) = setup().await;
    let router = app(state);
    let id = imported(&router, source.id).await;
    let (_, before) = call(&router, "GET", &format!("/songs/{id}"), Value::Null).await;
    assert_eq!(before["song"]["artifacts"]["evidence"]["generation"], 1);

    let (status, saved) = patch(
        &router,
        &id,
        json!({"base_generation":1,"ops":lyric_ops("い")}),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{saved}");
    assert_eq!(saved["song_id"], id);
    assert_eq!(saved["generation"], 2);
    assert_eq!(saved["pending"], json!(["notes"]));

    let (_, after) = call(&router, "GET", &format!("/songs/{id}"), Value::Null).await;
    assert_eq!(after["lyrics"]["segments"][0]["text"], "い");
    assert_eq!(after["lyrics"]["segments"][0]["source"], "manual");
    assert_eq!(after["song"]["artifacts"]["evidence"]["generation"], 2);
    drop(root);
}

/// 38.3 #3: 競合409・違反422・曲なし404・書込みなし。
#[tokio::test]
async fn patch_maps_conflict_validation_and_missing_song_to_status_codes() {
    let (_root, state, source) = setup().await;
    let router = app(state);
    let id = imported(&router, source.id).await;
    let (status, ok) = patch(
        &router,
        &id,
        json!({"base_generation":1,"ops":lyric_ops("い")}),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{ok}");

    let (status, conflicted) = patch(
        &router,
        &id,
        json!({"base_generation":1,"ops":lyric_ops("う")}),
    )
    .await;
    assert_eq!(status, StatusCode::CONFLICT);
    assert!(
        conflicted["error"]
            .as_str()
            .unwrap()
            .starts_with("song_edit_conflict:")
    );

    let invalid =
        json!([{"op":"update_lyric","id":"line-1","text":"x","start_sample":9,"end_sample":9}]);
    let (status, rejected) = patch(&router, &id, json!({"base_generation":2,"ops":invalid})).await;
    assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY);
    assert!(
        rejected["error"]
            .as_str()
            .unwrap()
            .starts_with("song_edit_rejected:")
    );
    let (status, _) = patch(&router, &id, json!({"base_generation":2,"ops":[]})).await;
    assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY);

    let (_, unchanged) = call(&router, "GET", &format!("/songs/{id}"), Value::Null).await;
    assert_eq!(unchanged["lyrics"]["segments"][0]["text"], "い");
    assert_eq!(unchanged["song"]["artifacts"]["evidence"]["generation"], 2);

    let missing = Uuid::new_v4().to_string();
    let (status, _) = patch(
        &router,
        &missing,
        json!({"base_generation":1,"ops":lyric_ops("x")}),
    )
    .await;
    assert_eq!(status, StatusCode::NOT_FOUND);
}

/// 38.3 #4: 本文形式（未知項目・song_id本文指定・型違い・不正パスID）は書込み前に拒否。
#[tokio::test]
async fn patch_rejects_malformed_bodies_without_touching_the_song() {
    let (_root, state, source) = setup().await;
    let router = app(state);
    let id = imported(&router, source.id).await;
    for body in [
        json!({"base_generation":1,"ops":lyric_ops("x"),"song_id":id}),
        json!({"ops":lyric_ops("x")}),
        json!({"base_generation":-1,"ops":lyric_ops("x")}),
        json!({"base_generation":1,"ops":[{"op":"unknown"}]}),
        json!({"base_generation":1,"ops":[{"op":"update_note","id":"note-1","start_sample":0,"end_sample":9,"midi_note":300}]}),
    ] {
        let (status, _) = patch(&router, &id, body.clone()).await;
        assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY, "{body}");
    }
    let (status, _) = patch(
        &router,
        "not-a-uuid",
        json!({"base_generation":1,"ops":lyric_ops("x")}),
    )
    .await;
    assert!(status.is_client_error());
    let (_, unchanged) = call(&router, "GET", &format!("/songs/{id}"), Value::Null).await;
    assert_eq!(unchanged["song"]["artifacts"]["evidence"]["generation"], 1);
}

/// 38.3 #5: 本文上限64KiB超過は413、I/O budget満杯・書込中は429、どちらも曲を変えない。
#[tokio::test]
async fn patch_enforces_body_limit_and_io_budget() {
    let (_root, state, source) = setup().await;
    let router = app(state.clone());
    let id = imported(&router, source.id).await;
    let huge = "あ".repeat(70 * 1024);
    let (status, _) = patch(
        &router,
        &id,
        json!({"base_generation":1,"ops":lyric_ops(&huge)}),
    )
    .await;
    assert_eq!(status, StatusCode::PAYLOAD_TOO_LARGE);

    let library = state.song_library.clone().unwrap();
    let held = library.budget.clone().acquire_many_owned(4).await.unwrap();
    let (status, _) = patch(
        &router,
        &id,
        json!({"base_generation":1,"ops":lyric_ops("い")}),
    )
    .await;
    assert_eq!(status, StatusCode::TOO_MANY_REQUESTS);
    drop(held);
    let (_, unchanged) = call(&router, "GET", &format!("/songs/{id}"), Value::Null).await;
    assert_eq!(unchanged["song"]["artifacts"]["evidence"]["generation"], 1);
}

/// 38.3 #6: PATCHもOrigin拒否とAPI版ガードを通る。
#[tokio::test]
async fn patch_keeps_origin_and_version_guards() {
    let (_root, state, source) = setup().await;
    let router = app(state);
    let id = imported(&router, source.id).await;
    for (name, value, expected) in [
        ("origin", "https://example.invalid", StatusCode::FORBIDDEN),
        (
            "x-open-karaoke-api-version",
            "2",
            StatusCode::UPGRADE_REQUIRED,
        ),
    ] {
        let request = Request::builder()
            .method("PATCH")
            .uri(format!("/songs/{id}"))
            .header("content-type", "application/json")
            .header(name, value)
            .body(Body::from(
                json!({"base_generation":1,"ops":lyric_ops("x")}).to_string(),
            ))
            .unwrap();
        assert_eq!(
            router.clone().oneshot(request).await.unwrap().status(),
            expected
        );
    }
}

/// {
///   責務: [`quality_report_is_read_only_and_fails_closed`: 品質レポート読取りの契約(108.5)を検証する]
///   処理: [1: レポート無しの曲は404, 2: 保存済みはそのまま200, 3: 未対応版・壊れたJSONは422, 4: 16 MiB超は413, 5: 未知IDは404]
///   引数: []
///   戻り値: []
///   副作用: [一時ディレクトリへ曲とレポートを書く]
/// }
#[tokio::test]
async fn quality_report_is_read_only_and_fails_closed() {
    let (root, state, source) = setup().await;
    let router = app(state);
    let id = imported(&router, source.id).await;
    let url = format!("/songs/{id}/quality-report");
    // 登録時にレポートが無い曲(旧版)は404。
    assert_eq!(
        call(&router, "GET", &url, Value::Null).await.0,
        StatusCode::NOT_FOUND
    );
    let file = root
        .path()
        .join("songs")
        .join(&id)
        .join("provenance/quality_report.json");
    std::fs::create_dir_all(file.parent().unwrap()).unwrap();
    let report = json!({"format_version": 1, "playability": "playable", "flags": []});
    std::fs::write(&file, report.to_string()).unwrap();
    assert_eq!(
        call(&router, "GET", &url, Value::Null).await,
        (StatusCode::OK, report)
    );
    std::fs::write(&file, json!({"format_version": 2}).to_string()).unwrap();
    assert_eq!(
        call(&router, "GET", &url, Value::Null).await.0,
        StatusCode::UNPROCESSABLE_ENTITY
    );
    std::fs::write(&file, b"{not json").unwrap();
    assert_eq!(
        call(&router, "GET", &url, Value::Null).await.0,
        StatusCode::UNPROCESSABLE_ENTITY
    );
    std::fs::write(&file, vec![b' '; 16 * 1024 * 1024 + 1]).unwrap();
    assert_eq!(
        call(&router, "GET", &url, Value::Null).await.0,
        StatusCode::PAYLOAD_TOO_LARGE
    );
    let other = format!("/songs/{}/quality-report", Uuid::new_v4());
    assert_eq!(
        call(&router, "GET", &other, Value::Null).await.0,
        StatusCode::NOT_FOUND
    );
}

#[allow(clippy::doc_markdown, clippy::doc_link_with_quotes)]
/// {
///   責務: [`GET /songs?source_audio_sha256=`が一致する曲だけを返し、不正なhashを400にする(#185 185.2)]
///   処理: [曲を取り込む, 元音声のhashで絞る, 不一致は空, 不正なhashと未知のクエリは400]
///   引数: [なし]
///   戻り値: [[]]
/// }
#[tokio::test]
async fn song_list_filters_by_source_audio_sha256() {
    use sha2::{Digest, Sha256};
    let (root, state, source) = setup().await;
    let router = app(state);
    let done = import(&router, source.id).await;
    let id = done.imported_song.unwrap().song_id;
    let bytes = std::fs::read(
        root.path()
            .join("songs")
            .join(id.to_string())
            .join("audio/original_48k.wav"),
    )
    .unwrap();
    let hash = format!("{:x}", Sha256::digest(bytes));
    let (status, page) = call(
        &router,
        "GET",
        &format!("/songs?source_audio_sha256={hash}"),
        Value::Null,
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(page["songs"].as_array().unwrap().len(), 1);
    assert_eq!(page["songs"][0]["song_id"], id.to_string());
    let (status, page) = call(
        &router,
        "GET",
        &format!("/songs?source_audio_sha256={}", "0".repeat(64)),
        Value::Null,
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(page["songs"], json!([]));
    for bad in ["abc", &"A".repeat(64)] {
        let (status, _) = call(
            &router,
            "GET",
            &format!("/songs?source_audio_sha256={bad}"),
            Value::Null,
        )
        .await;
        assert_eq!(status, StatusCode::BAD_REQUEST);
    }
}
