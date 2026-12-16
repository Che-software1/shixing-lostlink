"""拾星共享服务。所有人的启事进同一套 Postgres，手机网站和 APK 都连这里。"""
from __future__ import annotations

import hashlib
import base64
import json
import mimetypes
import os
import re
import secrets
import shutil
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core import lexicon as LX
from app.core.encoder import VISION_EMBED_VERSION, as_vec, vec_to_text
from app.core.matcher import Item as EngineItem, Matcher, Query, text_semantic_score
from app.core.text_encoder import MODEL_ID as TEXT_MODEL_ID, TEXT_EMBED_VERSION, BgeTextEncoder
from backend.db import Claim, Item, Notification, QqReveal, SessionLocal, SessionToken, User, init_db

DATA_DIR = Path(os.environ.get("DATA_DIR", ROOT / "data"))
UPLOAD_DIR = DATA_DIR / "uploads"
RAW_DIR = DATA_DIR / "raw"
BUNDLED_RAW = ROOT / "data" / "raw"
WEB_DIR = ROOT / "web"
MATCH_THRESHOLD = 0.55
HIDDEN_STATUS = "hidden"
QQ_REVEAL_LIMIT = 3
QQ_REVEAL_WINDOW = timedelta(hours=1)

_vision_ready = False
_vision_encoder = None
_vision_note = "图像模型尚未加载，当前使用文字和结构化匹配"
_vision_lock = threading.Lock()
_text_ready = False
_text_encoder = None
_text_note = "本地中文语义模型尚未加载"
_text_lock = threading.Lock()

app = FastAPI(title="拾星 LostLink", version="2.0.0", docs_url=None, redoc_url=None)


def db_session():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def new_id(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(5)}"


def hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 120_000).hex()
    return f"{salt}${digest}"


def check_password(password: str, stored: str) -> bool:
    try:
        salt, digest = stored.split("$", 1)
    except ValueError:
        return False
    check = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 120_000).hex()
    return secrets.compare_digest(check, digest)


NEW_PASSWORD_HINT = "密码至少 8 位，并且要同时包含字母和数字"


def new_password_ok(password: str) -> bool:
    """新设密码须至少 8 位，且同时包含字母和数字。登录不套用此规则。"""
    if len(password) < 8:
        return False
    return bool(re.search(r"[A-Za-z]", password) and re.search(r"[0-9]", password))


def current_user(authorization: str | None = Header(default=None), db: Session = Depends(db_session)) -> User:
    token = ""
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization.split(" ", 1)[1].strip()
    if not token:
        raise HTTPException(401, "请先登录")
    row = db.query(SessionToken).filter(SessionToken.token == token).one_or_none()
    if row is None:
        raise HTTPException(401, "登录已失效，请重新登录")
    return row.user


def require_admin(user: User = Depends(current_user)) -> User:
    if not bool(getattr(user, "is_admin", False)):
        raise HTTPException(403, "只有团队账号可以查看这份数据")
    return user


def optional_user(authorization: str | None = Header(default=None), db: Session = Depends(db_session)) -> User | None:
    try:
        return current_user(authorization, db)
    except HTTPException:
        return None


def issue_token(db: Session, user: User) -> str:
    token = secrets.token_urlsafe(24)
    db.add(SessionToken(token=token, user_id=user.id))
    db.commit()
    return token


def profile_complete(user: User) -> bool:
    return bool((user.student_id or "").strip() and (user.phone or "").strip() and (user.qq or "").strip())


def user_public(user: User) -> dict:
    return {
        "id": user.id,
        "nickname": user.nickname,
        "has_contact": bool(user.contact),
        "is_admin": bool(getattr(user, "is_admin", False)),
        "profile_complete": profile_complete(user),
    }


def require_profile(user: User) -> None:
    if profile_complete(user):
        return
    raise HTTPException(403, "请先补全学号、手机号和 QQ 号，再发布启事")


def image_url(path: str | None) -> str:
    if not path:
        return ""
    name = Path(path).name
    if "raw" in path.replace("\\", "/"):
        return f"/media/raw/{name}"
    return f"/media/uploads/{name}"


def parties_of(db: Session, item: Item) -> set[str]:
    """认领通过后，只有启事主人和认领人能看联系方式。"""
    ids = {item.owner_id}
    approved = (
        db.query(Claim)
        .filter(Claim.item_id == item.id, Claim.status == "approved")
        .all()
    )
    for claim in approved:
        ids.add(claim.claimer_id)
    return ids


def revealed_contact(db: Session, item: Item, viewer: User | None) -> tuple[bool, str]:
    """主人始终能看到自己留下的联系方式。认领通过后，双方只能看到对方的。其他人看不到。"""
    if viewer is None:
        return False, ""
    if viewer.id == item.owner_id:
        claim = (
            db.query(Claim)
            .filter(Claim.item_id == item.id, Claim.status == "approved")
            .order_by(Claim.created_at.desc())
            .first()
        )
        if claim is None:
            return bool(item.contact), item.contact or ""
        other = db.get(User, claim.claimer_id)
        text = (other.contact if other else "") or ""
        return bool(text), text
    approved = (
        db.query(Claim)
        .filter(Claim.item_id == item.id, Claim.claimer_id == viewer.id, Claim.status == "approved")
        .first()
    )
    if approved is None:
        return False, ""
    return bool(item.contact), item.contact or ""



def resolve_place(kind: str, place: str, place_text: str, spot: str) -> tuple[str, str]:
    """捡到必须有地点；丢失的地点选填。选「其他」时要写具体地点。"""
    place = (place or "").strip()
    place_text = (place_text or "").strip()
    spot = (spot or "").strip()
    if place and place not in LX.CAMPUS_PLACES:
        raise HTTPException(400, "请选择列表里的地点")
    if place == "其他":
        if not place_text:
            raise HTTPException(400, "选择「其他」时请填写具体地点")
        if len(place_text) > 40:
            raise HTTPException(400, "地点请写短一些")
        merged = " ".join(part for part in (place_text, spot) if part)
        if len(merged) > 80:
            raise HTTPException(400, "具体位置请写短一些，80 字以内")
        return "其他", merged
    if len(spot) > 80:
        raise HTTPException(400, "具体位置请写短一些，80 字以内")
    if kind == "found" and not place:
        raise HTTPException(400, "捡到的东西请填写地点")
    return place, spot


def resolve_category(category: str, custom: str) -> tuple[str, str]:
    category = (category or "").strip()
    custom = (custom or "").strip()
    if category not in LX.PUBLISHABLE_CATEGORIES:
        raise HTTPException(400, "请选择物品类别")
    if category == "other":
        if len(custom) > 20:
            raise HTTPException(400, "具体物品请写在 20 字以内")
        return category, custom or "其他"
    return category, LX.PUBLISHABLE_CATEGORIES[category][2]


