"""Verified installation of model packages: data files only; nothing is imported or executed."""

import hashlib
import http.client
import os
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .adapters import AnalysisContext, ModelAdapter, resolve_artifact
from .alignment_backend import DownloadPolicy, close_response, open_download
from .artifact_io import hash_file
from .contracts import ServiceError
from .model_packages import MANIFEST_NAME, MAX_MANIFEST_BYTES, PackageManifest

STAGING_NAME = ".model-install"
MAX_PACKAGE_FILES = 64
MAX_FILE_BYTES = 8_000_000_000
MAX_PACKAGE_BYTES = 16_000_000_000
CHUNK_BYTES = 1024 * 1024
# 既存の固定モデルが使うフォルダ名。パッケージには使わせない。
RESERVED_IDS = frozenset({"whisper", "umxhq", "alignment-ja"})
# Windowsでファイル名・フォルダ名に使えない予約名。
_WINDOWS_DEVICES = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"{prefix}{number}" for prefix in ("com", "lpt") for number in range(1, 10)}
)

InstallState = Literal["not_installed", "installed", "corrupt", "unmanaged"]


def _portable_name(name: str) -> bool:
    """
    {
      責務: [_portable_name: 名前がWindowsを含む各OSでそのまま使えるか判定する],
      処理: [1: 末尾の点とWindowsのデバイス予約名を確認する],
      引数: [name: ファイル名またはフォルダ名],
      戻り値: [末尾が点でなく、デバイス予約名でもなければTrue]
    }
    """
    return not name.endswith(".") and name.split(".", 1)[0].lower() not in _WINDOWS_DEVICES


class PackageFile(BaseModel):
    """
    {
      責務: [PackageFile: 導入する1ファイルの取得元と期待値],
      フィールド: [
        name: パッケージ直下のファイル名(サブフォルダ不可),
        url: httpsの取得元,
        sha256: 期待するSHA-256(小文字16進64桁),
        size: 期待するバイト数
      ]
    }
    """

    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
    url: str = Field(max_length=2048, pattern=r"^https://[!-~]+$")
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size: int = Field(gt=0, le=MAX_FILE_BYTES)

    @field_validator("name")
    @classmethod
    def _safe_name(cls, value: str) -> str:
        """
        {
          責務: [_safe_name: manifest.jsonの上書きと移植できない名前を拒否する],
          処理: [1: manifest.jsonと同じ名前か移植できない名前なら拒否する],
          引数: [value: ファイル名],
          戻り値: [検証済みのファイル名],
          エラー: [ValueError: 使えない名前]
        }
        """
        if value.lower() == MANIFEST_NAME or not _portable_name(value):
            raise ValueError("file name is not allowed")
        return value

    @field_validator("url")
    @classmethod
    def _safe_url(cls, value: str) -> str:
        """
        {
          責務: [_safe_url: ホストがありportが正しく認証情報を含まないURLだけを通す],
          処理: [1: URLを分解する, 2: port・ホスト・認証情報を確認する],
          引数: [value: URL],
          戻り値: [検証済みのURL],
          エラー: [ValueError: 不正なURL]
        }
        """
        parts = urlsplit(value)
        _ = parts.port  # 範囲外や数字以外のportはここでValueErrorになる。
        if not parts.hostname or parts.username is not None or parts.password is not None:
            raise ValueError("url is not allowed")
        return value


class InstallManifest(PackageManifest):
    """
    {
      責務: [InstallManifest: manifest_version 1に取得ファイル一覧を足した導入用manifest],
      フィールド: [files: 導入するファイル。大文字小文字を無視して重複不可],
      補足: [PackageManifestは未知キーを無視するため、導入後のmanifest.jsonは既存の検出でも読める]
    }
    """

    files: list[PackageFile] = Field(min_length=1, max_length=MAX_PACKAGE_FILES)

    @field_validator("files")
    @classmethod
    def _consistent_files(cls, value: list[PackageFile]) -> list[PackageFile]:
        """
        {
          責務: [_consistent_files: ファイル名の重複と合計サイズ超過を拒否する],
          処理: [1: 小文字化した名前の重複を確認する, 2: 合計サイズの上限を確認する],
          引数: [value: ファイル一覧],
          戻り値: [検証済みの一覧],
          エラー: [ValueError: 重複または超過]
        }
        """
        if len({item.name.lower() for item in value}) != len(value):
            raise ValueError("file names must be unique")
        if sum(item.size for item in value) > MAX_PACKAGE_BYTES:
            raise ValueError("package is too large")
        return value


