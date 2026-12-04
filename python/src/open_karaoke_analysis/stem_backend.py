"""Pinned, lazily loaded UMX-HQ vocals model. No torch.hub code execution."""

import hashlib
import importlib.metadata
import os
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

from .adapters import AnalysisContext, resolve_artifact
from .artifact_io import hash_file
from .contracts import ServiceError

MODEL_ID = "umxhq-vocals"
WEIGHT_VERSION = "1.0.1"
WEIGHT_FILE = "vocals-b62c91ce.pth"
WEIGHT_SHA256 = "b62c91cedbc7a066f1778ead5b5cecb377aa3a46a31af1cce7c5c8769339d083"
WEIGHT_BYTES = 35_637_796
WEIGHT_URL = f"https://zenodo.org/api/records/3370489/files/{WEIGHT_FILE}/content"
MODEL_RATE = 44_100


def spectral_state_dict(state: dict) -> dict:
    """Migrate the pinned v1 checkpoint's transform buffers, not learned parameters.

    The publisher checkpoint bundled waveform transforms into OpenUnmix. Version 1.3
    moves these to Separator. Only these three known keys may be removed, and only as
    a complete set. The caller verifies the full checkpoint digest first and strictly
    loads every remaining parameter; unknown keys are never silently discarded.
    """
    legacy = {"sample_rate", "stft.window", "transform.0.window"}
    if legacy.intersection(state) and not legacy.issubset(state):
        raise ServiceError("model_incompatible", "Incomplete legacy transform buffer set", 503)
    return {key: value for key, value in state.items() if key not in legacy}


def file_sha256(path: Path, context: AnalysisContext) -> str:
    return hash_file(path, checkpoint=context.checkpoint, final_checkpoint=True)[0]


def verified_weights(context: AnalysisContext) -> Path:
    """Download only the pinned publisher file; never load an unverified checkpoint."""
    context.checkpoint()
    path = resolve_artifact(context.root, f"models/umxhq/{WEIGHT_FILE}")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if path.stat().st_size != WEIGHT_BYTES or file_sha256(path, context) != WEIGHT_SHA256:
            raise ServiceError(
                "model_integrity", "Cached UMX-HQ weights failed SHA-256 verification"
            )
        return path
    context.report(0.05, "downloading_model")
    fd, temporary = tempfile.mkstemp(prefix=".download-", dir=path.parent)
    try:
        request = urllib.request.Request(WEIGHT_URL, headers={"User-Agent": "OpenKaraoke/0.1"})
        with os.fdopen(fd, "wb") as stream:
            try:
                with urllib.request.urlopen(request, timeout=60) as response:
                    if not response.url.startswith("https://"):
                        raise ServiceError(
                            "model_download", "Insecure model download redirect", 502
                        )
                    digest = hashlib.sha256()
                    size = 0
                    while block := response.read(256 * 1024):
                        context.checkpoint()
                        size += len(block)
                        if size > WEIGHT_BYTES:
                            raise ServiceError("model_integrity", "Unexpected model download size")
                        digest.update(block)
                        stream.write(block)
                if size != WEIGHT_BYTES or digest.hexdigest() != WEIGHT_SHA256:
                    raise ServiceError(
                        "model_integrity", "Downloaded UMX-HQ weights failed verification"
                    )
            except (urllib.error.URLError, TimeoutError) as error:
                raise ServiceError(
                    "model_download", "Could not download pinned UMX-HQ weights", 503, True
                ) from error
            stream.flush()
            os.fsync(stream.fileno())
        context.checkpoint()
        # Unique temporary files allow two service instances to download without collisions.
        os.replace(temporary, path)
        return path
    finally:
        Path(temporary).unlink(missing_ok=True)