def resolve_when(when_label: str, time_text: str) -> tuple[str, str]:
    label = (when_label or "").strip()
    if label and label not in LX.WHEN_LABELS:
        raise HTTPException(400, "时间请选择近 1 天、近 3 天、近 7 天或近 30 天")
    explicit = (time_text or "").strip()
    if explicit:
        return explicit[:32], label
    if label:
        offset = {"近1天": 0, "近3天": 1, "近7天": 3, "近30天": 10}[label]
        moment = datetime.now() - timedelta(days=offset)
        return moment.strftime("%Y-%m-%d %H:%M"), label
    return now_str(), ""


def normalize_verify_question(kind: str, question: str) -> str:
    question = (question or "").strip()
    if kind != "found" or not question:
        return ""
    if len(question) > 120:
        raise HTTPException(400, "问题请写短一些，120 字以内")
    return question


def claim_public(claim: Claim | None, db: Session | None = None) -> dict | None:
    if claim is None:
        return None
    name = ""
    if db is not None and claim.claimer_id:
        user = db.get(User, claim.claimer_id)
        name = user.nickname if user else ""
    return {
        "id": claim.id,
        "item_id": claim.item_id,
        "match_item_id": claim.match_item_id or "",
        "answer": claim.answer or "",
        "status": claim.status,
        "claimer_name": name,
        "created_at": claim.created_at.strftime("%Y-%m-%d %H:%M") if claim.created_at else "",
    }


def matched_lost_for_found(db: Session, user: User | None, found: Item) -> Item | None:
    """匹配成功后，寻物主人才能看到招领上的核验问题。"""
    if user is None or found is None or found.kind != "found":
        return None
    notes = (
        db.query(Notification)
        .filter(
            Notification.user_id == user.id,
            Notification.match_item_id == found.id,
            Notification.item_id != found.id,
        )
        .order_by(Notification.created_at.desc())
        .all()
    )
    for note in notes:
        own = db.get(Item, note.item_id)
        if own is None or own.owner_id != user.id or own.kind != "lost":
            continue
        if own.synthetic or own.demo or own.status == HIDDEN_STATUS:
            continue
        return own
    return None


def status_label(status: str) -> str:
    if status == "claimed":
        return "已认领"
    if status == "matched":
        return "待确认"
    return "待认领"


def public_item(db: Session, item: Item, viewer: User | None) -> dict:
    revealed, contact = revealed_contact(db, item, viewer)
    image = image_url(item.image)
    if item.status == "claimed" and can_view_item(db, item, viewer):
        photo_path = uploaded_photo_path(item.image)
        if photo_path is not None and photo_path.is_file():
            mime = mimetypes.guess_type(photo_path.name)[0] or "application/octet-stream"
            encoded = base64.b64encode(photo_path.read_bytes()).decode("ascii")
            image = f"data:{mime};base64,{encoded}"
        elif photo_path is not None:
            image = ""
    return {
        "id": item.id,
        "kind": item.kind,
        "category": item.category,
        "category_cn": item.category_cn,
        "group_name": LX.category_group_name(item.category),
        "color": item.color,
        "title": item.title,
        "desc": item.desc,
        "place": item.place,
        "spot": item.spot,
        "time": item.time,
        "when_label": getattr(item, "when_label", "") or "",
        "image": image,
        "status": item.status,
        "status_label": status_label(item.status),
        "display_name": item.display_name or (item.owner.nickname if item.owner else ""),
        "mine": bool(viewer and viewer.id == item.owner_id),
        "contact_locked": not revealed,
        "contact": contact if revealed else "",
        "has_contact": bool(item.contact),
        "created_at": item.created_at.strftime("%Y-%m-%d %H:%M") if item.created_at else item.time,
    }


def to_engine(item: Item) -> EngineItem:
    return EngineItem(
        id=item.id,
        kind=item.kind,
        category=item.category,
        category_cn=item.category_cn or "",
        color=item.color or "",
        title=item.title or "",
        desc=item.desc or "",
        detail=item.detail or "",
        place=item.place or "",
        spot=item.spot or "",
        time=item.time or now_str(),
        image=item.image or "",
        status=item.status or "open",
        img_vec=as_vec(getattr(item, "img_vec", None)),
        txt_vec=as_vec(getattr(item, "txt_vec", None)),
    )


def search_for(db: Session, item: Item, viewer: User | None, top_k: int = 8) -> list[dict]:
    opposite = "found" if item.kind == "lost" else "lost"
    pool = (
        db.query(Item)
        .filter(
            Item.kind == opposite,
            Item.status.in_(("open", "matched")),
            Item.synthetic.is_(False),
            Item.demo.is_(False),
            Item.owner_id != item.owner_id,
            Item.id != item.id,
        )
        .all()
    )
    pool = [row for row in pool if is_public_item(row)]
    if not pool:
        return []
    matcher = Matcher([to_engine(row) for row in pool])
    text = " ".join(x for x in (item.title, item.desc, item.detail) if x)
    query_vector = encode_text(item.title, item.desc, item.detail, query=True)
    if query_vector is None:
        query_vector = as_vec(getattr(item, "txt_vec", None))
    query = Query(
        text=text,
        category=item.category or None,
        color=item.color or None,
        place=item.place or None,
        spot=item.spot or "",
        lost_time=item.time or None,
        image=item.image or None,
        txt_vec=query_vector,
        img_vec=as_vec(getattr(item, "img_vec", None)),
    )
    found = {row.id: row for row in pool}
    out = []
    for hit in matcher.search(query, top_k=top_k):
        src = found.get(hit["item"]["id"])
        if src is None:
            continue
        out.append({
            "item": public_item(db, src, viewer),
            "score": hit["score"],
            "reasons": hit["reasons"],
        })
    return out


def notify_best(db: Session, item: Item, viewer: User | None) -> list[dict]:
    matches = search_for(db, item, viewer, top_k=8)
    best = next((row for row in matches if row["score"] >= MATCH_THRESHOLD), None)
    notes = []
    if best is None:
        return matches
    other = db.get(Item, best["item"]["id"])
    if other is None:
        return matches
    tone = "高度接近" if best["score"] >= 0.8 else "有些接近"
    pct = f"{int(round(best['score'] * 100))}%"
    src_label = f"{item.color or ''}{item.category_cn or '物品'}"
    other_label = f"{other.color or ''}{other.category_cn or '物品'}"
    pair = [
        (item.owner_id, item.id, other.id, f"你的{src_label}匹配到了{other_label}",
         f"对方是「{other.title}」，匹配度 {pct}，{tone}。这是辅助提醒：打开详情可查看对方 QQ，也可以继续回答核验问题。"),
        (other.owner_id, other.id, item.id, f"你的{other_label}匹配到了{src_label}",
         f"新启事是「{item.title}」，匹配度 {pct}，{tone}。这是辅助提醒：打开详情可查看对方 QQ，也可以继续回答核验问题。"),
    ]
    for user_id, item_id, match_id, title, body in pair:
        note = Notification(
            id=new_id("nt"), user_id=user_id, item_id=item_id, match_item_id=match_id,
            title=title, body=body, score=best["score"], read=False,
        )
        db.add(note)
        notes.append(note)
    if item.status == "open":
        item.status = "matched"
    if other.status == "open":
        other.status = "matched"
    db.commit()
    return matches


