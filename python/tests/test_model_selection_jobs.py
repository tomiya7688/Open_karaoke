import json
import time

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient
from test_song import run_song_job

from open_karaoke_analysis.adapters import MockAdapter
from open_karaoke_analysis.contracts import ModelInfo, Role
from open_karaoke_analysis.service import create_app

TOKEN = "selection-job-" + "x" * 32
HEADERS = {"Authorization": f"Bearer {TOKEN}"}
FAST = {"steps": 1, "delay_ms": 0}


class SecondMock(MockAdapter):
    """
    {
      責務: [SecondMock: 既定とは別IDの同roleテスト用Adapter]
    }
    """

    info = ModelInfo(id="mock-second", version="1", role=Role.MOCK, capabilities=["fixture"])


def write_package(root, folder="demo", **changes):
    value = {
        "manifest_version": 1,
        "id": folder,
        "name": "Demo",
        "role": "mock",
        "backend": "mock-second",
        "version": "1",
    }
    value.update(changes)
    directory = root / "models" / folder
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "manifest.json").write_text(json.dumps(value), encoding="utf-8")


def write_selection(root, selection):
    (root / "model_selection.json").write_text(
        json.dumps({"version": 1, "selection": selection}), encoding="utf-8"
    )


def run_job(root, body=None):
    app = create_app(root, TOKEN, [MockAdapter(), SecondMock()])
    with TestClient(app, headers=HEADERS) as client:
        response = client.post("/analysis/mock", json=body or {"options": FAST})
        assert response.status_code == 202, response.text
        accepted = response.json()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            job = client.get(f"/jobs/{accepted['id']}").json()
            if job["status"] in {"completed", "failed", "cancelled"}:
                return accepted, job
            time.sleep(0.005)
    raise AssertionError("job did not finish")


def test_no_selection_uses_default(tmp_path):
    accepted, job = run_job(tmp_path)
    for snapshot in (accepted, job):
        assert snapshot["model_id"] == "mock-v1"
        assert snapshot["model_source"] == "default"
        assert snapshot["selected_model_id"] is None
        assert snapshot["selection_fallback_reason"] is None
        assert snapshot["model_plan"] is None
    assert job["status"] == "completed"


def test_builtin_selection_is_applied(tmp_path):
    write_selection(tmp_path, {"mock": "mock-second"})
    accepted, job = run_job(tmp_path)
    assert accepted["model_id"] == job["model_id"] == "mock-second"
    assert job["model_source"] == "selection"
    assert job["selected_model_id"] == "mock-second"


def test_package_selection_maps_to_manifest_backend(tmp_path):
    write_package(tmp_path)
    write_selection(tmp_path, {"mock": "demo"})
    accepted, job = run_job(tmp_path)
    assert accepted["model_id"] == job["model_id"] == "mock-second"
    assert job["model_source"] == "selection"
    assert job["selected_model_id"] == "demo"
    assert job["status"] == "completed"


def test_explicit_model_wins_over_selection(tmp_path):
    write_selection(tmp_path, {"mock": "mock-second"})
    _accepted, job = run_job(tmp_path, {"model_id": "mock-v1", "options": FAST})
    assert job["model_id"] == "mock-v1"
    assert job["model_source"] == "request"
    assert job["selected_model_id"] is None


def test_explicit_model_ignores_even_broken_selection(tmp_path):
    (tmp_path / "model_selection.json").write_bytes(b"not json")
    _accepted, job = run_job(tmp_path, {"model_id": "mock-second", "options": FAST})
    assert (job["model_id"], job["model_source"]) == ("mock-second", "request")


def test_unavailable_or_stale_choice_falls_back_and_is_reported(tmp_path):
    write_package(tmp_path, "badbackend", backend="nope")
    for stored in ("ghost", "badbackend", "demo-gone"):
        write_selection(tmp_path, {"mock": stored})
        _accepted, job = run_job(tmp_path)
        assert job["model_id"] == "mock-v1"
        assert job["model_source"] == "default_fallback"
        assert job["selected_model_id"] == stored
        assert job["selection_fallback_reason"]
        assert str(tmp_path) not in job["selection_fallback_reason"]
        assert job["status"] == "completed"


def test_wrong_role_and_hostile_values_fall_back_or_are_ignored(tmp_path):
    write_package(tmp_path, "stemsy", role="stems", backend="mock-second")
    write_selection(tmp_path, {"mock": "stemsy"})
    _accepted, job = run_job(tmp_path)
    assert (job["model_id"], job["model_source"]) == ("mock-v1", "default_fallback")
    write_selection(tmp_path, {"mock": "../../x"})
    _accepted, job = run_job(tmp_path)
    assert (job["model_id"], job["model_source"], job["selected_model_id"]) == (
        "mock-v1",
        "default",
        None,
    )


def test_selection_for_another_role_is_not_applied(tmp_path):
    write_selection(tmp_path, {"stems": "mock-second"})
    _accepted, job = run_job(tmp_path)
    assert (job["model_id"], job["model_source"]) == ("mock-v1", "default")


