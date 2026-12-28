"""モデル導入のRESTルートを偽の通信だけで確認する(ネットワークは使わない)。"""

import time

from fastapi.testclient import TestClient
from test_model_install_fake import FILES, Response, manifest, transport

from open_karaoke_analysis.adapters import MockAdapter
from open_karaoke_analysis.service import create_app

TOKEN = "model-install-api-" + "x" * 32
HEADERS = {"Authorization": f"Bearer {TOKEN}"}
ADAPTERS = [MockAdapter()]


def wait_done(client, package_id):
    """
    {
      責務: [wait_done: 導入が終わるまで状態を取得して、最後の応答を返す],
      処理: [1: GETで状態を確認する, 2: installingでなくなるまで短く待つ],
      引数: [client: TestClient, package_id: パッケージID],
      戻り値: [最後のGET応答のJSON],
      エラー: [AssertionError: 制限時間内に終わらない]
    }
    """
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        body = client.get(f"/model-installs/{package_id}").json()
        if body["state"] != "installing":
            return body
        time.sleep(0.005)
    raise AssertionError("model install did not finish")


def test_post_starts_install_and_get_reports_installed(tmp_path):
    """
    {
      責務: [POSTで導入が開始され、GETで導入済みになることを確認する],
      処理: [1: 偽の通信でPOSTする, 2: 202とinstallingを確認する, 3: GETで導入済みを確認する,
        4: 通信回数を確認する],
      引数: [tmp_path: 一時的なartifact root],
      戻り値: [なし]
    }
    """
    calls = []
    app = create_app(tmp_path, TOKEN, ADAPTERS, install_transport=transport(calls=calls))
    with TestClient(app, headers=HEADERS) as client:
        response = client.post("/model-installs", content=manifest())
        assert response.status_code == 202, response.text
        assert response.json() == {"id": "demo", "state": "installing"}
        assert wait_done(client, "demo") == {"id": "demo", "state": "installed"}
    assert len(calls) == len(FILES)
    assert all(url.startswith("https://models.example.test/") for url in calls)


def test_invalid_manifest_is_rejected_before_any_request(tmp_path):
    """
    {
      責務: [不正なmanifestは通信前に拒否され、導入が始まらないことを確認する],
      処理: [1: http宛てのURLを含む本文でPOSTする, 2: 4xxを確認する, 3: 通信0回を確認する],
      引数: [tmp_path: 一時的なartifact root],
      戻り値: [なし]
    }
    """
    calls = []
    bad = manifest(
        files=[
            {
                "name": "weights.bin",
                "url": "http://models.example.test/a",
                "sha256": "0" * 64,
                "size": 1,
            }
        ]
    )
    app = create_app(tmp_path, TOKEN, ADAPTERS, install_transport=transport(calls=calls))
    with TestClient(app, headers=HEADERS) as client:
        response = client.post("/model-installs", content=bad)
        assert 400 <= response.status_code < 500
        assert response.json()["error"]["code"] == "invalid_model_manifest"
    assert calls == []


def test_failed_download_is_reported_by_get(tmp_path):
    """
    {
      責務: [通信失敗がGETで失敗として見え、公開されないことを確認する],
      処理: [1: 通信失敗の偽応答でPOSTする, 2: GETのfailedとエラーコードを確認する,
        3: 導入済みでないことを確認する],
      引数: [tmp_path: 一時的なartifact root],
      戻り値: [なし]
    }
    """
    failing = {"weights.bin": Response(status=503, failure=OSError("offline"))}
    app = create_app(tmp_path, TOKEN, ADAPTERS, install_transport=transport(overrides=failing))
    with TestClient(app, headers=HEADERS) as client:
        assert client.post("/model-installs", content=manifest()).status_code == 202
        body = wait_done(client, "demo")
        assert body == {"id": "demo", "state": "failed", "error": "model_download"}
    assert not (tmp_path / "models" / "demo").exists()


def test_routes_require_session_token(tmp_path):
    """
    {
      責務: [モデル導入のルートもセッション認証の対象であることを確認する],
      処理: [1: トークン無しでPOSTとGETを行う, 2: 401を確認する],
      引数: [tmp_path: 一時的なartifact root],
      戻り値: [なし]
    }
    """
    app = create_app(tmp_path, TOKEN, ADAPTERS, install_transport=transport())
    with TestClient(app) as client:
        assert client.post("/model-installs", content=manifest()).status_code == 401
        assert client.get("/model-installs/demo").status_code == 401