def _invalid_manifest(reason: str) -> ServiceError:
    """
    {
      責務: [_invalid_manifest: manifest不正のエラーを作る],
      処理: [1: 固定のエラーコードと理由でServiceErrorを作る],
      引数: [reason: パスやURLを含まない短い理由],
      戻り値: [ServiceError: invalid_model_manifest]
    }
    """
    return ServiceError("invalid_model_manifest", reason)


def parse_install_manifest(raw: bytes, adapters: dict[str, ModelAdapter]) -> InstallManifest:
    """
    {
      責務: [parse_install_manifest: 導入前にmanifestを検証する],
      処理: [
        1: 64KiB以下のJSONとしてschema検証する,
        2: IDが予約名・組み込みAdapterと衝突せず、backendが登録済みでroleが一致するか確認する,
        3: 導入後に書くmanifest.jsonも64KiB以下か確認する
      ],
      引数: [raw: manifestのバイト列, adapters: 登録済みAdapterのID別辞書],
      戻り値: [InstallManifest],
      エラー: [ServiceError: invalid_model_manifest]
    }
    """
    if len(raw) > MAX_MANIFEST_BYTES:
        raise _invalid_manifest("manifest is larger than 64 KiB")
    try:
        manifest = InstallManifest.model_validate_json(raw)
    except (ValidationError, ValueError, RecursionError) as error:
        raise _invalid_manifest("manifest does not match the install schema") from error
    if manifest.id in RESERVED_IDS or manifest.id in adapters or not _portable_name(manifest.id):
        raise _invalid_manifest("package id is not allowed")
    adapter = adapters.get(manifest.backend)
    if adapter is None or adapter.info.role != manifest.role:
        raise _invalid_manifest("backend is not an installed adapter for this role")
    if len(_serialize(manifest)) > MAX_MANIFEST_BYTES:
        raise _invalid_manifest("manifest is larger than 64 KiB")
    return manifest


def _serialize(manifest: InstallManifest) -> bytes:
    """
    {
      責務: [_serialize: 保存するmanifest.jsonの内容を作る],
      処理: [1: 検証済みの項目だけをJSONにしてUTF-8へ変換する],
      引数: [manifest: 検証済みmanifest],
      戻り値: [UTF-8のJSON]
    }
    """
    return manifest.model_dump_json(indent=2).encode("utf-8")


def _read_installed(directory: Path) -> InstallManifest | None:
    """
    {
      責務: [_read_installed: 導入済みフォルダのmanifest.jsonを安全に読む],
      処理: [1: 通常ファイルで64KiB以下か確認する, 2: 導入用schemaで検証する],
      引数: [directory: models直下のパッケージフォルダ],
      戻り値: [InstallManifest。通常ファイルでない・読めない・形式外ならNone]
    }
    """
    path = directory / MANIFEST_NAME
    try:
        if path.is_symlink() or not path.is_file():
            return None
        with path.open("rb") as stream:
            raw = stream.read(MAX_MANIFEST_BYTES + 1)
        if len(raw) > MAX_MANIFEST_BYTES:
            return None
        return InstallManifest.model_validate_json(raw)
    except (OSError, ValueError, RecursionError):
        return None


def installed_state(
    root: Path,
    package_id: str,
    *,
    checkpoint: Callable[[], None] = lambda: None,
) -> InstallState:
    """
    {
      責務: [installed_state: パッケージの導入状態を全ファイルのハッシュまで確認して返す],
      処理: [
        1: フォルダが無ければnot_installed,
        2: 導入用manifestが無い・IDが違うフォルダはunmanaged(利用者が置いたもの),
        3: 各ファイルが通常ファイルでサイズとSHA-256が一致すればinstalled、違えばcorrupt
      ],
      引数: [root: artifact root, package_id: パッケージID, checkpoint: 中止確認],
      戻り値: [InstallState],
      エラー: [ServiceError: invalid_path。IDがパスとして不正・リンクを含む]
    }
    """
    if "/" in package_id:
        raise ServiceError("invalid_path", "Package id must be a single name")
    directory = resolve_artifact(root, f"models/{package_id}")
    if not directory.exists():
        return "not_installed"
    manifest = _read_installed(directory)
    if manifest is None or manifest.id != package_id:
        return "unmanaged"
    for item in manifest.files:
        path = directory / item.name
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_size != item.size:
                return "corrupt"
            if hash_file(path, checkpoint=checkpoint)[0] != item.sha256:
                return "corrupt"
        except OSError:
            return "corrupt"
    return "installed"


