"""偽の通信だけを使うモデルパッケージ導入のテスト(ネットワークは使わない)。"""

import hashlib
import io
import json
import os
from threading import Event

import pytest

from open_karaoke_analysis.adapters import AnalysisCancelled, AnalysisContext, MockAdapter
from open_karaoke_analysis.contracts import ServiceError
from open_karaoke_analysis.model_install import (
    install_package,
    installed_state,
    package_install_status,
    start_package_install,
)
from open_karaoke_analysis.model_packages import discover_packages

ADAPTERS = {"mock-v1": MockAdapter()}
FILES = {"weights.bin": b"w" * 3000, "config.json": b"{}"}


class Response:
    """
    {
      責務: [Response: http.clientの応答の代わり],
      フィールド: [status: HTTP状態, body: 本文, headers: ヘッダー, failure: 本文の後に送出する例外]
    }
    """

    def __init__(self, body=b"", status=200, headers=None, failure=None):
        """
        {
          責務: [__init__: 応答の内容を保持する],
          引数: [body, status, headers, failure],
          戻り値: [なし]
        }
        """
        self.status = status
        self.body = io.BytesIO(body)
        self.headers = headers or {}
        self.failure = failure

    def getheader(self, name):
        """
        {
          責務: [getheader: ヘッダーを返す],
          引数: [name: ヘッダー名],
          戻り値: [値。無ければNone]
        }
        """
        return self.headers.get(name)

    def read(self, size):
        """
        {
          責務: [read: 本文を返し、尽きた後はfailureがあれば送出する],
          引数: [size: 最大バイト数],
          戻り値: [バイト列],
          エラー: [failureに指定した例外]
        }
        """
        block = self.body.read(size)
        if not block and self.failure:
            raise self.failure
        return block

    def close(self):
        """
        {
          責務: [close: 本文を閉じる],
          戻り値: [なし]
        }
        """
        self.body.close()


def transport(overrides=None, calls=None):
    """
    {
      責務: [transport: URL末尾の名前で応答を返す偽の通信を作る],
      引数: [overrides: 名前ごとの差し替え応答, calls: 要求されたURLの記録先],
      戻り値: [open_downloadへ渡せる関数]
    }
    """

    def send(url, timeout, headers):
        """
        {
          責務: [send: 1要求分の応答を返す],
          引数: [url, timeout, headers],
          戻り値: [Response]
        }
        """
        if calls is not None:
            calls.append(url)
        name = url.rsplit("/", 1)[-1]
        if overrides and name in overrides:
            return overrides[name]
        return Response(FILES[name])

    return send


def entry(name, **changes):
    """
    {
      責務: [entry: manifestのfiles要素を作る],
      引数: [name: ファイル名, changes: 上書きする値],
      戻り値: [辞書]
    }
    """
    body = FILES.get(name, b"x")
    value = {
        "name": name,
        "url": f"https://models.example.test/{name}",
        "sha256": hashlib.sha256(body).hexdigest(),
        "size": len(body),
    }
    value.update(changes)
    return value


def manifest(**changes):
    """
    {
      責務: [manifest: 導入用manifestのバイト列を作る],
      引数: [changes: 上書きする値],
      戻り値: [JSONのバイト列]
    }
    """
    value = {
        "manifest_version": 1,
        "id": "demo",
        "name": "Demo",
        "role": "mock",
        "backend": "mock-v1",
        "version": "1",
        "files": [entry(name) for name in FILES],
    }
    value.update(changes)
    return json.dumps(value).encode()


def context(root, reports=None):
    """
    {
      責務: [context: テスト用のAnalysisContextを作る],
      引数: [root: artifact root, reports: 進捗の記録先],
      戻り値: [AnalysisContext]
    }
    """

    def report(progress, stage):
        """
        {
          責務: [report: 進捗を記録する],
          引数: [progress, stage],
          戻り値: [なし]
        }
        """
        if reports is not None:
            reports.append(progress)

    return AnalysisContext(root, "out", None, Event(), report)


def assert_nothing_left(root):
    """
    {
      責務: [assert_nothing_left: 失敗後に公開物と一時ファイルが無いことを確認する],
      引数: [root: artifact root],
      戻り値: [なし]
    }
    """
    assert [p for p in root.rglob("*") if p.is_file()] == []
    assert not (root / "models" / "demo").exists()
    assert installed_state(root, "demo") == "not_installed"


