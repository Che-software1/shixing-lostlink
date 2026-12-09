# -*- coding: utf-8 -*-
"""拾星 LostLink · 匹配引擎

多信号融合排序：
    结构化信号（品类/颜色/地点/时间）
  + 语义信号（Chinese-CLIP 图-图 + BGE 本地文本向量）
  + 字面信号（字符 bigram 与单字重合、细节特征重合）
  + 无 CLIP 时的弱图像信号（颜色分布，权重压低，避免「都是深色」就互相命中）
→ 冷启动线性权重 + sigmoid。这里没有另训排序模型。
"""
from __future__ import annotations

import json
import math
import os
import threading
from dataclasses import dataclass, field
from datetime import datetime
from typing import Sequence

import numpy as np

from . import lexicon as LX

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FEATURE_NAMES = [
    "s_cat", "s_color", "s_place", "s_time", "s_img",
    "s_txtimg", "s_txttxt", "s_kw", "s_detail", "s_cat_img", "s_semantic",
]
FEATURE_CN = {
    "s_cat": "品类一致", "s_color": "颜色接近", "s_place": "地点接近",
    "s_time": "时间吻合", "s_img": "照片相似", "s_txtimg": "描述↔照片",
    "s_txttxt": "描述↔描述", "s_kw": "关键词重合", "s_detail": "细节特征",
    "s_cat_img": "识图品类",
    "s_semantic": "语义相似",
}
# 冷启动权重。没有另训排序模型；CLIP 三项缺失时保持 0，不假装有语义分。
DEFAULT_W = np.array([2.2, 1.4, 1.0, 0.8, 2.5, 1.6, 1.3, 0.9, 1.2, 0.6, 1.6], dtype=np.float32)
DEFAULT_B = -3.2
# Chinese-CLIP fp16 实测：异物余弦常到 ~0.85，同物配对约 0.97+。floor 提到 0.85，避免异物吃到「照片相似」。
VISION_COS_FLOOR = 0.85
VISION_COS_SPAN = 0.14
TEXT_COS_FLOOR = 0.48
TEXT_COS_SPAN = 0.32
_HIST_CACHE: dict[str, np.ndarray | None] = {}


def bigrams(s: str) -> set[str]:
    s = "".join(ch for ch in s if not ch.isspace())
    if len(s) < 2:
        return {s} if s else set()
    return {s[i:i + 2] for i in range(len(s) - 1)}


def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def char_set(s: str) -> set[str]:
    stop = set("的了在是有和与或及就都也吧吗呢啊我它上下着过一不")
    return {ch for ch in s if "\u4e00" <= ch <= "\u9fff" and ch not in stop}


def text_overlap(a: str, b: str) -> float:
    """bigram 看原句重合，单字重合兜住「木质 / 木头」这类近义说法。"""
    bg = jaccard(bigrams(a), bigrams(b))
    cg = jaccard(char_set(a), char_set(b))
    return max(bg, 0.72 * cg)


