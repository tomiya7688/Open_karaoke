"""モデル導入のRESTルートを偽の通信だけで確認する(ネットワークは使わない)。"""

import time
from threading import Event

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


class GatedResponse(Response):
    """
    {
      責務: [GatedResponse: 最初の一部だけ返し、解放されるまで残りを止める偽の応答],
      フィールド: [gate: 解放を知らせるEvent, first: 最初の読み取りかどうか]
    }
    """

    def __init__(self, gate, body):
        """
        {
          責務: [__init__: 偽の応答と解放用のEventを保持する],
          引数: [gate: 解放用のEvent, body: 本文のバイト列],
          戻り値: [なし]
        }
        """
        super().__init__(body)
        self.gate = gate
        self.first = True

    def read(self, size):
        """
        {
          責務: [read: 1回目は1000バイトだけ返し、以後はgateが解放されてから読む],
          引数: [size: 最大バイト数],
          戻り値: [バイト列],
          副作用: [gateが解放されるまで最大10秒待つ]
        }
        """
        if self.first:
            self.first = False
            return self.body.read(1000)
        self.gate.wait(10)
        return super().read(size)


def test_get_reports_downloaded_and_total_bytes_while_installing(tmp_path):
    """
    {
      責務: [導入中のGETが受信済みバイト数と総量を返すことを確認する],
      処理: [1: 途中で止まる偽の通信でPOSTする, 2: 受信済みが1000になるまでGETする,
        3: 総量と導入中の状態を確認する, 4: 解放後に導入済みになり進捗が消えることを確認する],
      引数: [tmp_path: 一時的なartifact root],
      戻り値: [なし]
    }
    """
    gate = Event()
    gated = {"weights.bin": GatedResponse(gate, FILES["weights.bin"])}
    app = create_app(tmp_path, TOKEN, ADAPTERS, install_transport=transport(overrides=gated))
    total = sum(len(body) for body in FILES.values())
    with TestClient(app, headers=HEADERS) as client:
        assert client.post("/model-installs", content=manifest()).status_code == 202
        deadline = time.monotonic() + 10
        body = client.get("/model-installs/demo").json()
        while body.get("downloaded_bytes") != 1000 and time.monotonic() < deadline:
            time.sleep(0.005)
            body = client.get("/model-installs/demo").json()
        assert body == {
            "id": "demo",
            "state": "installing",
            "downloaded_bytes": 1000,
            "total_bytes": total,
        }
        gate.set()
        assert wait_done(client, "demo") == {"id": "demo", "state": "installed"}
