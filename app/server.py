# -*- coding: utf-8 -*-
"""拾星 LostLink · 本地 Web 服务

发布、匹配、通知、认领的完整闭环。Chinese-CLIP 可用时附加图文向量，
不可用时自动降级为结构化 + 关键词匹配。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.core import lexicon as LX
from app.core.matcher import FEATURE_CN, Item, Matcher, Query, bigrams, jaccard, load_items

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
RAW_DIR = DATA_DIR / "raw"
UPLOAD_DIR = DATA_DIR / "uploads"
STATE_PATH = DATA_DIR / "app_state.json"
STATIC_DIR = ROOT / "app" / "web" / "static"

MATCH_THRESHOLD = 0.55
PUBLIC_FIELDS = (
    "id", "kind", "category", "category_cn", "color", "title", "desc",
    "place", "spot", "time", "image", "status", "display_name",
    "created_at",
)

_lock = threading.RLock()
_state: dict[str, Any] = {"items": [], "notifications": [], "claims": [], "matches": []}
_clip_ready = False
_clip_encoder = None
_clip_note = "尚未探测"
_clip_lock = threading.Lock()


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def new_id(prefix: str = "it") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


def resolve_seed_items_path() -> Path:
    local = DATA_DIR / "items.local.json"
    if local.exists():
        return local
    env = os.environ.get("LOSTLINK_DATA", "").strip()
    if env:
        p = Path(env)
        for cand in (p, p / "items.json", p / "data" / "items.json"):
            if cand.is_file():
                return cand
    desktop = Path(r"C:\Users\14501\Desktop\星河计划2026_拾星") / "data" / "items.json"
    if desktop.exists():
        return desktop
    return DATA_DIR / "items.json"


def seed_data_root(seed_path: Path) -> Path:
    """items.json 所在目录的上一级，通常是项目根或桌面项目根。"""
    if seed_path.parent.name == "data":
        return seed_path.parent.parent
    return seed_path.parent


def resolve_image_file(image_field: str | None) -> Path | None:
    if not image_field:
        return None
    raw = str(image_field).replace("\\", "/").lstrip("/")
    if raw.startswith("media/"):
        raw = raw[len("media/"):]
        if raw.startswith("raw/"):
            raw = "data/" + raw
        elif raw.startswith("uploads/"):
            raw = "data/" + raw
    candidates = [
        Path(image_field),
        ROOT / raw,
        ROOT / "data" / "raw" / Path(raw).name,
        ROOT / "data" / "uploads" / Path(raw).name,
    ]
    seed = resolve_seed_items_path()
    candidates.append(seed_data_root(seed) / raw)
    for c in candidates:
        try:
            c = c.resolve()
        except Exception:
            continue
        if c.is_file():
            return c
    return None


def public_image_url(image_field: str | None) -> str | None:
    path = resolve_image_file(image_field)
    if not path:
        return None
    try:
        rel = path.resolve().relative_to((ROOT / "data").resolve())
        return "/media/" + str(rel).replace("\\", "/")
    except ValueError:
        return f"/media/raw/{path.name}"


def public_item(rec: dict, *, reveal_contact: bool = False) -> dict:
    out = {k: rec.get(k) for k in PUBLIC_FIELDS if k in rec}
    out["image"] = public_image_url(rec.get("image"))
    out["has_image"] = bool(out["image"])
    if reveal_contact:
        out["contact"] = rec.get("contact") or ""
        out["contact_revealed"] = True
    else:
        out["contact_revealed"] = False
        out["has_contact"] = bool(rec.get("contact"))
    return out


def load_state() -> dict[str, Any]:
    if STATE_PATH.exists():
        with open(STATE_PATH, encoding="utf-8") as f:
            data = json.load(f)
        data.setdefault("items", [])
        data.setdefault("notifications", [])
        data.setdefault("claims", [])
        data.setdefault("matches", [])
        return data
    seed_path = resolve_seed_items_path()
    items: list[dict] = []
    if seed_path.exists():
        try:
            # 先走 matcher.load_items 校验核心字段，再合并原始额外字段
            loaded = {it.id: it for it in load_items(str(seed_path))}
            raw = json.loads(seed_path.read_text(encoding="utf-8"))
            for rec in raw:
                if not isinstance(rec, dict) or rec.get("id") not in loaded:
                    continue
                rec = dict(rec)
                rec.setdefault("status", "open")
                rec.setdefault("display_name", "一位同学")
                rec.setdefault("created_at", rec.get("time") or now_str())
                rec.setdefault("synthetic", True)
                items.append(rec)
        except Exception:
            raw = json.loads(seed_path.read_text(encoding="utf-8"))
            items = [r for r in raw if isinstance(r, dict) and r.get("id")]
    return {"items": items, "notifications": [], "claims": [], "matches": []}


def save_state() -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(_state, f, ensure_ascii=False, indent=2)
    tmp.replace(STATE_PATH)


def get_item(item_id: str) -> dict | None:
    for it in _state["items"]:
        if it.get("id") == item_id:
            return it
    return None


def as_vec(value) -> np.ndarray | None:
    if value is None:
        return None
    if isinstance(value, np.ndarray):
        return value.astype(np.float32)
    try:
        arr = np.asarray(value, dtype=np.float32)
    except Exception:
        return None
    if arr.ndim != 1 or arr.size == 0:
        return None
    return arr


def to_engine_item(rec: dict) -> Item:
    kwargs = dict(
        id=str(rec.get("id") or new_id()),
        kind=str(rec.get("kind") or "found"),
        category=str(rec.get("category") or ""),
        category_cn=str(rec.get("category_cn") or rec.get("category") or ""),
        color=str(rec.get("color") or ""),
        title=str(rec.get("title") or ""),
        desc=str(rec.get("desc") or ""),
        detail=str(rec.get("detail") or ""),
        place=str(rec.get("place") or ""),
        spot=str(rec.get("spot") or ""),
        time=str(rec.get("time") or now_str()),
        image=str(rec.get("image") or ""),
        status=str(rec.get("status") or "open"),
        img_vec=as_vec(rec.get("img_vec")),
        txt_vec=as_vec(rec.get("txt_vec")),
    )
    return Item(**kwargs)


def encode_record(rec: dict) -> None:
    enc = _clip_encoder
    if not _clip_ready or enc is None:
        return
    text = " ".join(
        str(x) for x in (
            rec.get("title") or "",
            rec.get("category_cn") or "",
            rec.get("color") or "",
            rec.get("desc") or "",
            rec.get("place") or "",
            rec.get("spot") or "",
        ) if x
    ).strip()
    try:
        if text:
            rec["txt_vec"] = enc.encode_texts([text])[0].tolist()
        img_path = resolve_image_file(rec.get("image"))
        if img_path:
            rec["img_vec"] = enc.encode_images([str(img_path)])[0].tolist()
    except Exception:
        # 编码失败不影响结构化匹配
        pass


def probe_clip() -> tuple[bool, Any, str]:
    try:
        import torch  # noqa: F401
        from transformers import ChineseCLIPModel  # noqa: F401
    except Exception as exc:
        return False, None, f"未安装 torch/transformers，使用快速匹配（{exc.__class__.__name__}）"
    try:
        from app.core.encoder import ClipEncoder
        enc = ClipEncoder.get()
        return True, enc, "已加载 Chinese-CLIP，启用图文语义匹配"
    except Exception as exc:
        return False, None, f"Chinese-CLIP 未能加载，已降级为快速匹配（{exc.__class__.__name__}: {exc}）"


def maybe_load_clip() -> None:
    global _clip_ready, _clip_encoder, _clip_note
    with _clip_lock:
        if _clip_note != "尚未探测" and _clip_encoder is not None:
            return
        ready, enc, note = probe_clip()
        _clip_ready, _clip_encoder, _clip_note = ready, enc, note
        if ready:
            with _lock:
                for rec in _state["items"]:
                    if rec.get("txt_vec") is None or rec.get("img_vec") is None:
                        encode_record(rec)
                save_state()


def opposite_kind(kind: str) -> str:
    return "found" if kind == "lost" else "lost"


def search_for(rec: dict, top_k: int = 8) -> list[dict]:
    kind = rec.get("kind") or "lost"
    pool = [
        to_engine_item(it)
        for it in _state["items"]
        if it.get("id") != rec.get("id")
        and it.get("kind") == opposite_kind(kind)
        and it.get("status") != "claimed"
    ]
    matcher = Matcher(pool)
    text = " ".join(
        str(x) for x in (rec.get("title") or "", rec.get("desc") or "", rec.get("detail") or "")
        if x
    )
    q = Query(
        text=text or (rec.get("category_cn") or ""),
        category=rec.get("category") or None,
        color=rec.get("color") or None,
        place=rec.get("place") or None,
        spot=rec.get("spot") or "",
        lost_time=rec.get("time") or None,
        image=rec.get("image") or None,
        txt_vec=as_vec(rec.get("txt_vec")),
        img_vec=as_vec(rec.get("img_vec")),
    )
    results = matcher.search(q, top_k=top_k)
    enriched = []
    for row in results:
        src = get_item(row["item"]["id"])
        item_pub = public_item(src) if src else row["item"]
        enriched.append({
            "item": item_pub,
            "score": row["score"],
            "reasons": row["reasons"],
            "feature": row.get("feature") or {},
        })
    return enriched


def add_notification(*, item_id: str, match_item_id: str, score: float,
                     reasons: list, title: str, body: str) -> dict:
    note = {
        "id": new_id("nt"),
        "item_id": item_id,
        "match_item_id": match_item_id,
        "kind": "match",
        "title": title,
        "body": body,
        "score": score,
        "reasons": reasons,
        "read": False,
        "created_at": now_str(),
    }
    _state["notifications"].insert(0, note)
    return note


def record_match_and_notify(src: dict, matches: list[dict]) -> list[dict]:
    """只把最高的一条、且过线的匹配写进消息，避免大厅里旧启事把收件箱刷满。"""
    notes = []
    best = None
    for row in matches:
        if float(row.get("score") or 0) < MATCH_THRESHOLD:
            continue
        if best is None or float(row["score"]) > float(best["score"]):
            best = row
    rows = [best] if best else []
    for row in rows:
        other = get_item(row["item"]["id"])
        if not other:
            continue
        pair = {
            "id": new_id("mx"),
            "query_item_id": src["id"],
            "match_item_id": other["id"],
            "score": row["score"],
            "reasons": row["reasons"],
            "created_at": now_str(),
        }
        _state["matches"].append(pair)
        if src.get("status") == "open":
            src["status"] = "matched"
        if other.get("status") == "open":
            other["status"] = "matched"
        src_label = f"{src.get('color') or ''}{src.get('category_cn') or '物品'}"
        other_label = f"{other.get('color') or ''}{other.get('category_cn') or '物品'}"
        score_pct = f"{int(round(float(row['score']) * 100))}%"
        tone = "高度接近" if float(row["score"]) >= 0.8 else "有些接近"
        n1 = add_notification(
            item_id=src["id"], match_item_id=other["id"], score=row["score"],
            reasons=row["reasons"],
            title=f"你的{src_label}匹配到了{other_label}",
            body=f"对方是「{other.get('title') or other_label}」，匹配度 {score_pct}，{tone}。打开后可以核对并申请认领。",
        )
        n2 = add_notification(
            item_id=other["id"], match_item_id=src["id"], score=row["score"],
            reasons=row["reasons"],
            title=f"你的{other_label}匹配到了{src_label}",
            body=f"新启事是「{src.get('title') or src_label}」，匹配度 {score_pct}，{tone}。打开后可以核对并申请认领。",
        )
        notes.extend([n1, n2])
    return notes


def category_cn(key: str) -> str:
    if key in LX.CATEGORIES:
        return LX.CATEGORIES[key][0]
    return key


def valid_place(place: str, spot: str) -> bool:
    for b, z, _ in LX.PLACES:
        if b == place and (not spot or z == spot):
            return True
    return False


def claim_question_for(item_id: str) -> str:
    qs = LX.CLAIM_QUESTIONS
    acc = 0
    for ch in item_id:
        acc = (acc * 33 + ord(ch)) & 0xFFFF
    return qs[acc % len(qs)]


_CLAIM_STOP = set("的了在是有和与或及就都也吧吗呢啊我它上下着过一不很还")


def claim_score(answer: str, detail: str) -> float:
    """回答要碰到登记过的细节。空话、纯猜测给低分，不放行联系方式。"""
    a = (answer or "").strip()
    d = (detail or "").strip()
    if len(a) < 2 or not d:
        return 0.0
    folded = re.sub(r"\s+", "", a)
    if folded in {"不知道", "不知道啊", "随便", "随便猜", "不知道啊随便猜的", "没有", "不记得", "忘了", "不清楚"}:
        return 0.0
    aw = {ch for ch in a if "\u4e00" <= ch <= "\u9fff" and ch not in _CLAIM_STOP}
    dw = {ch for ch in d if "\u4e00" <= ch <= "\u9fff" and ch not in _CLAIM_STOP}
    char_score = (len(aw & dw) / len(aw | dw)) if aw and dw else 0.0
    gram = jaccard(bigrams(a), bigrams(d))
    # 回答里的二字片段有没有出现在细节里（「木质」「贴纸」这类）
    hits = 0
    grams = bigrams(a)
    detail_compact = re.sub(r"\s+", "", d)
    for gram2 in grams:
        if len(gram2) >= 2 and gram2 in detail_compact and not set(gram2) <= _CLAIM_STOP:
            hits += 1
    frag = min(1.0, hits / 3.0) if hits else 0.0
    if hits == 0 and char_score < 0.2:
        return float(min(char_score, 0.12))
    return float(max(gram, char_score, 0.45 + 0.18 * hits if hits else 0.0, frag))


# ---------------------------------------------------------------- FastAPI
app = FastAPI(title="拾星 LostLink", version="1.0.0", docs_url=None, redoc_url=None)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def bootstrap_seed_matches() -> None:
    """首次导入种子时先匹配一遍，但把这些通知标成已读，之后的新消息才会单独亮出来。"""
    if _state["notifications"] or _state["matches"]:
        return
    lost_items = [it for it in list(_state["items"]) if it.get("kind") == "lost" and it.get("status") != "claimed"]
    for rec in lost_items:
        matches = search_for(rec, top_k=5)
        record_match_and_notify(rec, matches)
    for note in _state["notifications"]:
        note["read"] = True


@app.on_event("startup")
def on_startup() -> None:
    global _state
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    fresh = not STATE_PATH.exists()
    with _lock:
        _state = load_state()
        if fresh:
            bootstrap_seed_matches()
        save_state()
    # CLIP 探测放后台，避免无权重时阻塞启动
    threading.Thread(target=maybe_load_clip, daemon=True).start()


@app.get("/api/health")
def api_health() -> dict:
    mode = "图文语义匹配" if _clip_ready else "快速匹配（未加载 CLIP）"
    with _lock:
        n = len(_state["items"])
    return {
        "ok": True,
        "name": "拾星 LostLink",
        "clip_ready": _clip_ready,
        "mode": mode,
        "mode_key": "clip" if _clip_ready else "fast",
        "note": _clip_note,
        "item_count": n,
        "threshold": MATCH_THRESHOLD,
        "time": now_str(),
    }


@app.get("/api/meta")
def api_meta() -> dict:
    places: dict[str, list[str]] = {}
    for b, z, _ in LX.PLACES:
        places.setdefault(b, []).append(z)
    categories = [
        {"key": k, "name": v[0], "aliases": v[1]}
        for k, v in LX.CATEGORIES.items()
    ]
    return {
        "categories": categories,
        "colors": list(LX.COLOR_RGB.keys()),
        "places": [{"building": b, "spots": spots} for b, spots in places.items()],
        "claim_questions": list(LX.CLAIM_QUESTIONS),
        "threshold": MATCH_THRESHOLD,
        "feature_labels": FEATURE_CN,
    }


def _filter_items(kind: str | None, category: str | None,
                  status: str | None, q: str | None) -> list[dict]:
    items = list(_state["items"])
    if kind in ("lost", "found"):
        items = [it for it in items if it.get("kind") == kind]
    if category:
        items = [it for it in items if it.get("category") == category]
    if status:
        items = [it for it in items if it.get("status") == status]
    if q:
        needle = q.strip().lower()
        def hit(it: dict) -> bool:
            blob = " ".join(str(it.get(k) or "") for k in
                            ("title", "desc", "place", "spot", "color", "category_cn", "display_name"))
            return needle in blob.lower() or needle in blob
        items = [it for it in items if hit(it)]

    def sort_key(it: dict):
        return it.get("created_at") or it.get("time") or ""

    items.sort(key=sort_key, reverse=True)
    return items


@app.get("/api/items")
def api_list_items(kind: str | None = None, category: str | None = None,
                   status: str | None = None, q: str | None = None) -> dict:
    with _lock:
        items = _filter_items(kind, category, status, q)
        return {"items": [public_item(it) for it in items], "total": len(items)}


@app.get("/api/items/{item_id}")
def api_item_detail(item_id: str, claim_id: str | None = None) -> dict:
    with _lock:
        rec = get_item(item_id)
        if not rec:
            raise HTTPException(404, "没有找到这件物品")
        reveal = False
        if claim_id:
            for c in _state["claims"]:
                if c.get("id") == claim_id and c.get("item_id") == item_id and c.get("status") == "approved":
                    reveal = True
                    break
        body = public_item(rec, reveal_contact=reveal)
        body["claim_question"] = claim_question_for(item_id)
        return {"item": body}


@app.get("/api/items/{item_id}/matches")
def api_item_matches(item_id: str, top_k: int = 8) -> dict:
    with _lock:
        rec = get_item(item_id)
        if not rec:
            raise HTTPException(404, "没有找到这件物品")
        matches = search_for(rec, top_k=max(1, min(top_k, 20)))
        return {"item": public_item(rec), "matches": matches}


def _save_upload(upload: UploadFile, item_id: str) -> str:
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    suffix = Path(upload.filename or "").suffix.lower()
    if suffix not in {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}:
        suffix = ".jpg"
    name = f"{item_id}{suffix}"
    dest = UPLOAD_DIR / name
    with open(dest, "wb") as f:
        shutil.copyfileobj(upload.file, f)
    # 统一转成 JPEG，便于展示
    if suffix != ".jpg":
        try:
            from PIL import Image
            im = Image.open(dest).convert("RGB")
            jpg = UPLOAD_DIR / f"{item_id}.jpg"
            im.save(jpg, "JPEG", quality=90)
            if dest != jpg:
                dest.unlink(missing_ok=True)
            dest = jpg
        except Exception:
            pass
    return f"data/uploads/{dest.name}"


@app.post("/api/items")
async def api_publish(
    kind: str = Form(...),
    category: str = Form(...),
    color: str = Form(""),
    title: str = Form(""),
    desc: str = Form(""),
    detail: str = Form(""),
    place: str = Form(""),
    spot: str = Form(""),
    time: str = Form(""),
    display_name: str = Form(""),
    contact: str = Form(""),
    image: UploadFile | None = File(None),
) -> dict:
    if kind not in ("lost", "found"):
        raise HTTPException(400, "kind 只能是 lost 或 found")
    if category not in LX.CATEGORIES:
        raise HTTPException(400, "请选择词表中的物品品类")
    if color and color not in LX.COLOR_RGB:
        raise HTTPException(400, "请选择词表中的颜色")
    if place and not valid_place(place, spot):
        raise HTTPException(400, "请选择校园词表中的地点")
    item_id = new_id("it")
    image_field = ""
    if image is not None and image.filename:
        image_field = _save_upload(image, item_id)
    rec = {
        "id": item_id,
        "kind": kind,
        "category": category,
        "category_cn": category_cn(category),
        "color": color,
        "title": (title or "").strip() or (
            f"{'寻' if kind == 'lost' else '捡到'}{color}{category_cn(category)}"
        ),
        "desc": (desc or "").strip(),
        "detail": (detail or "").strip(),
        "place": place,
        "spot": spot,
        "time": (time or "").strip() or now_str(),
        "image": image_field,
        "status": "open",
        "display_name": (display_name or "").strip() or "一位同学",
        "contact": (contact or "").strip(),
        "created_at": now_str(),
        "synthetic": False,
    }
    with _lock:
        encode_record(rec)
        _state["items"].insert(0, rec)
        matches = search_for(rec, top_k=8)
        notes = record_match_and_notify(rec, matches)
        save_state()
        return {
            "item": public_item(rec),
            "matches": matches,
            "notifications": [
                {k: n[k] for k in n if k != "raw"} for n in notes if n["item_id"] == rec["id"]
            ],
            "threshold": MATCH_THRESHOLD,
        }


@app.get("/api/notifications")
def api_notifications() -> dict:
    with _lock:
        unread = sum(1 for n in _state["notifications"] if not n.get("read"))
        return {"notifications": list(_state["notifications"]), "unread": unread}


@app.post("/api/notifications/{note_id}/read")
def api_read_notification(note_id: str) -> dict:
    with _lock:
        for n in _state["notifications"]:
            if n.get("id") == note_id:
                n["read"] = True
                save_state()
                return {"ok": True, "notification": n}
        raise HTTPException(404, "没有这条通知")


@app.post("/api/notifications/read-all")
def api_read_all() -> dict:
    with _lock:
        for n in _state["notifications"]:
            n["read"] = True
        save_state()
        return {"ok": True}


@app.post("/api/items/{item_id}/claim")
def api_claim(item_id: str, payload: dict) -> dict:
    name = str((payload or {}).get("name") or "").strip() or "一位同学"
    answer = str((payload or {}).get("answer") or "").strip()
    if not answer:
        raise HTTPException(400, "请先填写核验回答")
    with _lock:
        rec = get_item(item_id)
        if not rec:
            raise HTTPException(404, "没有找到这件物品")
        if rec.get("status") == "claimed":
            raise HTTPException(400, "这件物品已经完成认领")
        score = claim_score(answer, rec.get("detail") or "")
        approved = score >= 0.22
        claim = {
            "id": new_id("cl"),
            "item_id": item_id,
            "claimer_name": name,
            "answer": answer,
            "score": round(score, 4),
            "status": "approved" if approved else "rejected",
            "created_at": now_str(),
        }
        _state["claims"].insert(0, claim)
        result = {
            "claim_id": claim["id"],
            "approved": approved,
            "score": claim["score"],
            "question": claim_question_for(item_id),
        }
        if approved:
            rec["status"] = "claimed"
            add_notification(
                item_id=item_id, match_item_id=item_id, score=1.0, reasons=[],
                title=f"「{rec.get('color') or ''}{rec.get('category_cn') or '物品'}」已完成认领核验",
                body=f"{name} 通过了认领核验，联系方式已向对方展示。请双方自行约定交还方式。",
            )
            result["item"] = public_item(rec, reveal_contact=True)
            result["message"] = "核验通过。下面是发布者留下的联系方式，请礼貌联系并约定交还。"
        else:
            save_state()
            result["item"] = public_item(rec)
            result["message"] = "回答和物品细节还不够接近。再想想只有失主才知道的标记、贴纸、挂件或刻字，然后重新提交。"
            return result
        save_state()
        return result


@app.get("/media/{path:path}")
def media(path: str):
    # 只允许 data/raw 与 data/uploads 下的文件
    safe = Path(path.replace("\\", "/"))
    if ".." in safe.parts:
        raise HTTPException(404, "not found")
    candidate = (DATA_DIR / safe).resolve()
    data_root = DATA_DIR.resolve()
    try:
        candidate.relative_to(data_root)
    except ValueError:
        raise HTTPException(404, "not found")
    if not candidate.is_file():
        raise HTTPException(404, "not found")
    allowed_roots = {RAW_DIR.resolve(), UPLOAD_DIR.resolve()}
    if candidate.parent.resolve() not in allowed_roots:
        raise HTTPException(404, "not found")
    return FileResponse(candidate)


@app.get("/")
def index_page():
    return FileResponse(STATIC_DIR / "index.html")


if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/favicon.ico")
def favicon():
    icon = STATIC_DIR / "favicon.svg"
    if icon.exists():
        return FileResponse(icon, media_type="image/svg+xml")
    raise HTTPException(404, "no favicon")


@app.exception_handler(Exception)
async def _unhandled(_, exc: Exception):
    if isinstance(exc, HTTPException):
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
    return JSONResponse({"detail": f"服务出现问题：{exc}"}, status_code=500)