def test_install_is_verified_discoverable_and_not_downloaded_twice(tmp_path):
    calls, reports = [], []
    args = (context(tmp_path, reports), manifest(), ADAPTERS)
    assert install_package(*args, transport=transport(calls=calls)) == "installed"
    assert (tmp_path / "models" / "demo" / "weights.bin").read_bytes() == FILES["weights.bin"]
    assert installed_state(tmp_path, "demo") == "installed"
    assert [(e.id, e.status) for e in discover_packages(tmp_path, ADAPTERS)] == [
        ("demo", "available")
    ]
    assert list((tmp_path / ".model-install").iterdir()) == []
    assert reports == sorted(reports) and reports[-1] == 1.0
    assert install_package(*args, transport=transport(calls=calls)) == "installed"
    assert len(calls) == len(FILES)


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (Response(b"x" * 2), "model_integrity"),
        (Response(b"{}extra"), "model_integrity"),
        (Response(b"{"), "model_download"),
        (Response(status=500), "model_download"),
        (Response(b"{", failure=ConnectionResetError()), "model_download"),
        (
            Response(status=302, headers={"Location": "http://models.example.test/a"}),
            "model_download",
        ),
    ],
)
def test_failed_download_leaves_nothing(tmp_path, response, code):
    # 1件目は成功し、2件目で失敗させる。
    with pytest.raises(ServiceError) as error:
        install_package(
            context(tmp_path),
            manifest(),
            ADAPTERS,
            transport=transport({"config.json": response}),
        )
    assert error.value.detail.code == code
    assert_nothing_left(tmp_path)


def test_write_failure_and_cancellation_leave_nothing(tmp_path, monkeypatch):
    cancelled = context(tmp_path)

    def cancel_on_report(progress, stage):
        """
        {
          責務: [cancel_on_report: 最初の進捗通知で中止する],
          引数: [progress, stage],
          戻り値: [なし]
        }
        """
        cancelled.cancelled.set()

    cancelled.report = cancel_on_report
    with pytest.raises(AnalysisCancelled):
        install_package(cancelled, manifest(), ADAPTERS, transport=transport())
    assert_nothing_left(tmp_path)

    def full(source, target):
        """
        {
          責務: [full: 公開の失敗を模擬する],
          引数: [source, target],
          エラー: [OSError]
        }
        """
        raise OSError("disk full")

    monkeypatch.setattr(os, "rename", full)
    with pytest.raises(ServiceError) as error:
        install_package(context(tmp_path), manifest(), ADAPTERS, transport=transport())
    assert error.value.detail.code == "model_install_failed"
    assert_nothing_left(tmp_path)


@pytest.mark.parametrize(
    "changes",
    [
        {"files": []},
        {"files": [entry("../evil")]},
        {"files": [entry("manifest.json")]},
        {"files": [entry("NUL.bin")]},
        {"files": [entry("a"), entry("A")]},
        {"files": [entry("a", url="http://models.example.test/a")]},
        {"files": [entry("a", url="https://user:pw@models.example.test/a")]},
        {"files": [entry("a", url="https://models.example.test:99999/a")]},
        {"files": [entry("a", sha256="0" * 63)]},
        {"files": [entry("a", size=0)]},
        {"id": "whisper"},
        {"id": "mock-v1"},
        {"id": "../demo"},
        {"backend": "missing"},
        {"role": "lyrics"},
    ],
)
def test_invalid_manifest_is_rejected_before_any_request(tmp_path, changes):
    calls = []
    with pytest.raises(ServiceError) as error:
        install_package(
            context(tmp_path), manifest(**changes), ADAPTERS, transport=transport(calls=calls)
        )
    assert error.value.detail.code == "invalid_model_manifest"
    assert calls == []
    assert list(tmp_path.iterdir()) == []


def test_damaged_and_user_folders_are_reported_and_never_overwritten(tmp_path):
    install_package(context(tmp_path), manifest(), ADAPTERS, transport=transport())
    weights = tmp_path / "models" / "demo" / "weights.bin"
    weights.write_bytes(b"z" * len(FILES["weights.bin"]))
    assert installed_state(tmp_path, "demo") == "corrupt"
    with pytest.raises(ServiceError) as error:
        install_package(context(tmp_path), manifest(), ADAPTERS, transport=transport())
    assert error.value.detail.code == "model_install_conflict"
    assert weights.read_bytes().startswith(b"z")

    user = tmp_path / "models" / "mine"
    user.mkdir()
    assert installed_state(tmp_path, "mine") == "unmanaged"
    with pytest.raises(ServiceError):
        install_package(context(tmp_path), manifest(id="mine"), ADAPTERS, transport=transport())
    assert list(user.iterdir()) == []


