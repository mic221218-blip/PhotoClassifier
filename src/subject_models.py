"""Locate and prepare the exact weights used by the evaluated subject overview."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from hashlib import file_digest, sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import urlopen

from src.paths import model_directories
from src.sky_ai import MODEL_SHA256 as SEGMENTER_SHA256

ROOT = Path(__file__).resolve().parents[1]
CLIP_URL = "https://huggingface.co/Xenova/clip-vit-base-patch32/resolve/6b7c523703ae26e39be4b03774966f8571c7f523/"
SEGMENTER_URL = "https://huggingface.co/Xenova/segformer-b0-finetuned-ade-512-512/resolve/d3e5499fa8701ff0453ca940a8dfeae39b2f1504/"


@dataclass(frozen=True)
class Asset:
    path: str
    url: str
    size: int
    digest: str


ASSETS = (
    Asset("clip/int8/vision_model_int8.onnx", CLIP_URL + "onnx/vision_model_int8.onnx",
          88648877, "0ab0c1b3ace708e539633af1744d5a95247fe4e14d3e08ff197ef82a6cb9bd93"),
    Asset("clip/int8/text_model_int8.onnx", CLIP_URL + "onnx/text_model_int8.onnx",
          64070791, "18845f2ccc35223bb7fec403383a131154b11ac0918df25cf51986df5efd3a21"),
    Asset("clip/tokenizer.json", CLIP_URL + "tokenizer.json",
          2224119, "f7f3b7af117d467b58374797691a6438d3e6b9e9cef800dfd5dced7f697a90cd"),
    Asset("segformer-b0/model.onnx", SEGMENTER_URL + "onnx/model.onnx", 15335446, SEGMENTER_SHA256),
)


@lru_cache(maxsize=32)
def _file_hash(path, inode, size, mtime_ns, ctime_ns):
    with path.open("rb") as handle:
        return file_digest(handle, "sha256").hexdigest()


def model_digest(path: Path, *, expected_size: int | None = None) -> str | None:
    stat = path.stat()
    if expected_size is not None and stat.st_size != expected_size:
        return None
    return _file_hash(path, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


def verified(folder, asset):
    try:
        return model_digest(folder / asset.path, expected_size=asset.size) == asset.digest
    except OSError:
        return False


def find_models():
    for folder in model_directories(ROOT):
        if all(verified(folder, asset) for asset in ASSETS):
            return folder
    raise FileNotFoundError("题材模型缺失或校验未通过，请点「准备模型」。")


@contextmanager
def _source(asset, source):
    if source is not None:
        with (source / asset.path).open("rb") as handle:
            yield handle
    else:
        with urlopen(asset.url, timeout=25) as response:
            yield response


def prepare_models(destination, *, source=None, progress=lambda done, total, name: None,
                   cancelled=lambda: False):
    """Reuse verified assets. Publish each completed download/import by atomic replace."""
    total = sum(asset.size for asset in ASSETS)
    done = 0
    for asset in ASSETS:
        if cancelled():
            raise InterruptedError("已停止准备；重试时会沿用通过校验的文件。")
        path = destination / asset.path
        progress(done, total, path.name)
        if not verified(destination, asset):
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = None
            try:
                digest = sha256()
                received = 0
                with _source(asset, source) as reader, NamedTemporaryFile(dir=path.parent, delete=False) as writer:
                    temp = Path(writer.name)
                    while chunk := reader.read(1024 * 1024):
                        if cancelled():
                            raise InterruptedError("已停止准备；重试时会沿用通过校验的文件。")
                        received += len(chunk)
                        if received > asset.size:
                            raise ValueError(f"{path.name} 大小与预期不符")
                        digest.update(chunk)
                        writer.write(chunk)
                        progress(done + received, total, path.name)
                if received != asset.size or digest.hexdigest() != asset.digest:
                    raise ValueError(f"{path.name} 校验失败，请重新准备")
                temp.replace(path)
            finally:
                if temp is not None:
                    temp.unlink(missing_ok=True)
        done += asset.size
        progress(done, total, path.name)
    return destination
