"""Lazy Japanese Wav2Vec2 acoustic backend, isolated from the alignment algorithm."""

import hashlib
import http.client
import importlib.metadata
import json
import os
import ssl
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from .adapters import atomic_json, resolve_artifact
from .artifact_io import hash_file
from .contracts import ServiceError
from .device import autocast_context, run_with_oom_fallback, to_device_or_cpu

MODEL_ID = "jonatasgrosman/wav2vec2-large-xlsr-53-japanese"
REVISION = "cf031e020336460d15a417eba710bbc5bb43be9a"
WEIGHT_SHA256 = "4f6821dcd79770fcd4c11487c4ee5c040b3a7e1863425224014ba5ea8fbc1b67"
TRANSFORMERS_VERSION = "4.57.1"
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
FILES = {
    "config.json": 131_072,
    "preprocessor_config.json": 16_384,
    "vocab.json": 131_072,
    "pytorch_model.bin": 1_500_000_000,
}


@dataclass(frozen=True)
class DownloadPolicy:
    """Explicit HTTP policy; redirects are followed here, never by a framework handler."""

    max_redirects: int = 5
    timeout: float = 60.0
    allowed_hosts: tuple[str, ...] | None = None  # None: any host; entries match suffixes

    def check_url(self, url: str) -> None:
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname:
            raise ServiceError("model_download", "Insecure alignment-model URL", 502)
        host = parts.hostname.lower()
        if self.allowed_hosts is not None and not any(
            host == allowed or host.endswith("." + allowed) for allowed in self.allowed_hosts
        ):
            raise ServiceError("model_download", "Alignment-model host is not allowed", 502)


class HttpsTransport:
    """Single request, no redirect following. Returns an http.client response."""

    def __call__(self, url: str, timeout: float, headers: dict):
        parts = urlsplit(url)
        connection = http.client.HTTPSConnection(
            parts.hostname, parts.port, timeout=timeout, context=ssl.create_default_context()
        )
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        try:
            connection.request("GET", path, headers=headers)
            response = connection.getresponse()
        except BaseException:
            connection.close()
            raise
        response.closer = connection  # closed together with the response by open_download
        return response


def open_download(policy: DownloadPolicy, url: str, transport=None):
    """Return a 200 response after validating every hop BEFORE it is requested."""
    transport = transport or HttpsTransport()
    headers = {"User-Agent": "OpenKaraoke/0.1"}
    for _hop in range(policy.max_redirects + 1):
        policy.check_url(url)
        response = transport(url, policy.timeout, headers)
        status = response.status
        if status == 200:
            return response
        location = response.getheader("Location") if status in REDIRECT_STATUSES else None
        close_response(response)
        if status in REDIRECT_STATUSES:
            if not location:
                raise ServiceError("model_download", "Alignment-model redirect lacks Location", 502)
            url = urljoin(url, location)
            continue
        retryable = status == 429 or status >= 500
        raise ServiceError(
            "model_download",
            f"Alignment model download rejected (HTTP {status})",
            503 if retryable else 502,
            retryable,
        )
    raise ServiceError("model_download", "Too many alignment-model redirects", 502)


def close_response(response) -> None:
    try:
        response.close()
    finally:
        closer = getattr(response, "closer", None)
        if closer is not None:
            closer.close()


DOWNLOAD_POLICY = DownloadPolicy()


def digest_file(path: Path, context, limit: int) -> str:
    if not path.is_file() or path.stat().st_size > limit:
        raise ServiceError("model_integrity", "Invalid cached alignment-model file")
    return hash_file(
        path,
        checkpoint=context.checkpoint,
        max_bytes=limit,
        oversize_error=lambda: ServiceError(
            "model_integrity", "Invalid cached alignment-model file"
        ),
    )[0]


def _within_declared_limit(declared: str, limit: int) -> bool:
    # ASCII digits only, and bounded length so int() never hits the str->int digit limit.
    value = declared.strip()
    return value.isascii() and value.isdigit() and len(value) <= 20 and int(value) <= limit