def test_start_install_returns_id_and_state_without_network(tmp_path):
    """
    {
      責務: [開始関数が偽の通信だけで導入し、IDと状態を返すことを確認する],
      処理: [1: 偽の通信で導入する, 2: 戻り値と導入後の状態を比べる],
      引数: [tmp_path: 一時的なartifact root],
      戻り値: [なし]
    }
    """
    calls = []
    result = start_package_install(
        context(tmp_path), manifest(), ADAPTERS, transport=transport(calls=calls)
    )
    assert result == {"id": "demo", "state": "installed"}
    assert len(calls) == len(FILES)
    assert all(url.startswith("https://models.example.test/") for url in calls)
    assert package_install_status(tmp_path, "demo") == {"id": "demo", "state": "installed"}


def test_start_install_failure_propagates_service_error(tmp_path):
    """
    {
      責務: [通信失敗が再試行可能なエラーとして伝わり、公開されないことを確認する],
      処理: [1: 通信失敗の偽応答を作る, 2: コードと再試行可否を確認する, 3: 公開物なしを確認する],
      引数: [tmp_path: 一時的なartifact root],
      戻り値: [なし],
      エラー: [pytest.raises: model_downloadを期待する]
    }
    """
    failing = {"weights.bin": Response(status=503, failure=OSError("offline"))}
    with pytest.raises(ServiceError) as error:
        start_package_install(
            context(tmp_path),
            manifest(),
            ADAPTERS,
            transport=transport(overrides=failing),
        )
    assert error.value.detail.code == "model_download"
    assert error.value.detail.retryable is True
    assert_nothing_left(tmp_path)


def test_start_install_rejects_bad_manifest_before_any_request(tmp_path):
    """
    {
      責務: [不正なmanifestは通信前に拒否されることを確認する],
      処理: [1: http宛てのURLを含むmanifestを渡す, 2: 不正エラーと通信0回を確認する],
      引数: [tmp_path: 一時的なartifact root],
      戻り値: [なし],
      エラー: [pytest.raises: invalid_model_manifestを期待する]
    }
    """
    calls = []
    bad = manifest(files=[entry("weights.bin", url="http://models.example.test/a")])
    with pytest.raises(ServiceError) as error:
        start_package_install(context(tmp_path), bad, ADAPTERS, transport=transport(calls=calls))
    assert error.value.detail.code == "invalid_model_manifest"
    assert calls == []
    assert_nothing_left(tmp_path)


def test_status_reports_not_installed_then_corrupt_and_rejects_path_ids(tmp_path):
    """
    {
      責務: [状態取得が導入前・破損・不正IDを正しく返すことを確認する],
      処理: [1: 導入前の状態を確認する, 2: ファイルを壊して破損を確認する, 3: パスIDを拒否する],
      引数: [tmp_path: 一時的なartifact root],
      戻り値: [なし],
      エラー: [pytest.raises: invalid_pathを期待する]
    }
    """
    assert package_install_status(tmp_path, "demo") == {
        "id": "demo",
        "state": "not_installed",
    }
    start_package_install(context(tmp_path), manifest(), ADAPTERS, transport=transport())
    (tmp_path / "models" / "demo" / "weights.bin").write_bytes(b"broken")
    assert package_install_status(tmp_path, "demo")["state"] == "corrupt"
    with pytest.raises(ServiceError) as error:
        package_install_status(tmp_path, "a/b")
    assert error.value.detail.code == "invalid_path"


def test_on_bytes_reports_received_and_total_without_network(tmp_path):
    """
    {
      責務: [on_bytesが受信済みバイト数と総量を増えながら通知することを確認する],
      処理: [1: 偽の通信で導入し通知を記録する, 2: 総量が全ファイルの合計で一定か確認する,
        3: 受信数が増え続け最後に総量と一致するか確認する],
      引数: [tmp_path: 一時的なartifact root],
      戻り値: [なし]
    }
    """
    seen = []
    result = start_package_install(
        context(tmp_path),
        manifest(),
        ADAPTERS,
        transport=transport(),
        on_bytes=lambda received, total: seen.append((received, total)),
    )
    total = sum(len(body) for body in FILES.values())
    assert result == {"id": "demo", "state": "installed"}
    assert seen and all(item_total == total for _, item_total in seen)
    received = [item_received for item_received, _ in seen]
    assert received == sorted(received)
    assert received[-1] == total
