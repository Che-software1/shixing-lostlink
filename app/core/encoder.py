# -*- coding: utf-8 -*-
"""拾星 · 图像编码器

使用 Chinese-CLIP ViT-B/16 的视觉塔（ONNX fp16），输出 L2 归一化的 512 维向量。
不在生产环境加载 PyTorch，以便在 2 GiB 内存的服务器上稳定运行。
模型或运行时缺失时由调用方降级为纯文本 / 结构化匹配。
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Sequence

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MODEL = ROOT / "models" / "cn_clip_vision.fp16.onnx"
MODEL_NAME = "OFA-Sys/chinese-clip-vit-base-patch16"
# CLIP / Chinese-CLIP ViT-B/16 预处理
CLIP_MEAN = np.array([0.48145466, 0.4578275, 0.40821073], dtype=np.float32).reshape(1, 3, 1, 1)
CLIP_STD = np.array([0.26862954, 0.26130258, 0.27577711], dtype=np.float32).reshape(1, 3, 1, 1)
IMAGE_SIZE = 224
EMBED_DIM = 512


def l2norm(x: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(x, axis=-1, keepdims=True)
    return x / np.clip(n, 1e-8, None)


def as_vec(value) -> np.ndarray | None:
    if value is None or value == "":
        return None
    if isinstance(value, np.ndarray):
        arr = value.astype(np.float32, copy=False)
    elif isinstance(value, (list, tuple)):
        arr = np.asarray(value, dtype=np.float32)
    else:
        try:
            arr = np.asarray(json.loads(value), dtype=np.float32)
        except Exception:
            return None
    if arr.ndim != 1 or arr.size < 8:
        return None
    n = float(np.linalg.norm(arr))
    if n < 1e-8:
        return None
    return (arr / n).astype(np.float32)


def vec_to_text(vec: np.ndarray) -> str:
    return json.dumps([round(float(x), 6) for x in np.asarray(vec, dtype=np.float32).tolist()])


def model_path() -> Path:
    override = os.environ.get("SHIXING_VISION_MODEL", "").strip()
    if override:
        return Path(override)
    return DEFAULT_MODEL


def preprocess_image(image: str | Image.Image) -> np.ndarray:
    from PIL import ImageOps
    im = Image.open(image) if isinstance(image, str) else image.copy()
    im = ImageOps.exif_transpose(im).convert("RGB")
    width, height = im.size
    if width == height:
        im = im.resize((IMAGE_SIZE, IMAGE_SIZE), Image.BICUBIC)
    elif width < height:
        im = im.resize((IMAGE_SIZE, int(round(height * IMAGE_SIZE / width))), Image.BICUBIC)
        top = max(0, (im.size[1] - IMAGE_SIZE) // 2)
        im = im.crop((0, top, IMAGE_SIZE, top + IMAGE_SIZE))
    else:
        im = im.resize((int(round(width * IMAGE_SIZE / height)), IMAGE_SIZE), Image.BICUBIC)
        left = max(0, (im.size[0] - IMAGE_SIZE) // 2)
        im = im.crop((left, 0, left + IMAGE_SIZE, IMAGE_SIZE))
    if im.size != (IMAGE_SIZE, IMAGE_SIZE):
        im = im.resize((IMAGE_SIZE, IMAGE_SIZE), Image.BICUBIC)
    arr = np.asarray(im, dtype=np.float32) / 255.0
    arr = arr.transpose(2, 0, 1)[None, ...]
    return (arr - CLIP_MEAN) / CLIP_STD


def preprocess_image_views(image: str | Image.Image) -> np.ndarray:
    """Create complementary views: standard crop, tighter item crop, and the full scene."""
    from PIL import Image, ImageOps

    source = Image.open(image) if isinstance(image, str) else image.copy()
    source = ImageOps.exif_transpose(source).convert("RGB")
    center_crop = preprocess_image(source)

    # Lost-item photos often show a small object in the middle of a desk or floor.
    # A tighter square gives its shape and markings more pixels without requiring
    # an extra detector. Keep the regular and full-frame views for off-center items.
    width, height = source.size
    crop_size = max(1, int(round(min(width, height) * 0.72)))
    left = max(0, (width - crop_size) // 2)
    top = max(0, (height - crop_size) // 2)
    detail_crop = source.crop((left, top, left + crop_size, top + crop_size))

    full_frame = ImageOps.pad(
        source,
        (IMAGE_SIZE, IMAGE_SIZE),
        method=Image.BICUBIC,
        color=(127, 127, 127),
        centering=(0.5, 0.5),
    )
    return np.concatenate(
        (center_crop, preprocess_image(detail_crop), preprocess_image(full_frame)),
        axis=0,
    )


VISION_EMBED_VERSION = "cnclip-vitb16-center-detail-fullframe-3"


class ClipEncoder:
    """线程安全的 Chinese-CLIP 视觉编码器（ONNX Runtime，CPU，fp16 权重）。"""

    _instance: "ClipEncoder | None" = None
    _lock = threading.Lock()

    def __init__(self, path: str | Path | None = None) -> None:
        import onnxruntime as ort

        self.path = Path(path) if path else model_path()
        if not self.path.is_file():
            raise FileNotFoundError(f"找不到图像模型：{self.path}")
        options = ort.SessionOptions()
        options.intra_op_num_threads = max(1, min(2, os.cpu_count() or 2))
        options.inter_op_num_threads = 1
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self.session = ort.InferenceSession(
            str(self.path), options, providers=["CPUExecutionProvider"]
        )
        model_input = self.session.get_inputs()[0]
        self.input_name = model_input.name
        self.dynamic_batch = not isinstance(model_input.shape[0], int)
        self.output_name = self.session.get_outputs()[0].name
        self.dim = EMBED_DIM
        self.model_id = MODEL_NAME
        self._infer_lock = threading.Lock()

    @classmethod
    def get(cls) -> "ClipEncoder":
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    @classmethod
    def reset(cls) -> None:
        with cls._lock:
            cls._instance = None

    def encode_images(self, images: Sequence[str | Image.Image], batch_size: int = 1) -> np.ndarray:
        if not images:
            return np.zeros((0, self.dim), dtype=np.float32)
        out = []
        for i in range(0, len(images), batch_size):
            chunk = images[i:i + batch_size]
            pixels = np.concatenate([preprocess_image_views(im) for im in chunk], axis=0)
            # Square photos can have identical standard and full-frame views.
            # Reuse that result only when the model allows a variable batch.
            indices = list(range(len(pixels)))
            if self.dynamic_batch:
                for start in range(0, len(pixels), 3):
                    if np.array_equal(pixels[start], pixels[start + 2]):
                        indices[start + 2] = start
            unique = sorted(set(indices))
            model_pixels = pixels if len(unique) == len(indices) else pixels[unique]
            with self._infer_lock:
                feat = self.session.run([self.output_name], {self.input_name: model_pixels})[0]
            if len(unique) != len(indices):
                positions = {index: pos for pos, index in enumerate(unique)}
                feat = feat[[positions[index] for index in indices]]
            views = l2norm(feat.astype(np.float32)).reshape(len(chunk), 3, -1)
            # Prefer object detail while preserving context to avoid overfitting
            # to a single crop when the item is off-center.
            pooled = views[:, 0] * 0.4 + views[:, 1] * 0.4 + views[:, 2] * 0.2
            out.append(l2norm(pooled))
        return np.concatenate(out, axis=0).astype(np.float32)

    def encode_texts(self, texts: Sequence[str], batch_size: int = 16) -> np.ndarray:
        """当前部署只加载视觉塔，文向量留空，避免假装有跨模态编码。"""
        return np.zeros((len(texts), self.dim), dtype=np.float32)