def _resolve_image(image_field: str | None) -> str | None:
    if not image_field:
        return None
    raw = str(image_field).replace("\\", "/").lstrip("/")
    candidates = [
        os.path.join(ROOT, raw),
        os.path.join(ROOT, "data", "raw", os.path.basename(raw)),
        os.path.join(ROOT, "data", "uploads", os.path.basename(raw)),
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    return None


def _color_hist(path: str) -> np.ndarray | None:
    if path in _HIST_CACHE:
        return _HIST_CACHE[path]
    try:
        from PIL import Image
        image = Image.open(path).convert("RGB").resize((48, 48))
        arr = np.asarray(image, dtype=np.int16)
        arr = arr[6:42, 6:42]
        bins = np.clip(arr // 64, 0, 3)
        idx = bins[:, :, 0] * 16 + bins[:, :, 1] * 4 + bins[:, :, 2]
        hist = np.bincount(idx.ravel(), minlength=64).astype(np.float32)
        hist /= float(hist.sum()) + 1e-8
    except Exception:
        hist = None
    _HIST_CACHE[path] = hist
    return hist


def known_category(category: str | None) -> bool:
    return bool(category and category != "other")


def vision_cosine_score(cos: float) -> float:
    """把视觉余弦映射到 [0, 1]。低于 floor 视为不像，接近 0.95 才算很像。"""
    return float(np.clip((float(cos) - VISION_COS_FLOOR) / VISION_COS_SPAN, 0.0, 1.0))


def text_semantic_score(cos: float) -> float:
    """Calibrate raw BGE cosine conservatively; generic topical similarity gets no boost."""
    return float(np.clip((float(cos) - TEXT_COS_FLOOR) / TEXT_COS_SPAN, 0.0, 1.0))


def image_color_similarity(path_a: str | None, path_b: str | None) -> float | None:
    """无 CLIP 时的弱图像信号。只看中心区域颜色分布。"""
    fa, fb = _resolve_image(path_a), _resolve_image(path_b)
    if not fa or not fb:
        return None
    ha, hb = _color_hist(fa), _color_hist(fb)
    if ha is None or hb is None:
        return None
    na = float(np.linalg.norm(ha))
    nb = float(np.linalg.norm(hb))
    if na == 0.0 or nb == 0.0:
        return None
    return float(np.dot(ha, hb) / (na * nb))


def color_affinity(c1: str | None, c2: str | None) -> float:
    """相同为 1；同色系至少 0.58；其余按 RGB 距离衰减。没填颜色时给很低的中性分。"""
    if not c1 or not c2:
        return 0.22
    if c1 == c2:
        return 1.0
    groups_a = LX.COLOR_GROUPS.get(c1, set())
    groups_b = LX.COLOR_GROUPS.get(c2, set())
    share = bool(groups_a & groups_b) or ("灰" in groups_a and c2 == "灰色") or ("灰" in groups_b and c1 == "灰色")
    rgb = max(0.0, 1.0 - LX.color_distance(c1, c2) / 55.0)
    if share:
        return max(rgb, 0.58)
    return rgb


def parse_time(s: str) -> datetime:
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return datetime.now()


def place_tuple(place: str, spot: str = "") -> tuple[str, str, tuple[float, float]]:
    for b, z, xy in LX.PLACES:
        if b == place and (not spot or z == spot):
            return (b, z, xy)
    for b, z, xy in LX.PLACES:
        if b == place:
            return (b, z, xy)
    return (place, spot, (300.0, 300.0))


def place_in_lexicon(place: str, spot: str = "") -> bool:
    for b, z, _xy in LX.PLACES:
        if b == place and (not spot or z == spot):
            return True
    for b, z, _xy in LX.PLACES:
        if b == place:
            return True
    return False


def place_affinity(place1: str, spot1: str, place2: str, spot2: str) -> float:
    """自由填写地点：相同/包含优先；词表内用坐标；否则用文字重合。"""
    def norm(s: str) -> str:
        return "".join(str(s or "").split())

    a = norm(place1)
    b = norm(place2)
    sa = norm(spot1)
    sb = norm(spot2)
    full1 = a + (("" if not sa or sa in a else sa))
    full2 = b + (("" if not sb or sb in b else sb))
    if not full1 or not full2:
        return 0.0
    if full1 == full2:
        return 1.0
    if full1 in full2 or full2 in full1:
        return 0.9
    if place_in_lexicon(place1, spot1) and place_in_lexicon(place2, spot2):
        p1 = place_tuple(place1, spot1)
        p2 = place_tuple(place2, spot2)
        d = LX.place_distance(p1, p2)
        return 1.0 if d <= 1e-6 else max(0.0, 1.0 - d / 700.0)
    return min(1.0, text_overlap(full1, full2) * 1.2)


@dataclass
class Item:
    id: str
    kind: str
    category: str
    category_cn: str
    color: str
    title: str
    desc: str
    detail: str
    place: str
    spot: str
    time: str
    image: str
    status: str = "open"
    img_vec: np.ndarray | None = None
    txt_vec: np.ndarray | None = None
    _bg: set[str] = field(default_factory=set)
    _dbg: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        self._bg = bigrams(self.desc + self.title)
        self._dbg = bigrams(self.detail)

    def to_dict(self) -> dict:
        return {"id": self.id, "kind": self.kind, "category": self.category,
                "category_cn": self.category_cn, "color": self.color, "title": self.title,
                "desc": self.desc, "place": self.place, "spot": self.spot,
                "time": self.time, "image": self.image, "status": self.status}


@dataclass
class Query:
    text: str
    category: str | None = None
    color: str | None = None
    place: str | None = None
    spot: str = ""
    lost_time: str | None = None
    image: str | None = None
    txt_vec: np.ndarray | None = None
    img_vec: np.ndarray | None = None
    _bg: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        self._bg = bigrams(self.text)


class Matcher:
    """匹配引擎：索引 + 特征 + 打分。"""

    def __init__(self, items: Sequence[Item], weights: np.ndarray | None = None,
                 bias: float | None = None) -> None:
        self.items = list(items)
        selected_weights = np.asarray(
            weights if weights is not None else DEFAULT_W, dtype=np.float32
        )
        # Keep existing 10-feature ranker files compatible after adding BGE semantics.
        if selected_weights.size == len(FEATURE_NAMES) - 1:
            selected_weights = np.append(selected_weights, DEFAULT_W[-1])
        if selected_weights.size != len(FEATURE_NAMES):
            selected_weights = DEFAULT_W.copy()
        self.w = selected_weights
        self.b = float(DEFAULT_B if bias is None else bias)
        self.lock = threading.Lock()

    # ------------------------------------------------------------------ 特征
    def pair_features(self, q: Query, it: Item) -> np.ndarray:
        f = np.zeros(len(FEATURE_NAMES), dtype=np.float32)

        f[0] = 1.0 if (known_category(q.category) and it.category == q.category) else 0.0

        f[1] = color_affinity(q.color, it.color)

        if q.place:
            f[2] = place_affinity(q.place, q.spot, it.place, it.spot)

        if q.lost_time:
            # 用绝对时间差。现场填的时刻不一定严格「先丢后捡」，倒序只轻微降权。
            gap_h = abs((parse_time(it.time) - parse_time(q.lost_time)).total_seconds()) / 3600.0
            order = (parse_time(it.time) - parse_time(q.lost_time)).total_seconds() / 3600.0
            base = math.exp(-gap_h / 72.0)
            if order < -6:
                base *= 0.85
            f[3] = float(base)

        clip_img = q.img_vec is not None and it.img_vec is not None
        if clip_img:
            f[4] = vision_cosine_score(float(np.dot(q.img_vec, it.img_vec)))
            # 双方都填了品类且不一致时，不用看图分。避免「银色钥匙 vs 银色眼镜」这类
            # 卡在校准下限附近的跨品类对仍被标成「照片相似」。
            if known_category(q.category) and known_category(it.category) and q.category != it.category:
                f[4] = 0.0
        else:
            hist = image_color_similarity(q.image, it.image)
            # 压到 0.42 以下，避免两张深色图仅靠颜色分布就超过通知线。
            if hist is not None:
                f[4] = hist * 0.42
                if known_category(q.category) and known_category(it.category) and q.category != it.category:
                    f[4] = 0.0
        # Text vectors now come from BGE and must never be compared with the
        # Chinese-CLIP image space. The deployed CLIP package has no text tower.
        if q.txt_vec is not None and it.txt_vec is not None:
            f[10] = text_semantic_score(float(np.dot(q.txt_vec, it.txt_vec)))

        f[7] = text_overlap(q.text, it.desc + it.title)
        f[8] = text_overlap(q.text, it.detail)
        # 两边都有图向量，但看图几乎无贡献、文字/细节也很弱时：下调颜色分。
        # 避免「同色异物」仅靠颜色在有图场景里冲高；真配对通常有高看图分，不受影响。
        if clip_img and f[4] <= 1e-6 and f[8] < 0.08 and f[7] < 0.12:
            f[1] *= 0.4
        return f

    def score(self, F: np.ndarray) -> np.ndarray:
        z = F @ self.w + self.b
        return 1.0 / (1.0 + np.exp(-np.clip(z, -30, 30)))

    # ------------------------------------------------------------------ 检索
    def search(self, q: Query, top_k: int = 8) -> list[dict]:
        if not self.items:
            return []
        F = np.stack([self.pair_features(q, it) for it in self.items])
        s = self.score(F)
        # 品类都写了却对不上时，不让「都是银色 / 颜色分布接近」单独冲过通知线。
        if known_category(q.category):
            for i, it in enumerate(self.items):
                if known_category(it.category) and it.category != q.category:
                    s[i] *= 0.5
        # 同品类（或未填品类）且双方有图：绝对余弦小加成 + 相对第二名的间隔加成；
        # 比池内最佳明显更差的照片降权。用于压「同色同品类假图」并稳住裁剪/模糊查询。
        if q.img_vec is not None:
            pool: list[tuple[int, float]] = []
            for i, it in enumerate(self.items):
                if it.img_vec is None:
                    continue
                if known_category(q.category) and known_category(it.category) and q.category != it.category:
                    continue
                pool.append((i, float(np.dot(q.img_vec, it.img_vec))))
            best_cos = max((c for _, c in pool), default=None)
            leader = max(pool, key=lambda entry: entry[1])[0] if pool else None
            runner_up = max((c for i, c in pool if i != leader), default=VISION_COS_FLOOR)
            for i, cos in pool:
                second = runner_up if i == leader else best_cos
                abs_b = 0.02 * max(0.0, (cos - VISION_COS_FLOOR) / VISION_COS_SPAN)
                rel_b = 0.04 * max(0.0, cos - second)
                s[i] = min(1.0, float(s[i]) + abs_b + rel_b)
                if best_cos is not None and (best_cos - cos) >= 0.08:
                    s[i] = float(s[i]) * 0.90
        order = np.argsort(-s)[:top_k]
        out = []
        for i in order:
            it = self.items[i]
            contrib = F[i] * self.w
            pos = np.clip(contrib, 0, None)
            tot = float(pos.sum()) or 1.0
            reasons = []
            for j in np.argsort(-pos)[:4]:
                if pos[j] <= 1e-6:
                    continue
                name = FEATURE_NAMES[j]
                label = FEATURE_CN[name]
                value = float(F[i][j])
                if name == "s_color" and value >= 0.95:
                    label = "颜色相同"
                elif name == "s_color":
                    label = "颜色接近"
                elif name == "s_img" and not (q.img_vec is not None and it.img_vec is not None):
                    label = "图片颜色接近"
                reasons.append({
                    "name": name,
                    "label": label,
                    "value": round(value, 3),
                    "contrib": round(float(pos[j] / tot), 3),
                })
            out.append({"item": it.to_dict(), "score": round(float(s[i]), 4),
                        "reasons": reasons,
                        "feature": {n: round(float(v), 4) for n, v in zip(FEATURE_NAMES, F[i])}})
        return out

    def search_batch(self, queries: Sequence[Query]) -> np.ndarray:
        """返回 (Q, N) 的得分矩阵。"""
        outs = []
        for q in queries:
            F = np.stack([self.pair_features(q, it) for it in self.items])
            outs.append(self.score(F))
        return np.stack(outs) if outs else np.zeros((0, len(self.items)), dtype=np.float32)


# ---------------------------------------------------------------- 持久化加载
def load_items(path: str | None = None) -> list[Item]:
    path = path or os.path.join(ROOT, "data", "items.json")
    raw = json.load(open(path, encoding="utf-8"))
    # 忽略未知字段，避免演示/业务 JSON 多出联系方式等键时崩溃
    allowed = set(Item.__dataclass_fields__.keys()) - {"_bg", "_dbg"}
    items: list[Item] = []
    for r in raw:
        if not isinstance(r, dict):
            continue
        kwargs = {k: v for k, v in r.items() if k in allowed}
        for vec_key in ("img_vec", "txt_vec"):
            v = kwargs.get(vec_key)
            if v is None:
                continue
            if not isinstance(v, np.ndarray):
                try:
                    kwargs[vec_key] = np.asarray(v, dtype=np.float32)
                except Exception:
                    kwargs.pop(vec_key, None)
        try:
            items.append(Item(**kwargs))
        except TypeError:
            continue
    return items


def load_weights(path: str | None = None) -> tuple[np.ndarray | None, float | None]:
    path = path or os.path.join(ROOT, "data", "ranker.json")
    if not os.path.exists(path):
        return None, None
    d = json.load(open(path, encoding="utf-8"))
    return np.array(d["weights"], dtype=np.float32), float(d["bias"])