def is_public_item(item: Item) -> bool:
    """Whether an item may be seen by everyone in the public plaza."""
    if item is None:
        return False
    if item.synthetic or item.demo or item.status in (HIDDEN_STATUS, "claimed"):
        return False
    owner = getattr(item, "owner", None)
    if owner is not None and owner.synthetic:
        return False
    return True


def can_view_item(db: Session, item: Item | None, viewer: User | None) -> bool:
    """Claimed item details are limited to the two people in the approved pair."""
    if item is None:
        return False
    if item.status != "claimed":
        return is_public_item(item) or bool(viewer and viewer.id == item.owner_id)
    if viewer is None:
        return False

    approved_claims = (
        db.query(Claim)
        .filter(
            ((Claim.item_id == item.id) | (Claim.match_item_id == item.id)),
            Claim.status == "approved",
        )
        .all()
    )
    for claim in approved_claims:
        found = db.get(Item, claim.item_id)
        paired = db.get(Item, claim.match_item_id) if claim.match_item_id else None
        participants = {claim.claimer_id}
        if found is not None:
            participants.add(found.owner_id)
        if paired is not None:
            participants.add(paired.owner_id)
        if viewer.id in participants:
            return True
    return False



def public_item_count(db: Session) -> int:
    return sum(1 for row in db.query(Item).all() if is_public_item(row))


def notification_visible(db: Session, note: Notification, user: User) -> bool:
    """Hide notifications that point to items the recipient cannot view."""
    targets = []
    if note.item_id:
        targets.append(db.get(Item, note.item_id))
    if note.match_item_id and note.match_item_id != note.item_id:
        targets.append(db.get(Item, note.match_item_id))
    targets = [item for item in targets if item is not None]
    if not targets:
        return True
    return all(can_view_item(db, item, user) for item in targets)


def hide_synthetic_items(db: Session) -> int:
    """把已有的合成种子启事从公开大厅下架，不删行、不删照片。"""
    rows = (
        db.query(Item)
        .filter(Item.status != HIDDEN_STATUS)
        .all()
    )
    changed = 0
    for row in rows:
        if not is_public_item(row):
            row.status = HIDDEN_STATUS
            changed += 1
    if changed:
        db.commit()
    return changed


def copy_bundled_photos() -> None:
    """卷是空的 /data 时，把镜像里的合成示例图拷进去，避免大厅图片 404。"""
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    if not BUNDLED_RAW.is_dir():
        return
    for src in BUNDLED_RAW.glob("*"):
        if not src.is_file():
            continue
        dest = RAW_DIR / src.name
        if not dest.exists():
            shutil.copy2(src, dest)


def resolve_image_path(image_field: str | None) -> Path | None:
    if not image_field:
        return None
    raw = str(image_field).replace("\\", "/").lstrip("/")
    name = Path(raw).name
    candidates = [
        Path(image_field),
        ROOT / raw,
        DATA_DIR / raw,
        DATA_DIR / name,
        DATA_DIR / "raw" / name,
        DATA_DIR / "uploads" / name,
        RAW_DIR / name,
        UPLOAD_DIR / name,
        BUNDLED_RAW / name,
        ROOT / "data" / "raw" / name,
        ROOT / "data" / "uploads" / name,
    ]
    seen: set[str] = set()
    for path in candidates:
        key = str(path)
        if key in seen:
            continue
        seen.add(key)
        try:
            if path.is_file():
                return path
        except OSError:
            continue
    return None


def encode_image_field(image_field: str | None) -> str:
    if not _vision_ready or _vision_encoder is None or not image_field:
        return ""
    path = resolve_image_path(image_field)
    if path is None:
        return ""
    try:
        vec = _vision_encoder.encode_images([str(path)])[0]
        return vec_to_text(vec)
    except Exception:
        return ""


def encode_text(title: str | None, desc: str | None, detail: str | None,
                query: bool = False):
    if not _text_ready or _text_encoder is None:
        return None
    text = " ".join(x.strip() for x in (title or "", desc or "", detail or "") if x and x.strip())
    if not text:
        return None
    try:
        return _text_encoder.encode_texts([text], query=query)[0]
    except Exception:
        return None


def encode_text_field(title: str | None, desc: str | None, detail: str | None) -> str:
    vec = encode_text(title, desc, detail)
    return vec_to_text(vec) if vec is not None else ""


def maybe_load_vision() -> None:
    global _vision_ready, _vision_encoder, _vision_note
    with _vision_lock:
        try:
            from app.core.encoder import ClipEncoder
            enc = ClipEncoder.get()
            _vision_encoder = enc
            _vision_ready = True
            _vision_note = (
                "匹配会结合照片内容和品类、颜色、地点、时间、文字。"
                "已加载 Chinese-CLIP ViT-B/16 视觉模型（ONNX fp16）。"
            )
        except Exception as exc:
            _vision_encoder = None
            _vision_ready = False
            _vision_note = (
                "全员共用这一套服务。图像模型未能加载，"
                f"已降级为品类、颜色、地点、时间和文字匹配（{exc.__class__.__name__}）。"
            )


def maybe_load_text() -> None:
    global _text_ready, _text_encoder, _text_note
    with _text_lock:
        try:
            _text_encoder = BgeTextEncoder.get()
            _text_ready = True
            _text_note = f"已加载本地 {TEXT_MODEL_ID} 中文文本向量模型（ONNX CPU）"
        except Exception as exc:
            _text_encoder = None
            _text_ready = False
            _text_note = f"本地中文语义模型未加载，继续使用已有匹配信号（{exc.__class__.__name__}）"


def backfill_embeddings() -> None:
    """给已有照片补向量，不删照片、不重发通知。模型版本变了会整表重算。"""
    if not _vision_ready or _vision_encoder is None:
        return
    marker = DATA_DIR / "vision_embed_version.txt"
    previous = marker.read_text(encoding="utf-8").strip() if marker.exists() else ""
    force = previous != VISION_EMBED_VERSION
    db = SessionLocal()
    try:
        changed = 0
        rows = db.query(Item).all()
        for row in rows:
            if getattr(row, "img_vec", None) and not force:
                continue
            if not row.image:
                continue
            encoded = encode_image_field(row.image)
            if not encoded:
                continue
            row.img_vec = encoded
            changed += 1
        if changed:
            db.commit()
        marker.write_text(VISION_EMBED_VERSION, encoding="utf-8")
    except Exception:
        db.rollback()
    finally:
        db.close()