def _download_error() -> ServiceError:
    """
    {
      責務: [_download_error: 通信失敗の再試行可能なエラーを作る],
      処理: [1: 再試行可能なServiceErrorを作る],
      引数: [なし],
      戻り値: [ServiceError: model_download]
    }
    """
    return ServiceError("model_download", "Model package download failed", 503, True)


def _fetch(
    context: AnalysisContext,
    item: PackageFile,
    target: Path,
    policy: DownloadPolicy,
    transport,
    progress: Callable[[int], None],
) -> None:
    """
    {
      責務: [_fetch: 1ファイルを一時フォルダへ取得しサイズとSHA-256を検証する],
      処理: [
        1: 既存のopen_downloadでhttpsと転送先を確認しながら接続する,
        2: 期待サイズを超えた時点で打ち切りつつ書き込む,
        3: 受信完了後にサイズとハッシュを照合する
      ],
      引数: [
        context: 中止確認, item: 取得対象, target: 一時フォルダ内の保存先,
        policy: ダウンロード方針, transport: 通信の差し替え(Noneは実HTTPS),
        progress: このファイルの受信済みバイト数を受け取る関数
      ],
      戻り値: [なし],
      副作用: [targetを作る。失敗時の削除は呼び出し元が一時フォルダごと行う],
      エラー: [ServiceError: model_download, model_integrity。OSError: 保存に失敗]
    }
    """
    context.checkpoint()
    try:
        response = open_download(policy, item.url, transport)
    except (OSError, http.client.HTTPException, ValueError) as error:
        raise _download_error() from error
    try:
        digest, size = hashlib.sha256(), 0
        with target.open("xb") as output:
            while True:
                try:
                    block = response.read(CHUNK_BYTES)
                except (OSError, http.client.HTTPException) as error:
                    raise _download_error() from error
                if not block:
                    break
                context.checkpoint()
                size += len(block)
                if size > item.size:
                    raise ServiceError("model_integrity", "Model package file is too large", 502)
                digest.update(block)
                output.write(block)
                progress(size)
            output.flush()
            os.fsync(output.fileno())
    finally:
        close_response(response)
    if size < item.size:
        # 途中で切れた通信は再試行できる失敗として扱う。
        raise _download_error()
    if digest.hexdigest() != item.sha256:
        raise ServiceError("model_integrity", "Model package SHA-256 mismatch", 502)