def download_file(context, directory: Path, name: str, limit: int, transport=None) -> str:
    """Only fixed upstream names/revision; downloads publish by atomic replacement."""
    url = f"https://huggingface.co/{MODEL_ID}/resolve/{REVISION}/{name}"
    fd, temporary = tempfile.mkstemp(prefix=".download-", dir=directory)
    digest, size = hashlib.sha256(), 0
    try:
        with os.fdopen(fd, "wb") as output:
            try:
                response = open_download(DOWNLOAD_POLICY, url, transport)
                try:
                    declared = response.getheader("Content-Length")
                    if declared is not None and not _within_declared_limit(declared, limit):
                        raise ServiceError("model_integrity", "Alignment-model file too large")
                    while block := response.read(1024 * 1024):
                        context.checkpoint()
                        size += len(block)
                        if size > limit:
                            raise ServiceError("model_integrity", "Alignment-model file too large")
                        digest.update(block)
                        output.write(block)
                finally:
                    close_response(response)
            except (OSError, http.client.HTTPException) as error:
                raise ServiceError(
                    "model_download", "Alignment model download failed", 503, True
                ) from error
            output.flush()
            os.fsync(output.fileno())
        if name == "pytorch_model.bin" and digest.hexdigest() != WEIGHT_SHA256:
            raise ServiceError("model_integrity", "Alignment checkpoint SHA-256 mismatch")
        context.checkpoint()
        os.replace(temporary, directory / name)
        return digest.hexdigest()
    finally:
        Path(temporary).unlink(missing_ok=True)


def model_snapshot(context, allow_download: bool) -> tuple[Path, dict]:
    relative = f"models/alignment-ja/{REVISION}"
    directory = resolve_artifact(context.root, relative)
    manifest_path = resolve_artifact(context.root, f"{relative}/snapshot.json")
    paths = {name: resolve_artifact(context.root, f"{relative}/{name}") for name in FILES}
    context.checkpoint()
    if manifest_path.is_file():
        try:
            if manifest_path.stat().st_size > 8192:
                raise ValueError("oversized manifest")
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if manifest["revision"] != REVISION or set(manifest["sha256"]) != set(FILES):
                raise ValueError("wrong snapshot")
            for name, limit in FILES.items():
                expected = (
                    WEIGHT_SHA256 if name == "pytorch_model.bin" else manifest["sha256"][name]
                )
                if digest_file(paths[name], context, limit) != expected:
                    raise ValueError("invalid hash")
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise ServiceError(
                "model_integrity", "Alignment-model snapshot is incomplete or corrupt"
            ) from error
        return directory, manifest
    if not allow_download:
        raise ServiceError(
            "model_not_installed", "A verified alignment model is required; downloads disabled", 503
        )
    directory.mkdir(parents=True, exist_ok=True)
    context.report(0.03, "downloading_alignment_model")
    hashes = {name: download_file(context, directory, name, limit) for name, limit in FILES.items()}
    manifest = {"model": MODEL_ID, "revision": REVISION, "sha256": hashes}
    atomic_json(manifest_path, manifest)
    return directory, manifest