def backfill_text_embeddings() -> None:
    """Backfill local text vectors independently of the image model/version."""
    if not _text_ready or _text_encoder is None:
        return
    marker = DATA_DIR / "text_embed_version.txt"
    previous = marker.read_text(encoding="utf-8").strip() if marker.exists() else ""
    force = previous != TEXT_EMBED_VERSION
    db = SessionLocal()
    try:
        changed = 0
        rows = db.query(Item).all()
        for row in rows:
            if getattr(row, "txt_vec", "") and not force:
                continue
            encoded = encode_text_field(row.title, row.desc, row.detail)
            if not encoded:
                continue
            row.txt_vec = encoded
            changed += 1
        if changed:
            db.commit()
        marker.write_text(TEXT_EMBED_VERSION, encoding="utf-8")
    except Exception:
        db.rollback()
    finally:
        db.close()



def ensure_team_admin() -> None:
    """用服务器环境变量创建或更新团队管理员，密码不写进前端。"""
    nickname = (os.environ.get("SHIXING_ADMIN_NICKNAME") or "拾星团队").strip()
    password = os.environ.get("SHIXING_ADMIN_PASSWORD") or ""
    if len(nickname) < 2 or not password:
        print("team admin bootstrap skipped: nickname or SHIXING_ADMIN_PASSWORD missing", flush=True)
        return
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.nickname == nickname).one_or_none()
        if user is None:
            db.add(User(
                id=new_id("u"),
                nickname=nickname,
                password_hash=hash_password(password),
                contact="",
                synthetic=False,
                is_admin=True,
            ))
            db.commit()
            print("created team admin account", flush=True)
            return
        if not user.is_admin:
            print("team admin nickname already used by a non-admin account; not promoting", flush=True)
            return
        if not check_password(password, user.password_hash):
            user.password_hash = hash_password(password)
            db.commit()
            print("updated team admin password from environment", flush=True)
    finally:
        db.close()


@app.on_event("startup")
def startup() -> None:
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    copy_bundled_photos()
    init_db()
    db = SessionLocal()
    try:
        hidden = hide_synthetic_items(db)
        if hidden:
            print(f"unpublished {hidden} synthetic items from the public feed", flush=True)
    finally:
        db.close()
    ensure_team_admin()
    maybe_load_vision()
    maybe_load_text()
    backfill_embeddings()
    backfill_text_embeddings()


class LoginBody(BaseModel):
    phone: str | None = None
    nickname: str | None = None
    password: str


class StudentLoginBody(BaseModel):
    student_id: str
    password: str


class RegisterBody(BaseModel):
    real_name: str
    student_id: str
    phone: str
    qq: str
    password: str


PRIVATE_AUTH_PATHS = frozenset({"/api/auth/register", "/api/auth/login", "/api/auth/student-login", "/api/me/profile"})
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


@app.middleware("http")
async def secure_student_auth(request: Request, call_next):
    if request.method == "POST" and request.url.path.rstrip("/") in PRIVATE_AUTH_PATHS:
        is_local = (
            request.client is not None
            and request.client.host in LOOPBACK_HOSTS
            and request.url.hostname in LOOPBACK_HOSTS
        )
        if request.url.scheme != "https" and not is_local:
            return JSONResponse({"detail": "请通过 HTTPS 注册或登录"}, status_code=403)
    return await call_next(request)


@app.exception_handler(RequestValidationError)
async def safe_validation_error(request: Request, exc: RequestValidationError):
    # FastAPI's default validation response can include copies of entered values.
    if request.url.path.rstrip("/") in PRIVATE_AUTH_PATHS | {"/api/auth/login"}:
        return JSONResponse({"detail": "请检查账号信息是否完整、格式是否正确"}, status_code=422)
    return await request_validation_exception_handler(request, exc)


def normalize_student_id(value: str) -> str:
    return value.strip().upper()


def normalize_phone(value: str) -> str:
    phone = re.sub(r"[ -]", "", value.strip())
    if re.fullmatch(r"1[3-9][0-9]{9}", phone):
        phone = "+86" + phone
    return phone


class ClaimBody(BaseModel):
    answer: str


class ReviewBody(BaseModel):
    action: str


@app.get("/api/health")
def health(db: Session = Depends(db_session)):
    if _vision_ready and _text_ready:
        mode, mode_key = "图像+本地语义匹配", "multimodal"
    elif _vision_ready:
        mode, mode_key = "看图匹配（已加载图像模型）", "vision"
    elif _text_ready:
        mode, mode_key = "本地语义匹配（已加载文字模型）", "text"
    else:
        mode, mode_key = "快速匹配（未加载模型）", "fast"
    return {
        "ok": True,
        "name": "拾星 LostLink",
        "clip_ready": _vision_ready,
        "vision_ready": _vision_ready,
        "mode": mode,
        "mode_key": mode_key,
        "note": _vision_note,
        "vision_model": "OFA-Sys/chinese-clip-vit-base-patch16 视觉塔（ONNX fp16）" if _vision_ready else "",
        "text_ready": _text_ready,
        "text_model": TEXT_MODEL_ID + "（ONNX CPU）" if _text_ready else "",
        "text_note": _text_note,
        "item_count": public_item_count(db),
        "user_count": db.query(User).filter(User.synthetic.is_(False)).count(),
        "threshold": MATCH_THRESHOLD,
    }


@app.get("/api/meta")
def meta():
    places: dict[str, list[str]] = {}
    for building, spot, _xy in LX.PLACES:
        places.setdefault(building, []).append(spot)
    groups = [
        {
            "key": group_key,
            "name": group_name,
            "items": [{"key": key, "name": name} for key, name in leaves],
        }
        for group_key, group_name, leaves in LX.CATEGORY_GROUPS
    ]
    categories = [
        {"key": key, "name": name, "group": group_key, "group_name": group_name}
        for group_key, group_name, leaves in LX.CATEGORY_GROUPS
        for key, name in leaves
    ]
    return {
        "categories": categories,
        "groups": groups,
        "colors": list(LX.COLOR_RGB.keys()),
        "places": [{"building": building, "spots": spots} for building, spots in places.items()],
        "campus_places": list(LX.CAMPUS_PLACES),
        "when_labels": list(LX.WHEN_LABELS),
        "threshold": MATCH_THRESHOLD,
    }