class UmxHqBackend:
    """
    {
      責務: [Open-Unmixの重みを読み込み、区間ごとの歌声を推定する],
      フィールド: [model: 分離器, device: 推定device, context: 中止を確認する解析context,
        cpu_fallback_chunks: GPUで非有限値が出てCPUで計算し直した区間数]
    }
    """

    context: AnalysisContext | None = None
    cpu_fallback_chunks = 0

    def identity(self, device: str) -> dict:
        try:
            packages = {
                name: importlib.metadata.version(name)
                for name in ("openunmix", "torch", "torchaudio", "numpy", "scipy", "soundfile")
            }
        except importlib.metadata.PackageNotFoundError as error:
            raise ServiceError(
                "dependency_missing", "Install the analysis package with the stems extra", 503
            ) from error
        if packages["openunmix"] != "1.3.0":
            raise ServiceError("incompatible_runtime", "This adapter requires openunmix 1.3.0", 503)
        return {
            "id": MODEL_ID,
            "version": WEIGHT_VERSION,
            "weights_sha256": WEIGHT_SHA256,
            "weights_url": WEIGHT_URL,
            "weights_license": "MIT",
            "license_record": "https://zenodo.org/records/3370489",
            "code_license": "MIT",
            "model_sample_rate": MODEL_RATE,
            "device": device,
            "runtime_versions": packages,
        }

    def prepare(self, context: AnalysisContext, device: str, niter: int) -> None:
        try:
            import torch
            from openunmix import umxhq_spec
            from openunmix.model import Separator
        except (ImportError, OSError) as error:
            raise ServiceError(
                "dependency_missing", "The stems runtime could not be loaded", 503
            ) from error
        if device == "cuda" and not torch.cuda.is_available():
            raise ServiceError("device_unavailable", "CUDA was requested but is unavailable", 503)
        path = verified_weights(context)
        context.checkpoint()
        context.report(0.08, "loading_model")
        # No unsafe pickle fallback, no arbitrary classes, no downloaded Python source.
        state = torch.load(path, map_location="cpu", weights_only=True)
        targets = umxhq_spec(targets=["vocals"], pretrained=False, device="cpu")
        targets["vocals"].load_state_dict(spectral_state_dict(state), strict=True)
        self.model = Separator(
            targets,
            residual=True,
            niter=niter,
            sample_rate=MODEL_RATE,
            n_fft=4096,
            n_hop=1024,
            wiener_win_len=300,
        ).to(device)
        self.model.freeze()
        self.device = device
        self.context = context
        context.checkpoint()

    def vocals(self, samples):
        """
        {
          責務: [1区間の歌声を推定し、GPUで非有限値が出た区間だけ同じモデルをCPUで計算し直す],
          処理: [1: 指定deviceで推定する, 2: GPU出力が非有限なら中止を確認する,
            3: CPUで再推定して件数を数える],
          引数: [samples: 44.1 kHzのfloat32 frames x 2ch],
          戻り値: [入力と同じ形の歌声。CPUでも非有限値なら呼び出し側の検査で失敗する]
        }
        """
        import numpy as np

        result = self._separate(samples, self.device)
        # ほぼモノラルの区間では、GPUのWiener後処理がNaNを返すことがある。
        if self.device != "cpu" and not np.isfinite(result).all():
            if self.context is not None:
                self.context.checkpoint()
            self.cpu_fallback_chunks += 1
            result = self._separate(samples, "cpu")
        return result

    def _separate(self, samples, device: str):
        """
        {
          責務: [指定deviceで1回推定し、modelを元のdeviceへ戻す],
          処理: [1: 短い末尾を詰め物する, 2: 必要ならmodelを移す, 3: 推定する, 4: 元へ戻す],
          引数: [samples: 44.1 kHzのfloat32 frames x 2ch, device: 推定に使うdevice],
          戻り値: [frames x 2chの推定結果]
        }
        """
        import numpy as np
        import torch

        length = len(samples)
        # Centered STFT uses reflect padding; very short tails still require 2049+ samples.
        if length < 4096:
            samples = np.pad(samples, ((0, 4096 - length), (0, 0)))
        tensor = torch.from_numpy(np.ascontiguousarray(samples.T)).unsqueeze(0).to(device)
        if device != self.device:
            self.model.to(device)
        try:
            with torch.inference_mode():
                return self.model(tensor)[0, 0, :, :length].cpu().numpy().T.copy()
        finally:
            if device != self.device:
                self.model.to(self.device)

    def close(self) -> None:
        if hasattr(self, "model"):
            del self.model