def install_package(
    context: AnalysisContext,
    raw_manifest: bytes,
    adapters: dict[str, ModelAdapter],
    *,
    policy: DownloadPolicy | None = None,
    transport=None,
    on_bytes: Callable[[int, int], None] | None = None,
) -> InstallState:
    """
    {
      責務: [install_package: manifestの検証から公開まで、モデルパッケージを導入する],
      処理: [
        1: manifestを検証し、同じ内容が導入済みなら取得せず終える,
        2: models/の外の一時フォルダへ全ファイルを取得して検証する,
        3: 最後にmanifest.jsonを書き、フォルダ名の変更1回でmodels/<id>へ公開する,
        4: 成否や中止にかかわらず一時フォルダを消す
      ],
      引数: [
        context: artifact root・中止確認・進捗通知, raw_manifest: manifestのバイト列,
        adapters: 登録済みAdapterのID別辞書, policy: ダウンロード方針,
        transport: 通信の差し替え(テスト用),
        on_bytes: パッケージ全体の受信済みバイト数と総量を受け取る進捗通知(省略可)
      ],
      戻り値: [installed],
      副作用: [models/<id>/を作る。既存のフォルダは上書きも削除もしない],
      エラー: [
        ServiceError: invalid_model_manifest, model_install_conflict(別内容・破損・利用者の
        フォルダがある), model_download, model_integrity, model_install_failed(保存失敗)。
        AnalysisCancelled: 中止
      ],
      補足: [プロセスが強制終了した場合は.model-install/に残るが、導入済みには数えない]
    }
    """
    context.checkpoint()
    manifest = parse_install_manifest(raw_manifest, adapters)
    directory = resolve_artifact(context.root, f"models/{manifest.id}")
    conflict = ServiceError(
        "model_install_conflict", "A different or damaged package already uses this id", 409
    )

    def already_installed() -> bool:
        """
        {
          責務: [already_installed: 同じ内容の導入が完了しているか確認する],
          処理: [1: manifestの一致を確認する, 2: 全ファイルを検証する],
          引数: [なし],
          戻り値: [manifestが一致し全ファイルが正しければTrue]
        }
        """
        return (
            _read_installed(directory) == manifest
            and installed_state(context.root, manifest.id, checkpoint=context.checkpoint)
            == "installed"
        )

    if directory.exists():
        if already_installed():
            return "installed"
        raise conflict

    total = sum(item.size for item in manifest.files)
    finished = 0

    def progress(received: int) -> None:
        """
        {
          責務: [progress: パッケージ全体の受信割合を通知する],
          処理: [1: 完了分と受信中の合計を全体サイズで割って通知する],
          引数: [received: 取得中ファイルの受信済みバイト数],
          戻り値: [なし]
        }
        """
        context.report((finished + received) / total * 0.99, "downloading_model_package")
        if on_bytes is not None:
            on_bytes(finished + received, total)

    staging: Path | None = None
    try:
        staging_root = resolve_artifact(context.root, STAGING_NAME)
        staging_root.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=f"{manifest.id}-", dir=staging_root))
        for item in manifest.files:
            _fetch(
                context,
                item,
                staging / item.name,
                policy or DownloadPolicy(),
                transport,
                progress,
            )
            finished += item.size
        with (staging / MANIFEST_NAME).open("xb") as output:
            output.write(_serialize(manifest))
            output.flush()
            os.fsync(output.fileno())
        context.checkpoint()
        # mkdtempは所有者専用で作るため、通常のフォルダ権限へ戻してから公開する。
        staging.chmod(0o755)
        directory.parent.mkdir(parents=True, exist_ok=True)
        if directory.exists():
            # 取得中に別の処理が同じIDを導入した場合。
            if already_installed():
                return "installed"
            raise conflict
        os.rename(staging, directory)
    except OSError as error:
        raise ServiceError(
            "model_install_failed", "The model package cannot be saved", 503
        ) from error
    finally:
        if staging is not None:
            shutil.rmtree(staging, ignore_errors=True)
    context.report(1.0, "model_package_installed")
    return "installed"


def start_package_install(
    context: AnalysisContext,
    raw_manifest: bytes,
    adapters: dict[str, ModelAdapter],
    *,
    policy: DownloadPolicy | None = None,
    transport=None,
    on_bytes: Callable[[int, int], None] | None = None,
) -> dict[str, str]:
    """
    {
      責務: [start_package_install: REST向けに導入を1回実行し、結果のIDと状態を返す],
      処理: [
        1: manifestを検証してIDを取り出す,
        2: install_packageで導入する(成功・失敗の判定はそのまま上へ伝える),
        3: IDと導入後の状態を辞書にして返す
      ],
      引数: [
        context: artifact root・中止確認・進捗通知, raw_manifest: manifestのバイト列,
        adapters: 登録済みAdapterのID別辞書, policy: ダウンロード方針,
        transport: 通信の差し替え(テスト用。Noneは実HTTPS),
        on_bytes: 受信済みバイト数と総量の進捗通知(省略可。install_packageへ渡す)
      ],
      戻り値: [{"id": パッケージID, "state": InstallState}],
      副作用: [install_packageと同じ。ネットワークに触れるのは実HTTPS指定時だけ],
      エラー: [install_packageと同じServiceError・AnalysisCancelled],
      補足: [非同期化(Job化)はREST層の責務。この関数は同期で、呼び出し側がスレッドで実行する]
    }
    """
    manifest = parse_install_manifest(raw_manifest, adapters)
    state = install_package(
        context,
        raw_manifest,
        adapters,
        policy=policy,
        transport=transport,
        on_bytes=on_bytes,
    )
    return {"id": manifest.id, "state": state}


def package_install_status(
    root: Path,
    package_id: str,
    *,
    checkpoint: Callable[[], None] = lambda: None,
) -> dict[str, str]:
    """
    {
      責務: [package_install_status: REST向けに導入パッケージの状態を返す],
      処理: [1: installed_stateで状態を確認する, 2: IDと状態を辞書にして返す],
      引数: [root: artifact root, package_id: パッケージID, checkpoint: 中止確認],
      戻り値: [{"id": パッケージID, "state": InstallState}],
      エラー: [ServiceError: invalid_path。IDがパスとして不正・リンクを含む]
    }
    """
    return {
        "id": package_id,
        "state": installed_state(root, package_id, checkpoint=checkpoint),
    }