@app.post("/api/auth/register")
def register(body: RegisterBody, db: Session = Depends(db_session)):
    real_name = body.real_name.strip()
    if not real_name or len(real_name) > 50 or re.search(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]", real_name):
        raise HTTPException(400, "请填写姓名（1 到 50 个字符，不含控制字符）")
    raw_student_id = body.student_id.strip()
    student_id = normalize_student_id(raw_student_id)
    phone = normalize_phone(body.phone)
    qq = body.qq.strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{2,22}[A-Za-z0-9]", raw_student_id):
        raise HTTPException(400, "学号须为 4 到 24 位字母、数字或中间带连字符")
    if not re.fullmatch(r"\+[1-9][0-9]{7,14}", phone) or (
        phone.startswith("+86") and not re.fullmatch(r"\+861[3-9][0-9]{9}", phone)
    ):
        raise HTTPException(400, "请填写 11 位大陆手机号，其他地区请带国际区号")
    if db.query(User.id).filter(User.phone == phone).first() is not None:
        raise HTTPException(409, "这个手机号已注册，请直接登录")
    if not re.fullmatch(r"[1-9][0-9]{4,11}", qq):
        raise HTTPException(400, "QQ 号须为 5 到 12 位数字，且不以 0 开头")
    if len(body.password) > 128 or not new_password_ok(body.password):
        raise HTTPException(400, "密码须为 8 到 128 位，并且同时包含字母和数字")
    user = User(
        id=new_id("u"), nickname=f"拾星同学·{secrets.token_hex(6)}",
        real_name=real_name, student_id=student_id, phone=phone, qq=qq,
        password_hash=hash_password(body.password), contact="", synthetic=False, is_admin=False,
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if db.query(User.id).filter(User.student_id == student_id).first() is not None:
            raise HTTPException(409, "这个学号已注册，请使用学号登录")
        raise
    return {"token": issue_token(db, user), "user": user_public(user)}


@app.post("/api/auth/login")
def login(body: LoginBody, db: Session = Depends(db_session)):
    if body.phone:
        phone = normalize_phone(body.phone)
        if not re.fullmatch(r"\+[1-9][0-9]{7,14}", phone):
            raise HTTPException(400, "请填写有效手机号")
        users = db.query(User).filter(User.phone == phone).all()
        if len(users) > 1:
            raise HTTPException(409, "这个手机号关联多个旧账号，请联系管理员")
        user = users[0] if users else None
        error = "手机号或密码不对"
    elif body.nickname:
        user = db.query(User).filter(User.nickname == body.nickname.strip()).one_or_none()
        error = "昵称或密码不对"
    else:
        raise HTTPException(400, "请输入手机号和密码")
    if user is None or len(body.password) > 128 or not check_password(body.password, user.password_hash):
        raise HTTPException(400, error)
    if body.phone and user.student_id and not profile_complete(user):
        raise HTTPException(403, "请先补全手机号和 QQ 号")
    if body.phone and not user.student_id:
        raise HTTPException(403, "请使用原昵称登录并补全账号资料")
    return {"token": issue_token(db, user), "user": user_public(user)}


@app.post("/api/auth/student-login")
def student_login(body: StudentLoginBody, db: Session = Depends(db_session)):
    student_id = normalize_student_id(body.student_id)
    user = db.query(User).filter(User.student_id == student_id).one_or_none()
    if user is None or len(body.password) > 128 or not check_password(body.password, user.password_hash):
        raise HTTPException(400, "学号或密码不对")
    return {"token": issue_token(db, user), "user": user_public(user)}


class ProfileBody(BaseModel):
    student_id: str
    phone: str
    qq: str


@app.get("/api/me")
def me(user: User = Depends(current_user)):
    data = user_public(user)
    data["contact"] = user.contact or ""
    return data


@app.post("/api/me/profile")
def complete_profile(body: ProfileBody, user: User = Depends(current_user), db: Session = Depends(db_session)):
    raw_student_id = body.student_id.strip()
    student_id = normalize_student_id(raw_student_id)
    qq = body.qq.strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{2,22}[A-Za-z0-9]", raw_student_id):
        raise HTTPException(400, "学号须为 4 到 24 位字母、数字或中间带连字符")
    if not re.fullmatch(r"[1-9][0-9]{4,11}", qq):
        raise HTTPException(400, "QQ 号须为 5 到 12 位数字，且不以 0 开头")
    if user.student_id and user.student_id != student_id:
        raise HTTPException(400, "学号已绑定，不能改成另一个学号")
    phone = normalize_phone(body.phone)
    if not re.fullmatch(r"\+[1-9][0-9]{7,14}", phone) or (
        phone.startswith("+86") and not re.fullmatch(r"\+861[3-9][0-9]{9}", phone)
    ):
        raise HTTPException(400, "请填写 11 位大陆手机号，其他地区请带国际区号")
    taken = db.query(User.id).filter(User.student_id == student_id, User.id != user.id).first()
    if taken is not None:
        raise HTTPException(409, "这个学号已注册，请使用学号登录")
    user.student_id = student_id
    user.phone = phone
    user.qq = qq
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "这个学号已注册，请使用学号登录")
    db.refresh(user)
    return {"user": user_public(user)}


def _event_dt(item: Item) -> datetime:
    raw = (item.time or "").strip()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            continue
    return item.created_at or datetime.now()


def _parse_day(value: str | None, label: str) -> datetime | None:
    if not value or not value.strip():
        return None
    try:
        return datetime.strptime(value.strip(), "%Y-%m-%d")
    except ValueError:
        raise HTTPException(400, f"{label}请使用 YYYY-MM-DD")


def _category_selected(row: Item, category: str) -> bool:
    if category in LX.PUBLISHABLE_CATEGORIES:
        return row.category == category
    leaves = [key for key, (group_key, _name, _leaf) in LX.PUBLISHABLE_CATEGORIES.items() if group_key == category]
    if leaves:
        return row.category in leaves
    group_names = {group_name for _key, (_gk, group_name, _leaf) in LX.PUBLISHABLE_CATEGORIES.items()}
    if category in group_names:
        return LX.category_group_name(row.category) == category
    return False