def test_unreadable_models_directory_falls_back(tmp_path):
    (tmp_path / "models").write_text("not a directory", encoding="utf-8")
    write_selection(tmp_path, {"mock": "demo"})
    _accepted, job = run_job(tmp_path)
    assert (job["model_id"], job["model_source"]) == ("mock-v1", "default_fallback")


def test_package_code_is_never_executed(tmp_path):
    write_package(tmp_path)
    marker = tmp_path / "executed.txt"
    (tmp_path / "models" / "demo" / "__init__.py").write_text(
        f"open({str(marker)!r}, 'w').write('x')", encoding="utf-8"
    )
    write_selection(tmp_path, {"mock": "demo"})
    _accepted, job = run_job(tmp_path)
    assert job["selected_model_id"] == "demo"
    assert not marker.exists()


TERMINAL_STATUSES = {"completed", "failed", "cancelled"}


def wait_for_job(client, job_id):
    """
    {
      責務: [wait_for_job: Jobが終了状態になるまで待ち、最後のスナップショットを返す]
      処理: [1: 10秒以内で終了状態を確認する, 2: 終了したJobを返す]
      引数: [client: TestClient, job_id: 対象JobのID]
      戻り値: [終了時点のJobスナップショット(dict)]
      エラー: [AssertionError: 10秒以内に終わらない]
    }
    """
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        job = client.get(f"/jobs/{job_id}").json()
        if job["status"] in TERMINAL_STATUSES:
            return job
        time.sleep(0.005)
    raise AssertionError("job did not finish")


def test_running_job_keeps_model_when_selection_changes_after_acceptance(tmp_path):
    # 1段あたり100msのMockにして、受付後に選択を変える時点で必ず実行中にする
    slow = {"steps": 5, "delay_ms": 100}
    app = create_app(tmp_path, TOKEN, [MockAdapter(), SecondMock()])
    with TestClient(app, headers=HEADERS) as client:
        # 受付時は保存済み選択が無く既定(mock-v1)。受付後に別モデルを保存する
        accepted = client.post("/analysis/mock", json={"options": slow}).json()
        write_selection(tmp_path, {"mock": "mock-second"})
        running = client.get(f"/jobs/{accepted['id']}").json()
        assert running["status"] not in TERMINAL_STATUSES, running
        job = wait_for_job(client, accepted["id"])
        assert job["status"] == "completed", job
        assert (job["model_id"], job["model_source"]) == ("mock-v1", "default")
        assert job["selected_model_id"] is None

        # 逆向き: 受付時の保存済み選択(mock-second)を、受付後に消しても変わらない
        accepted = client.post("/analysis/mock", json={"options": slow}).json()
        assert accepted["model_id"] == "mock-second"
        (tmp_path / "model_selection.json").unlink()
        job = wait_for_job(client, accepted["id"])
        assert job["status"] == "completed", job
        assert (job["model_id"], job["model_source"]) == ("mock-second", "selection")
        assert job["selected_model_id"] == "mock-second"


@pytest.fixture
def source(tmp_path):
    """
    {
      責務: [source: song解析に渡す短い48kHzステレオWAVを作る]
      処理: [1: 440Hzの正弦波を0.2秒分作る, 2: 2chのFLOAT WAVとして保存する]
      引数: [tmp_path: テスト用の一時ディレクトリ]
      戻り値: [作成したWAVのパス]
    }
    """
    mono = 0.2 * np.sin(2 * np.pi * 440 * np.arange(9600) / 48_000)
    path = tmp_path / "input.wav"
    sf.write(path, np.repeat(mono[:, None], 2, axis=1), 48_000, subtype="FLOAT")
    return path


def test_analysis_fingerprint_is_same_for_default_stored_and_request_sources(tmp_path, source):
    # 同じモデル(fixture-lyrics)を既定・保存済み選択・明示指定の3通りで選ぶ
    run = []
    plain, _ = run_song_job(tmp_path, source, {}, jobs=run)
    write_selection(tmp_path, {"lyrics": "fixture-lyrics"})
    stored, _ = run_song_job(tmp_path, source, {}, jobs=run)
    (tmp_path / "model_selection.json").unlink()
    explicit, _ = run_song_job(tmp_path, source, {"models": {"lyrics": "fixture-lyrics"}}, jobs=run)

    # モデルIDが同じで、出所(既定・保存済み・明示)だけが違うことを確かめてから比べる
    model_ids = [
        {stage["role"]: stage for stage in provenance["stages"]}["lyrics"]["model"]["id"]
        for provenance in (plain, stored, explicit)
    ]
    assert model_ids == ["fixture-lyrics"] * 3
    # run_song_jobは(受付, 完了)の順にJobを追加する
    plan_sources = [run[index]["model_plan"]["lyrics"]["source"] for index in (1, 3, 5)]
    assert plan_sources == ["default", "selection", "request"]
    assert plain["analysis_fingerprint"] == stored["analysis_fingerprint"]
    assert plain["analysis_fingerprint"] == explicit["analysis_fingerprint"]
