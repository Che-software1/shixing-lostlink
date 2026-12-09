# -*- coding: utf-8 -*-
"""Local Chinese semantic text embeddings using BGE-small-zh-v1.5 ONNX."""
from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Sequence

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
MODEL_DIR = Path(os.environ.get(
    "SHIXING_TEXT_MODEL_DIR", str(ROOT / "models" / "bge-small-zh-v1.5-onnx")
))
MODEL_FILE = MODEL_DIR / "onnx" / "model.onnx"
TOKENIZER_FILE = MODEL_DIR / "tokenizer.json"
MODEL_ID = "BAAI/bge-small-zh-v1.5"
EMBED_DIM = 512
MAX_LENGTH = 128
QUERY_INSTRUCTION = "为这个句子生成表示以用于检索相关文章："
TEXT_EMBED_VERSION = "bge-small-zh-v1.5-cls-128-v1"


def l2norm(values: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(values, axis=-1, keepdims=True)
    return values / np.clip(norms, 1e-8, None)


class BgeTextEncoder:
    """Small local CPU encoder. The model and tokenizer must be mounted locally."""

    _instance: "BgeTextEncoder | None" = None
    _lock = threading.Lock()

    def __init__(self, model_file: str | Path = MODEL_FILE,
                 tokenizer_file: str | Path = TOKENIZER_FILE) -> None:
        import onnxruntime as ort
        from tokenizers import Tokenizer

        model_path = Path(model_file)
        tokenizer_path = Path(tokenizer_file)
        if not model_path.is_file() or not tokenizer_path.is_file():
            raise FileNotFoundError(
                f"BGE 本地模型文件不完整：需要 {model_path} 和 {tokenizer_path}"
            )
        self.tokenizer = Tokenizer.from_file(str(tokenizer_path))
        self.tokenizer.enable_truncation(max_length=MAX_LENGTH)
        pad_id = self.tokenizer.token_to_id("[PAD]")
        self.tokenizer.enable_padding(
            direction="right", pad_id=0 if pad_id is None else pad_id,
            pad_token="[PAD]",
        )
        options = ort.SessionOptions()
        options.intra_op_num_threads = max(1, min(2, os.cpu_count() or 2))
        options.inter_op_num_threads = 1
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self.session = ort.InferenceSession(
            str(model_path), options, providers=["CPUExecutionProvider"]
        )
        self.input_names = {entry.name for entry in self.session.get_inputs()}
        self.output_name = self.session.get_outputs()[0].name
        self.dim = EMBED_DIM
        self._infer_lock = threading.Lock()

    @classmethod
    def get(cls) -> "BgeTextEncoder":
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    @classmethod
    def reset(cls) -> None:
        with cls._lock:
            cls._instance = None

    def encode_texts(self, texts: Sequence[str], batch_size: int = 8,
                     query: bool = False) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        prepared = [
            (QUERY_INSTRUCTION + str(text).strip()) if query else str(text).strip()
            for text in texts
        ]
        outputs: list[np.ndarray] = []
        for start in range(0, len(prepared), max(1, batch_size)):
            chunk = prepared[start:start + max(1, batch_size)]
            encodings = self.tokenizer.encode_batch(chunk)
            feed: dict[str, np.ndarray] = {}
            if "input_ids" in self.input_names:
                feed["input_ids"] = np.asarray([e.ids for e in encodings], dtype=np.int64)
            if "attention_mask" in self.input_names:
                feed["attention_mask"] = np.asarray(
                    [e.attention_mask for e in encodings], dtype=np.int64
                )
            if "token_type_ids" in self.input_names:
                feed["token_type_ids"] = np.asarray(
                    [e.type_ids for e in encodings], dtype=np.int64
                )
            with self._infer_lock:
                hidden = np.asarray(
                    self.session.run([self.output_name], feed)[0], dtype=np.float32
                )
            # BGE v1.5 uses the first-token (CLS) vector followed by L2 normalization.
            pooled = hidden[:, 0, :]
            if pooled.shape[-1] != self.dim:
                raise ValueError(f"BGE 输出维度异常：{pooled.shape[-1]}，预期 {self.dim}")
            outputs.append(l2norm(pooled))
        return np.concatenate(outputs, axis=0).astype(np.float32)