@app.get("/api/items")
def list_items(
    kind: str | None = None,
    q: str | None = None,
    category: str | None = None,
    place: str | None = None,
    days: int | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    viewer: User | None = Depends(optional_user),
    db: Session = Depends(db_session),
):
    rows = db.query(Item).order_by(Item.created_at.desc()).all()
    rows = [row for row in rows if can_view_item(db, row, viewer)]
    if category and category.strip() and category.strip() != "全部":
        selected = category.strip()
        rows = [row for row in rows if _category_selected(row, selected)]
    if place and place.strip() and place.strip() != "全部":
        selected_place = place.strip()
        if selected_place not in LX.CAMPUS_PLACES:
            raise HTTPException(400, "请选择列表里的地点")
        rows = [row for row in rows if row.place == selected_place]
    if days is not None:
        if days not in (1, 3, 7, 30):
            raise HTTPException(400, "时间范围只支持近 1、3、7、30 天")
        cutoff = datetime.now() - timedelta(days=days)
        rows = [row for row in rows if _event_dt(row) >= cutoff]
    start = _parse_day(date_from, "开始日期")
    end = _parse_day(date_to, "结束日期")
    if start and end and end < start:
        raise HTTPException(400, "结束日期不能早于开始日期")
    if start or end:
        rows = [
            row for row in rows
            if (start is None or _event_dt(row).date() >= start.date())
            and (end is None or _event_dt(row).date() <= end.date())
        ]
    search_mode = "exact"
    if q and q.strip():
        needle = q.strip()
        exact_rows = [
            row for row in rows
            if needle in " ".join([
                row.title or "", row.desc or "", row.place or "", row.spot or "",
                row.color or "", row.category_cn or "", row.display_name or "",
                LX.category_group_name(row.category),
            ])
        ]
        if exact_rows:
            rows = exact_rows
        elif _text_ready and _text_encoder is not None:
            # Follow the grounded-search pattern: the local model only ranks real
            # database rows; it cannot invent a result or access arbitrary data.
            query_vector = encode_text(needle, "", "", query=True)
            ranked: list[tuple[float, Item]] = []
            search_rows = [row for row in rows if not kind or row.kind == kind]
            for row in search_rows:
                candidate_vector = as_vec(getattr(row, "txt_vec", None))
                if candidate_vector is None:
                    candidate_vector = encode_text(row.title, row.desc, row.detail)
                if query_vector is None or candidate_vector is None:
                    continue
                if query_vector.shape != candidate_vector.shape:
                    continue
                cosine = float(query_vector @ candidate_vector)
                semantic = text_semantic_score(cosine)
                # Keep a conservative floor to avoid presenting merely topical matches.
                if semantic >= 0.35:
                    ranked.append((semantic, row))
            ranked.sort(key=lambda pair: pair[0], reverse=True)
            rows = [row for _score, row in ranked]
            if rows:
                search_mode = "semantic"
        else:
            rows = exact_rows
    counts = {
        "found": sum(1 for row in rows if row.kind == "found"),
        "lost": sum(1 for row in rows if row.kind == "lost"),
    }
    if kind in ("lost", "found"):
        rows = [row for row in rows if row.kind == kind]
    return {
        "items": [public_item(db, row, viewer) for row in rows],
        "total": len(rows),
        "counts": counts,
        "search_mode": search_mode,
    }


@app.get("/api/items/{item_id}")
def item_detail(item_id: str, viewer: User | None = Depends(optional_user), db: Session = Depends(db_session)):
    item = db.get(Item, item_id)
    if item is None:
        raise HTTPException(404, "没有这条启事")
    if not can_view_item(db, item, viewer):
        raise HTTPException(404, "没有这条启事")
    body = public_item(db, item, viewer)
    paired = matched_lost_for_found(db, viewer, item) if viewer else None
    my_claim = None
    if viewer is not None:
        my_claim = (
            db.query(Claim)
            .filter(Claim.item_id == item.id, Claim.claimer_id == viewer.id)
            .order_by(Claim.created_at.desc())
            .first()
        )
    is_owner = bool(viewer and viewer.id == item.owner_id)
    can_answer = bool(
        viewer
        and item.kind == "found"
        and paired is not None
        and item.status != "claimed"
        and (my_claim is None or my_claim.status == "rejected")
    )
    show_question = can_answer or (is_owner and item.kind == "found")
    question = (item.verify_question or "").strip() if show_question else ""
    if show_question and not question and can_answer:
        question = "对方没有留下具体问题，请说明为什么这是你的，由捡到的人确认。"
    gate = {
        "can_answer": can_answer,
        "need_match": bool(
            viewer
            and not is_owner
            and item.kind == "found"
            and item.status != "claimed"
            and paired is None
        ),
        "has_question": bool((item.verify_question or "").strip()),
        "question": question,
        "my_claim": claim_public(my_claim, db),
        "kind": item.kind,
    }
    reviews = []
    if is_owner and item.kind == "found":
        pending = (
            db.query(Claim)
            .filter(Claim.item_id == item.id, Claim.status == "pending")
            .order_by(Claim.created_at.desc())
            .all()
        )
        for row in pending:
            payload = claim_public(row, db) or {}
            payload["question"] = (item.verify_question or "").strip() or "（未留下具体问题）"
            reviews.append(payload)
    owner = item.owner or (db.get(User, item.owner_id) if item.owner_id else None)
    return {
        "item": body,
        "claim_gate": gate,
        "reviews": reviews,
        "contact_path": {
            "available": bool(owner and (owner.qq or "").strip()),
            "self": is_owner,
            "limit": QQ_REVEAL_LIMIT,
        },
    }


@app.get("/api/items/{item_id}/matches")
def item_matches(item_id: str, viewer: User | None = Depends(optional_user), db: Session = Depends(db_session)):
    item = db.get(Item, item_id)
    if item is None:
        raise HTTPException(404, "没有这条启事")
    if not can_view_item(db, item, viewer):
        raise HTTPException(404, "没有这条启事")
    return {"item": public_item(db, item, viewer), "matches": search_for(db, item, viewer)}