class JapaneseCtcBackend:
    """Protocol: prepare(context, options), emissions(mono16k), identity(), close()."""

    blank_id = 0

    def __init__(self):
        self.vocabulary: dict[str, int] = {}
        self.snapshot = None
        self.device = "cpu"
        self.half = False

    def identity(self) -> dict:
        packages = {}
        for name in ("transformers", "torch", "numpy", "scipy", "soundfile"):
            try:
                packages[name] = importlib.metadata.version(name)
            except importlib.metadata.PackageNotFoundError:
                packages[name] = None
        return {
            "id": MODEL_ID,
            "revision": REVISION,
            "weights_sha256": WEIGHT_SHA256,
            "weights_license": "Apache-2.0",
            "code_license": "Apache-2.0",
            "model_sample_rate": 16_000,
            "runtime_versions": packages,
            "snapshot": self.snapshot,
            "device": getattr(self, "device", None),
        }

    def prepare(self, context, options: dict) -> None:
        try:
            if importlib.metadata.version("transformers") != TRANSFORMERS_VERSION:
                raise ServiceError("incompatible_runtime", "Requires transformers 4.57.1", 503)
            import torch
            from transformers import Wav2Vec2FeatureExtractor, Wav2Vec2ForCTC
        except (ImportError, OSError, importlib.metadata.PackageNotFoundError) as error:
            raise ServiceError(
                "dependency_missing", "Install the analysis alignment extra", 503
            ) from error
        if options["device"] == "cuda" and not torch.cuda.is_available():
            raise ServiceError("device_unavailable", "CUDA is unavailable", 503)
        directory, self.snapshot = model_snapshot(context, options["allow_model_download"])
        context.checkpoint()
        context.report(0.08, "loading_alignment_model")
        try:
            # Explicit classes + local-only loading: no remote Python or unsafe pickle fallback.
            model, details = Wav2Vec2ForCTC.from_pretrained(
                directory,
                local_files_only=True,
                use_safetensors=False,
                weights_only=True,
                output_loading_info=True,
            )
            if any(
                details.get(key)
                for key in ("missing_keys", "unexpected_keys", "mismatched_keys", "error_msgs")
            ):
                raise ValueError("Checkpoint does not exactly match the model")
            self.processor = Wav2Vec2FeatureExtractor.from_pretrained(
                directory, local_files_only=True
            )
            vocab = json.loads((directory / "vocab.json").read_text(encoding="utf-8"))
            if (
                self.processor.sampling_rate != 16_000
                or model.config.pad_token_id != 0
                or len(vocab) != model.config.vocab_size
                or set(vocab.values()) != set(range(model.config.vocab_size))
            ):
                raise ValueError("Unsupported acoustic model layout")
            self.vocabulary = {
                char.casefold(): index for char, index in vocab.items() if len(char) == 1
            }
            # モデルは1回だけ対象デバイスへ転送する。fp16はautocastで適用し重みはfp32のまま保つ。
            # 転送中のOOMはCPUへ落として準備を完了する。
            model, self.device = to_device_or_cpu(model.eval(), options["device"])
            self.half = self.device == "cuda"
            self.model = model
        except (ValueError, RuntimeError, OSError, KeyError) as error:
            raise ServiceError(
                "model_load_failed", "Could not load the verified alignment model", 503
            ) from error
        context.checkpoint()

    def emissions(self, samples):
        """
        {
          責務: [emissions: 16kHz monoの音声からCTCのlog確率を返し、OOM時はfp32→CPUへ落とす]
          処理: [
            1: 特徴量をCPUで作る,
            2: 対象デバイスでfp16 autocast推論,
            3: OOMならfp32→CPUの順に再試行,
            4: log_softmaxをfloat32で計算してCPUのnumpyへ戻す
          ]
          引数: [samples: 16kHz monoのfloat32配列]
          戻り値: [frames x vocab のlog確率numpy配列]
          副作用: [OOM時はモデルを一度だけfp32/CPUへ移し、以降もその状態を保つ]
          エラー: [OOM以外の例外はそのまま、全段階OOMなら最後のOOM例外]
          補足: [CTC整列は全体文脈に依存するため、音声の分割による縮小はしない]
        }
        """
        import torch

        encoded = self.processor(samples, sampling_rate=16_000, return_tensors="pt")

        def to_fp32() -> None:
            """
            {
              責務: [to_fp32: OOM段階: fp16をやめfp32へ切り替える]
              処理: [1: 半精度フラグを下げる(必要なら重みをfloat化)]
              引数: [なし]
              戻り値: [None]
            }
            """
            self.half = False

        def to_cpu() -> None:
            """
            {
              責務: [to_cpu: OOM段階: モデルをCPU/fp32へ移す]
              処理: [1: モデルをCPUへ転送し状態を更新する]
              引数: [なし]
              戻り値: [None]
            }
            """
            self.model = self.model.to("cpu")
            self.device, self.half = "cpu", False

        stages = [("gpu_fp16", None)]
        if self.device == "cuda":
            stages += [("gpu_fp32", to_fp32), ("cpu_fp32", to_cpu)]

        def run(_stage: str):
            """
            {
              責務: [run: 段階ごとの1回分の推論を実行する]
              処理: [1: 入力を対象デバイスへ置いて推論し結果を返す]
              引数: [_stage: 段階名(未使用)]
              戻り値: [推論結果]
            }
            """
            inputs = {key: value.to(self.device) for key, value in encoded.items()}
            with torch.inference_mode(), autocast_context(self.device, self.half):
                logits = self.model(**inputs).logits
            return logits[0].float().log_softmax(dim=-1).cpu().numpy()

        return run_with_oom_fallback(stages, run)

    def close(self) -> None:
        if hasattr(self, "model"):
            del self.model