@app.post("/api/items")
def publish(
    kind: str = Form(...),
    category: str = Form(...),
    color: str = Form(""),
    title: str = Form(""),
    desc: str = Form(""),
    detail: str = Form(""),
    place: str = Form(""),
    place_text: str = Form(""),
    spot: str = Form(""),
    time: str = Form(""),
    when_label: str = Form(""),
    contact: str = Form(""),
    category_custom: str = Form(""),
    verify_question: str = Form(""),
    image: UploadFile | None = File(None),
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    require_profile(user)
    if kind not in ("lost", "found"):
        raise HTTPException(400, "请选择「我丢了东西」或「我捡到东西」")
    if kind == "lost" and not (user.qq or "").strip():
        raise HTTPException(400, "丢失启事需要账号里的 QQ 号，方便对方联系你")
    category, category_cn = resolve_category(category, category_custom)
    if color and color not in LX.COLOR_RGB:
        raise HTTPException(400, "请选择列表里的颜色")
    place, spot = resolve_place(kind, place, place_text, spot)
    clean_desc = (desc or "").strip()
    has_image = image is not None and bool(image.filename)
    if kind == "found" and not clean_desc:
        raise HTTPException(400, "捡到的东西请填写基本描述")
    if kind == "found" and not has_image:
        raise HTTPException(400, "捡到的东西请上传照片")
    question = normalize_verify_question(kind, verify_question)
    event_time, when_label = resolve_when(when_label, time)
    item_id = new_id("it")
    image_field = ""
    if image is not None and image.filename:
        image_field = save_upload(image, item_id)
    saved_contact = (contact or "").strip()[:80]
    if saved_contact and not user.contact:
        user.contact = saved_contact
    item = Item(
        id=item_id, owner_id=user.id, kind=kind, category=category,
        category_cn=category_cn, color=color,
        title=(title or "").strip()[:40] or category_cn[:40],
        desc=clean_desc[:500], detail=(detail or "").strip()[:200],
        place=place, spot=spot, time=event_time, when_label=when_label,
        image=image_field, contact=saved_contact, status="open",
        synthetic=False, display_name=user.nickname,
        img_vec=encode_image_field(image_field),
        txt_vec=encode_text_field(title, clean_desc, detail),
        verify_question=question,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    matches = notify_best(db, item, user)
    my_notes = db.query(Notification).filter(Notification.user_id == user.id, Notification.item_id == item.id).all()
    return {
        "item": public_item(db, item, user),
        "matches": matches,
        "notifications": [note_public(n) for n in my_notes],
        "threshold": MATCH_THRESHOLD,
    }


@app.delete("/api/items/{item_id}")
def delete_item(
    item_id: str,
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    """本人删除自己的启事，同时清理该启事关联的提醒、核验和 QQ 查看记录。"""
    item = db.get(Item, item_id)
    if item is None or item.owner_id != user.id:
        raise HTTPException(404, "没有这条启事")

    photo_path = uploaded_photo_path(item.image)
    linked_notifications = (
        db.query(Notification)
        .filter((Notification.item_id == item.id) | (Notification.match_item_id == item.id))
        .all()
    )
    counterpart_ids = set()
    for note in linked_notifications:
        if "匹配到了" not in (note.title or ""):
            continue
        counterpart_id = note.item_id if note.match_item_id == item.id else note.match_item_id
        if counterpart_id and counterpart_id != item.id:
            counterpart_ids.add(counterpart_id)

    db.query(Notification).filter(
        (Notification.item_id == item.id) | (Notification.match_item_id == item.id)
    ).delete(synchronize_session=False)
    db.query(Claim).filter(
        (Claim.item_id == item.id) | (Claim.match_item_id == item.id)
    ).delete(synchronize_session=False)
    db.query(QqReveal).filter(QqReveal.item_id == item.id).delete(synchronize_session=False)
    db.delete(item)

    # If this was the counterpart's only automatic match, clear the stale
    # "待确认" state. Keep it matched when another live match still exists.
    for counterpart_id in counterpart_ids:
        counterpart = db.get(Item, counterpart_id)
        if counterpart is None or counterpart.status != "matched":
            continue
        remaining_match = db.query(Notification.id).filter(
            Notification.title.like("%匹配到了%"),
            (Notification.item_id == counterpart.id) | (Notification.match_item_id == counterpart.id),
        ).first()
        if remaining_match is None:
            counterpart.status = "open"

    db.commit()
    if photo_path is not None:
        try:
            photo_path.unlink(missing_ok=True)
        except OSError as exc:
            print(f"could not remove uploaded photo for item {item_id}: {exc.__class__.__name__}", flush=True)
    return {"ok": True, "deleted_id": item_id}


@app.post("/api/items/{item_id}/reveal-qq")
def reveal_qq(item_id: str, user: User = Depends(current_user), db: Session = Depends(db_session)):
    """详情里查看发布者 QQ。大厅接口不返回 QQ。同一用户每小时最多新查看 3 条。"""
    item = db.get(Item, item_id)
    if item is None or not can_view_item(db, item, user):
        raise HTTPException(404, "没有这条启事")
    owner = db.get(User, item.owner_id)
    qq = (owner.qq or "").strip() if owner else ""
    if not qq:
        raise HTTPException(400, "对方还没有留下 QQ 号")
    if user.id == item.owner_id:
        return {"qq": qq, "self": True, "remaining": None, "limit": QQ_REVEAL_LIMIT}
    window_start = datetime.now() - QQ_REVEAL_WINDOW
    recent = (
        db.query(QqReveal)
        .filter(QqReveal.viewer_id == user.id, QqReveal.created_at >= window_start)
        .all()
    )
    seen = {row.item_id for row in recent}
    if item.id not in seen and len(seen) >= QQ_REVEAL_LIMIT:
        raise HTTPException(429, "每小时最多查看 3 条，请稍后再试")
    if item.id not in seen:
        db.add(QqReveal(id=new_id("qq"), viewer_id=user.id, item_id=item.id))
        db.commit()
        seen.add(item.id)
    return {
        "qq": qq,
        "self": False,
        "remaining": max(0, QQ_REVEAL_LIMIT - len(seen)),
        "limit": QQ_REVEAL_LIMIT,
    }


def save_upload(upload: UploadFile, item_id: str) -> str:
    suffix = Path(upload.filename or "").suffix.lower()
    if suffix not in {".jpg", ".jpeg", ".png", ".webp"}:
        suffix = ".jpg"
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    dest = UPLOAD_DIR / f"{item_id}{suffix if suffix != '.jpeg' else '.jpg'}"
    with dest.open("wb") as handle:
        shutil.copyfileobj(upload.file, handle)
    if dest.stat().st_size > 5 * 1024 * 1024:
        dest.unlink(missing_ok=True)
        raise HTTPException(400, "图片请小于 5 MB")
    return f"data/uploads/{dest.name}"


def uploaded_photo_path(image_field: str | None) -> Path | None:
    """Resolve only this app's upload paths; never delete bundled or arbitrary files."""
    raw = str(image_field or "").replace("\\", "/").lstrip("/")
    if not (raw.startswith("data/uploads/") or raw.startswith("uploads/")):
        return None
    root = UPLOAD_DIR.resolve()
    candidate = (UPLOAD_DIR / Path(raw).name).resolve()
    if candidate.parent != root:
        return None
    return candidate


def note_public(note: Notification) -> dict:
    return {
        "id": note.id,
        "item_id": note.item_id,
        "match_item_id": note.match_item_id,
        "title": note.title,
        "body": note.body,
        "score": note.score,
        "read": note.read,
        "created_at": note.created_at.strftime("%Y-%m-%d %H:%M") if note.created_at else "",
    }


@app.get("/api/notifications")
def notifications(user: User = Depends(current_user), db: Session = Depends(db_session)):
    rows = (
        db.query(Notification)
        .filter(Notification.user_id == user.id)
        .order_by(Notification.created_at.desc())
        .all()
    )
    visible = [row for row in rows if notification_visible(db, row, user)]
    return {"notifications": [note_public(row) for row in visible], "unread": sum(1 for row in visible if not row.read)}


@app.post("/api/notifications/{note_id}/read")
def read_note(note_id: str, user: User = Depends(current_user), db: Session = Depends(db_session)):
    note = db.get(Notification, note_id)
    if note is None or note.user_id != user.id:
        raise HTTPException(404, "没有这条消息")
    note.read = True
    db.commit()
    return {"ok": True}


@app.post("/api/items/{item_id}/claim")
def claim(item_id: str, body: ClaimBody, user: User = Depends(current_user), db: Session = Depends(db_session)):
    item = db.get(Item, item_id)
    if item is None:
        raise HTTPException(404, "没有这条启事")
    if not is_public_item(item):
        raise HTTPException(404, "没有这条启事")
    if item.kind != "found":
        raise HTTPException(400, "请到对应的招领启事里回答核验问题")
    if item.owner_id == user.id:
        raise HTTPException(400, "这是你自己发的")
    if item.status == "claimed":
        raise HTTPException(400, "这条已经认领过了")
    paired = matched_lost_for_found(db, user, item)
    if paired is None:
        raise HTTPException(400, "匹配成功后才能回答核验问题")
    pending = (
        db.query(Claim)
        .filter(Claim.item_id == item.id, Claim.claimer_id == user.id, Claim.status == "pending")
        .first()
    )
    if pending is not None:
        raise HTTPException(400, "你已经提交过回答，请等待捡到的人确认")
    approved_existing = (
        db.query(Claim)
        .filter(Claim.item_id == item.id, Claim.claimer_id == user.id, Claim.status == "approved")
        .first()
    )
    if approved_existing is not None:
        raise HTTPException(400, "你已经通过了这条招领")
    answer = (body.answer or "").strip()
    if len(answer) < 1:
        raise HTTPException(400, "请先填写核验回答")
    if len(answer) > 200:
        raise HTTPException(400, "回答请写短一些，200 字以内")
    row = Claim(
        id=new_id("cl"), item_id=item.id, claimer_id=user.id, answer=answer,
        match_item_id=paired.id, score=0, status="pending",
    )
    db.add(row)
    q = (item.verify_question or "").strip() or "（未留下具体问题）"
    db.add(Notification(
        id=new_id("nt"), user_id=item.owner_id, item_id=item.id, match_item_id=paired.id,
        title=f"有人回答了你的核验问题",
        body=f"{user.nickname} 回答了「{q}」。打开启事查看回答，并选择是否通过。",
        score=1, read=False,
    ))
    db.commit()
    return {
        "approved": False,
        "pending": True,
        "score": 0,
        "message": "已提交给捡到的人确认。通过之前，联系方式仍然隐藏。",
        "item": public_item(db, item, user),
        "claim": claim_public(row, db),
    }


@app.post("/api/claims/{claim_id}/review")
def review_claim(claim_id: str, body: ReviewBody, user: User = Depends(current_user), db: Session = Depends(db_session)):
    claim = db.get(Claim, claim_id)
    if claim is None:
        raise HTTPException(404, "没有这条认领")
    item = db.get(Item, claim.item_id)
    if item is None or not is_public_item(item):
        raise HTTPException(404, "没有这条启事")
    if item.owner_id != user.id:
        raise HTTPException(403, "只有捡到的人可以确认")
    if claim.status != "pending":
        raise HTTPException(400, "这条回答已经处理过了")
    action = (body.action or "").strip().lower()
    if action not in ("approve", "reject"):
        raise HTTPException(400, "请选择通过或不通过")
    claimer = db.get(User, claim.claimer_id)
    label = f"{item.color or ''}{item.category_cn or '物品'}"
    if action == "approve":
        if item.status == "claimed":
            raise HTTPException(400, "这条已经认领过了")
        claim.status = "approved"
        item.status = "claimed"
        for other_claim in db.query(Claim).filter(Claim.item_id == item.id, Claim.status == "pending", Claim.id != claim.id).all():
            other_claim.status = "rejected"
        if claim.match_item_id:
            other = db.get(Item, claim.match_item_id)
            if other is not None and other.status != "claimed" and other.status != HIDDEN_STATUS:
                other.status = "claimed"
        db.add(Notification(
            id=new_id("nt"), user_id=item.owner_id, item_id=item.id, match_item_id=claim.match_item_id or item.id,
            title=f"「{label}」已确认通过",
            body=f"你已通过 {(claimer.nickname if claimer else '对方')} 的回答。打开启事可以看到对方的联系方式。",
            score=1, read=False,
        ))
        db.add(Notification(
            id=new_id("nt"), user_id=claim.claimer_id, item_id=item.id, match_item_id=item.id,
            title=f"你的「{label}」核验已通过",
            body="捡到的人已通过你的回答。联系方式已经显示在这条启事上，只对你们两个人可见。",
            score=1, read=False,
        ))
        db.commit()
        return {
            "approved": True,
            "message": "已通过。双方现在可以看到联系方式。",
            "item": public_item(db, item, user),
            "claim": claim_public(claim, db),
        }
    claim.status = "rejected"
    db.add(Notification(
        id=new_id("nt"), user_id=claim.claimer_id, item_id=item.id, match_item_id=item.id,
        title=f"「{label}」核验未通过",
        body="捡到的人没有通过你的回答。联系方式仍然隐藏，你可以再核对后重新回答。",
        score=1, read=False,
    ))
    db.commit()
    return {
        "approved": False,
        "message": "已标记为不通过。联系方式未公开，双方启事仍可继续匹配。",
        "item": public_item(db, item, user),
        "claim": claim_public(claim, db),
    }


def _count_rank(rows: list[Item], label_of) -> list[dict]:
    counts: dict[str, int] = {}
    for row in rows:
        label = (label_of(row) or "").strip() or "未填写"
        counts[label] = counts.get(label, 0) + 1
    return [
        {"name": name, "count": count}
        for name, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    ]


@app.get("/api/team/stats")
def team_stats(_admin: User = Depends(require_admin), db: Session = Depends(db_session)):
    rows = [row for row in db.query(Item).all() if is_public_item(row)]
    lost_rows = [row for row in rows if row.kind == "lost"]
    found_rows = [row for row in rows if row.kind == "found"]
    return {
        "total": len(rows),
        "lost": len(lost_rows),
        "found": len(found_rows),
        "lost_categories": _count_rank(lost_rows, lambda row: row.category_cn or row.category),
        "lost_places": _count_rank(lost_rows, lambda row: " · ".join(x for x in (row.place, row.spot) if x) or row.place),
        "found_places": _count_rank(found_rows, lambda row: " · ".join(x for x in (row.place, row.spot) if x) or row.place),
        "note": "以上统计来自拾星里已经发布的启事，只给团队查看，不是校园官方数据。",
    }


@app.get("/team")
@app.get("/team/")
def team_page():
    path = WEB_DIR / "team.html"
    if not path.is_file():
        raise HTTPException(404, "没有这个页面")
    return FileResponse(path)


@app.get("/media/raw/{name}")
def media_raw(name: str):
    return media_file(RAW_DIR, name)


@app.get("/media/uploads/{name}")
def media_uploads(
    name: str,
    viewer: User | None = Depends(optional_user),
    db: Session = Depends(db_session),
):
    if Path(name).name != name:
        raise HTTPException(404, "没有这张图片")
    image_values = (f"data/uploads/{name}", f"uploads/{name}")
    linked_items = db.query(Item).filter(Item.image.in_(image_values)).all()
    if any(item.status == "claimed" and not can_view_item(db, item, viewer) for item in linked_items):
        raise HTTPException(404, "没有这张图片")
    return media_file(UPLOAD_DIR, name)


def media_file(folder: Path, name: str):
    if Path(name).name != name:
        raise HTTPException(404, "没有这张图片")
    path = (folder / name).resolve()
    if path.parent != folder.resolve() or not path.is_file():
        raise HTTPException(404, "没有这张图片")
    return FileResponse(path)


@app.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"])
def api_unknown(path: str):
    raise HTTPException(404, "没有这条接口")


if WEB_DIR.exists():
    app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="web")



