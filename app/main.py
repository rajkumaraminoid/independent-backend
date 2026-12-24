import json
import logging
from contextlib import asynccontextmanager
import os
import time
from fastapi import BackgroundTasks, Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.security import HTTPBearer
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from . import exports, grounding, providers, security as sec, speaker_id
from .audit import log_audit
from .db import Session
from .models import ActionItem, AuditLog, OrgSetting, Recording, Segment, SpeakerName, Summary, User, VoiceProfile, VoiceProfileSample
from .storage import AudioMissing, LocalStorage, StorageError, get_storage

logger = logging.getLogger("uvicorn.error")
MISSING_AUDIO = "Audio file not found. Restore the original file or upload a new recording."

TYPES = {
    "audio/webm": ".webm",
    "video/webm": ".webm",
    "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/ogg": ".ogg",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/wave": ".wav",
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
}
MAX_BYTES = 200 * 1024 * 1024
EMAIL = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"
VALID_LANGS = {"auto", "ta", "en", "tanglish"}
VALID_STYLES = {"short", "standard", "detailed"}
VALID_PRIORITIES = {"low", "medium", "high"}
VALID_ACTION_STATUSES = {"pending", "in_progress", "done"}
VALID_SECTIONS = {
    "summary",
    "keyPoints",
    "decisions",
    "datesAndNumbers",
    "openQuestions",
    "actionItems",
    "speakerSummaries",
}

@asynccontextmanager
async def lifespan(app):
    # Only safe when this process is the sole worker using the database.
    if os.getenv("RECOVER_INTERRUPTED_PROCESSING") == "1":
        with Session.begin() as session:
            result = session.execute(
                update(Recording).where(Recording.status == "Processing")
                .values(status="Failed", error="Processing interrupted by restart. Please retry.")
            )
            logger.info("Interrupted recordings marked failed: %s", result.rowcount)
    yield


app = FastAPI(title="MeetNote API", lifespan=lifespan)
@app.api_route("/", methods=["GET", "HEAD"])
def root():
    return {"message": "MeetNote API is running"}

@app.get("/health")
def health_check():
    return {"status": "ok"}
app.add_middleware(
    CORSMiddleware,
    allow_origins=[os.environ.get("CORS_ORIGIN", "http://localhost:5180")],
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Range"],
)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "microphone=(self), camera=(), geolocation=()"
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


bearer = HTTPBearer(auto_error=False)


def db():
    with Session() as s:
        yield s


def user(tok=Depends(bearer), s=Depends(db)):
    u = s.get(User, sec.decode(tok.credentials) or "") if tok else None
    if not u or not u.is_active:
        raise HTTPException(401, "Login required")
    return u


def require_admin(u: User = Depends(user)) -> User:
    if u.role != "admin":
        raise HTTPException(403, "Admin access required")
    return u


def client_ip(req: Request) -> str:
    return req.client.host if req.client else ""


def parse_tags(raw: str) -> list[str]:
    if not raw or not raw.strip():
        return []
    txt = raw.strip()
    if txt.startswith("["):
        try:
            items = json.loads(txt)
            if isinstance(items, list):
                return [str(x).strip()[:30] for x in items if str(x).strip()][:10]
        except Exception:
            pass
    return [x.strip()[:30] for x in txt.split(",") if x.strip()][:10]


def get_or_create_org_settings(s) -> OrgSetting:
    row = s.get(OrgSetting, 1)
    if not row:
        row = OrgSetting(id=1, recording_notice_enabled=False)
        s.add(row)
        s.commit()
        s.refresh(row)
    return row


class Reg(BaseModel):
    email: str = Field(pattern=EMAIL, max_length=200)
    name: str = Field("", max_length=100)
    password: str = Field(min_length=10, max_length=72)


class Login(BaseModel):
    email: str = Field(max_length=200)
    password: str = Field(max_length=72)


class OrgSettingIn(BaseModel):
    recording_notice_enabled: bool
    recording_notice_text: str = Field(max_length=500)
    retention_days: int = Field(0, ge=0, le=3650)


class ProfileIn(BaseModel):
    name: str | None = Field(default=None, max_length=100)
    default_language: str | None = Field(default=None, pattern="^(auto|ta|en|tanglish)$")
    recording_quality: str | None = Field(default=None, pattern="^(standard|high)$")
    default_speakers: int | None = Field(default=None, ge=2, le=6)
    summary_style: str | None = Field(default=None, pattern="^(short|standard|detailed)$")
    notifications_enabled: bool | None = None


class ChangePasswordIn(BaseModel):
    current_password: str = Field(max_length=72)
    new_password: str = Field(min_length=10, max_length=72)


class AdminCreateUserIn(BaseModel):
    email: str = Field(pattern=EMAIL, max_length=200)
    name: str = Field("", max_length=100)
    password: str = Field(min_length=10, max_length=72)
    role: str = Field("member", pattern="^(admin|member)$")


class AdminPatchUserIn(BaseModel):
    is_active: bool | None = None
    role: str | None = Field(default=None, pattern="^(admin|member)$")
    password: str | None = Field(default=None, min_length=10, max_length=72)


class BulkDeleteIn(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=200)


class SegmentEdit(BaseModel):
    id: str
    text: str | None = None
    speaker: str | None = None


class SegmentsPatchIn(BaseModel):
    segments: list[SegmentEdit] = Field(min_length=1)


class SpeakerMergeIn(BaseModel):
    source: str = Field(min_length=1, max_length=30)
    target: str = Field(min_length=1, max_length=30)


class SpeakerSplitIn(BaseModel):
    segment_ids: list[str] = Field(min_length=1)
    new_speaker: str | None = Field(default=None, max_length=30)


class SummaryRegenIn(BaseModel):
    section: str | None = None
    style: str | None = None


class SpeakerConfirmIn(BaseModel):
    speakers: dict[str, str]
    consent: bool = False
    save_profiles: bool = False
    regenerate_summary: bool = True


class RecordingPatchIn(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=120)
    tags: list[str] | None = None


class PreferencesIn(BaseModel):
    summary_style: str = Field(pattern="^(short|standard|detailed)$")


class ActionItemCreateIn(BaseModel):
    recording_id: str
    task: str = Field(min_length=1, max_length=500)
    owner: str = Field("", max_length=80)
    due_date: str = Field("", max_length=40)
    priority: str = Field("medium", pattern="^(low|medium|high)$")


class ActionItemPatchIn(BaseModel):
    task: str | None = Field(default=None, min_length=1, max_length=500)
    owner: str | None = Field(default=None, max_length=80)
    due_date: str | None = Field(default=None, max_length=40)
    priority: str | None = Field(default=None, pattern="^(low|medium|high)$")
    status: str | None = Field(default=None, pattern="^(pending|in_progress|done)$")


pub = lambda u: {
    "id": u.id,
    "email": u.email,
    "name": u.name,
    "role": u.role,
    "is_active": u.is_active,
    "summary_style": u.summary_style or "standard",
    "default_language": u.default_language or "auto",
    "recording_quality": u.recording_quality or "standard",
    "default_speakers": u.default_speakers or 2,
    "notifications_enabled": bool(u.notifications_enabled),
}
count = lambda s: s.scalar(select(func.count()).select_from(User))


@app.get("/api/auth/status")
def status(s=Depends(db)):
    return {"needsSetup": count(s) == 0, "signupOpen": os.environ.get("ALLOW_SIGNUP") == "true"}


@app.post("/api/auth/register", status_code=201)
def register(d: Reg, req: Request, s=Depends(db)):
    n = count(s)
    if n and os.environ.get("ALLOW_SIGNUP") != "true":
        raise HTTPException(403, "Sign-up is closed")
    if len(d.password.encode()) > 72:
        raise HTTPException(422, "Password is too long")
    u = User(
        email=d.email.lower(),
        name=d.name.strip(),
        password_hash=sec.hash_pw(d.password),
        role="admin" if n == 0 else "member",
    )
    s.add(u)
    try:
        s.flush()
        log_audit(s, "auth.register", user=u, target_type="user", target_id=u.id, ip=client_ip(req))
        s.commit()
    except IntegrityError:
        s.rollback()
        raise HTTPException(409, "Email already registered")
    return {"token": sec.token(u.id), "user": pub(u)}


@app.post("/api/auth/login")
def login(d: Login, req: Request, s=Depends(db)):
    ip = client_ip(req)
    email = d.email.lower()
    key = (email, ip)
    sec.check_attempts(key)
    u = s.scalar(select(User).where(User.email == email))
    if not u or not sec.check_pw(d.password, u.password_hash):
        sec.fail(key)
        log_audit(s, "auth.login_failed", user_email=email, ip=ip)
        s.commit()
        raise HTTPException(401, "Wrong email or password")
    if not u.is_active:
        log_audit(s, "auth.login_disabled", user=u, ip=ip)
        s.commit()
        raise HTTPException(403, "Account is disabled")
    sec.reset(key)
    log_audit(s, "auth.login", user=u, target_type="user", target_id=u.id, ip=ip)
    s.commit()
    return {"token": sec.token(u.id), "user": pub(u)}


@app.get("/api/auth/me")
def me(u=Depends(user)):
    return pub(u)


@app.post("/api/auth/refresh")
def refresh_token(u=Depends(user)):
    return {"token": sec.token(u.id), "user": pub(u)}


@app.post("/api/auth/logout")
def logout(req: Request, tok=Depends(bearer), u=Depends(user), s=Depends(db)):
    if tok:
        payload = sec.decode_payload(tok.credentials)
        if payload and payload.get("jti"):
            sec.revoke_token(payload["jti"], payload.get("exp", time.time()))
    log_audit(s, "auth.logout", user=u, target_type="user", target_id=u.id, ip=client_ip(req))
    s.commit()
    return {"ok": True}


@app.patch("/api/auth/preferences")
def update_preferences(d: PreferencesIn, req: Request, u=Depends(user), s=Depends(db)):
    u.summary_style = d.summary_style
    log_audit(s, "auth.preferences_update", user=u, target_type="user", target_id=u.id, ip=client_ip(req))
    s.commit()
    return pub(u)


@app.patch("/api/auth/profile")
def update_profile(d: ProfileIn, req: Request, u=Depends(user), s=Depends(db)):
    if d.name is not None:
        u.name = d.name.strip()
    if d.default_language is not None:
        u.default_language = d.default_language
    if d.recording_quality is not None:
        u.recording_quality = d.recording_quality
    if d.default_speakers is not None:
        u.default_speakers = d.default_speakers
    if d.summary_style is not None:
        u.summary_style = d.summary_style
    if d.notifications_enabled is not None:
        u.notifications_enabled = d.notifications_enabled
    log_audit(s, "auth.profile_update", user=u, target_type="user", target_id=u.id, ip=client_ip(req))
    s.commit()
    return pub(u)


@app.post("/api/auth/change-password")
def change_password(d: ChangePasswordIn, req: Request, u=Depends(user), s=Depends(db)):
    if not sec.check_pw(d.current_password, u.password_hash):
        raise HTTPException(401, "Current password is incorrect")
    u.password_hash = sec.hash_pw(d.new_password)
    log_audit(s, "auth.password_change", user=u, target_type="user", target_id=u.id, ip=client_ip(req))
    s.commit()
    return {"ok": True}


@app.get("/api/settings/org")
def get_org_settings(u=Depends(user), s=Depends(db)):
    row = get_or_create_org_settings(s)
    return {
        "recording_notice_enabled": row.recording_notice_enabled,
        "recording_notice_text": row.recording_notice_text,
        "retention_days": row.retention_days,
    }


@app.patch("/api/admin/settings/org")
def update_org_settings(d: OrgSettingIn, req: Request, u=Depends(require_admin), s=Depends(db)):
    row = get_or_create_org_settings(s)
    row.recording_notice_enabled = d.recording_notice_enabled
    row.recording_notice_text = d.recording_notice_text.strip() or row.recording_notice_text
    row.retention_days = d.retention_days
    log_audit(s, "admin.org_settings_update", user=u, target_type="org_settings", target_id="1", ip=client_ip(req))
    s.commit()
    return {
        "recording_notice_enabled": row.recording_notice_enabled,
        "recording_notice_text": row.recording_notice_text,
        "retention_days": row.retention_days,
    }


@app.get("/api/dashboard")
def dashboard(u=Depends(user), s=Depends(db)):
    recs = list(s.scalars(select(Recording).where(Recording.owner_id == u.id).order_by(Recording.created.desc())))
    actions = list(
        s.execute(
            select(ActionItem, Recording.title)
            .join(Recording, ActionItem.recording_id == Recording.id)
            .where(ActionItem.owner_id == u.id, ActionItem.status != "done")
            .order_by(ActionItem.created.desc())
        ).all()
    )
    status_counts = {"Done": 0, "Processing": 0, "Failed": 0, "Saved": 0}
    daily: dict[str, dict] = {}
    total_secs = 0.0
    for r in recs:
        total_secs += float(r.duration or 0)
        status_counts[r.status] = status_counts.get(r.status, 0) + 1
        day = time.strftime("%Y-%m-%d", time.localtime(r.created))
        if day not in daily:
            daily[day] = {"date": day, "recordings": 0, "minutes": 0.0}
        daily[day]["recordings"] += 1
        daily[day]["minutes"] = round(daily[day]["minutes"] + float(r.duration or 0) / 60.0, 1)

    activity = [daily[k] for k in sorted(daily.keys())[-14:]]
    status_chart = [{"name": k, "value": v} for k, v in status_counts.items() if v > 0]
    failed_jobs = [out(r, False) for r in recs if r.status == "Failed"][:10]
    recent = [out(r, False) for r in recs[:6]]
    open_actions = [_action_out(a, title) for a, title in actions[:10]]
    return {
        "totals": {
            "recordings": len(recs),
            "hours": round(total_secs / 3600.0, 2),
            "openActions": len(actions),
            "failed": status_counts.get("Failed", 0),
        },
        "recent": recent,
        "activity": activity,
        "statusChart": status_chart,
        "failedJobs": failed_jobs,
        "openActions": open_actions,
    }


@app.get("/api/analytics")
def analytics(u=Depends(user), s=Depends(db)):
    recs = list(s.scalars(select(Recording).where(Recording.owner_id == u.id).order_by(Recording.created.asc())))
    over_time: dict[str, dict] = {}
    dur_buckets = {"< 5m": 0, "5-15m": 0, "15-30m": 0, "30m+": 0}
    speakers_dist: dict[str, int] = {}
    langs_dist: dict[str, int] = {}

    for r in recs:
        day = time.strftime("%Y-%m-%d", time.localtime(r.created))
        if day not in over_time:
            over_time[day] = {"date": day, "count": 0, "hours": 0.0}
        over_time[day]["count"] += 1
        over_time[day]["hours"] = round(over_time[day]["hours"] + float(r.duration or 0) / 3600.0, 2)

        mins = float(r.duration or 0) / 60.0
        if mins < 5:
            dur_buckets["< 5m"] += 1
        elif mins < 15:
            dur_buckets["5-15m"] += 1
        elif mins < 30:
            dur_buckets["15-30m"] += 1
        else:
            dur_buckets["30m+"] += 1

        sp_cnt = len({x.speaker for x in r.segments}) or r.num_speakers
        sp_key = f"{sp_cnt} speakers"
        speakers_dist[sp_key] = speakers_dist.get(sp_key, 0) + 1

        lang = r.language_hint or "auto"
        langs_dist[lang] = langs_dist.get(lang, 0) + 1

    return {
        "usageOverTime": list(over_time.values())[-30:],
        "durationDistribution": [{"name": k, "count": v} for k, v in dur_buckets.items()],
        "speakerCounts": [{"name": k, "count": v} for k, v in sorted(speakers_dist.items())],
        "languages": [{"name": k, "count": v} for k, v in sorted(langs_dist.items())],
    }


@app.get("/api/admin/users")
def admin_list_users(u=Depends(require_admin), s=Depends(db)):
    return [pub(x) for x in s.scalars(select(User).order_by(User.created.asc()))]


@app.post("/api/admin/users", status_code=201)
def admin_create_user(d: AdminCreateUserIn, req: Request, u=Depends(require_admin), s=Depends(db)):
    new_u = User(
        email=d.email.lower(),
        name=d.name.strip(),
        password_hash=sec.hash_pw(d.password),
        role=d.role,
        is_active=True,
    )
    s.add(new_u)
    try:
        s.flush()
        log_audit(s, "admin.user_create", user=u, target_type="user", target_id=new_u.id, ip=client_ip(req))
        s.commit()
    except IntegrityError:
        s.rollback()
        raise HTTPException(409, "Email already registered")
    return pub(new_u)


@app.patch("/api/admin/users/{uid}")
def admin_patch_user(uid: str, d: AdminPatchUserIn, req: Request, u=Depends(require_admin), s=Depends(db)):
    target = s.get(User, uid)
    if not target:
        raise HTTPException(404, "User not found")
    if d.is_active is not None:
        if target.id == u.id and not d.is_active:
            raise HTTPException(400, "Cannot disable your own account")
        target.is_active = d.is_active
    if d.role is not None:
        if target.id == u.id and d.role != "admin":
            raise HTTPException(400, "Cannot remove your own admin role")
        target.role = d.role
    if d.password is not None:
        target.password_hash = sec.hash_pw(d.password)
    log_audit(s, "admin.user_update", user=u, target_type="user", target_id=target.id, ip=client_ip(req))
    s.commit()
    return pub(target)


@app.get("/api/admin/audit-logs")
def admin_audit_logs(
    action: str = Query("", max_length=80),
    limit: int = Query(100, ge=1, le=500),
    u=Depends(require_admin),
    s=Depends(db),
):
    stmt = select(AuditLog).order_by(AuditLog.created.desc()).limit(limit)
    if action.strip():
        stmt = select(AuditLog).where(AuditLog.action.contains(action.strip())).order_by(AuditLog.created.desc()).limit(limit)
    return [
        {
            "id": a.id,
            "created": a.created,
            "user_email": a.user_email,
            "action": a.action,
            "target_type": a.target_type,
            "target_id": a.target_id,
            "ip": a.ip,
            "detail": a.detail,
        }
        for a in s.scalars(stmt)
    ]


@app.get("/api/admin/usage")
def admin_usage(u=Depends(require_admin), s=Depends(db)):
    users = list(s.scalars(select(User).order_by(User.email.asc())))
    recs = list(s.scalars(select(Recording)))
    by_owner: dict[str, dict] = {x.id: {"id": x.id, "email": x.email, "name": x.name, "role": x.role, "recordings": 0, "hours": 0.0} for x in users}
    for r in recs:
        if r.owner_id in by_owner:
            by_owner[r.owner_id]["recordings"] += 1
            by_owner[r.owner_id]["hours"] = round(by_owner[r.owner_id]["hours"] + float(r.duration or 0) / 3600.0, 2)
    return list(by_owner.values())


@app.get("/api/admin/providers")
def admin_providers(u=Depends(require_admin)):
    return {
        "stt": {
            "provider": os.environ.get("STT_PROVIDER", "sarvam"),
            "model": os.environ.get("SARVAM_MODEL", "saaras:v3"),
            "configured": bool(os.environ.get("SARVAM_API_KEY")),
        },
        "llm": {
            "provider": os.environ.get("LLM_PROVIDER", "gemini"),
            "model": os.environ.get("GEMINI_MODEL", ""),
            "configured": bool(os.environ.get("GEMINI_API_KEY") and os.environ.get("GEMINI_MODEL")),
        },
    }


def run_retention_cleanup(s, actor: User | None = None, ip: str = "") -> int:
    org = get_or_create_org_settings(s)
    if not org.retention_days or org.retention_days <= 0:
        return 0
    cutoff = time.time() - (org.retention_days * 86400)
    old_recs = list(s.scalars(select(Recording).where(Recording.created < cutoff)))
    if not old_recs:
        return 0
    storage = get_storage()
    for r in old_recs:
        storage.delete(r.audio)
        s.delete(r)
    log_audit(
        s,
        "system.retention_cleanup",
        user=actor,
        target_type="recording",
        ip=ip,
        detail=f"deleted={len(old_recs)}",
    )
    s.commit()
    return len(old_recs)


@app.post("/api/admin/retention/run")
def trigger_retention_cleanup(req: Request, u=Depends(require_admin), s=Depends(db)):
    deleted = run_retention_cleanup(s, actor=u, ip=client_ip(req))
    return {"deleted": deleted}


def own(s, rid, u):
    r = s.get(Recording, rid)
    if not r or r.owner_id != u.id:
        raise HTTPException(404, "Recording not found")
    return r


def _segs_list(r: Recording) -> list[dict]:
    return [
        {"id": f"s{x.idx + 1}", "speaker": x.speaker, "start": x.start, "end": x.end, "text": x.text}
        for x in r.segments
    ]


def _unsupported_count(summary_data: dict | None) -> int:
    if not isinstance(summary_data, dict):
        return 0
    total = 0
    for k in ("keyPoints", "decisions", "datesAndNumbers", "openQuestions", "actionItems"):
        for item in summary_data.get(k) or []:
            if isinstance(item, dict) and item.get("unsupported"):
                total += 1
    for sp in summary_data.get("speakerSummaries") or []:
        if isinstance(sp, dict):
            for p in sp.get("points") or []:
                if isinstance(p, dict) and p.get("unsupported"):
                    total += 1
    return total


def out(r, full=True):
    d = {
        "id": r.id,
        "title": r.title,
        "created": r.created,
        "duration": r.duration,
        "status": r.status,
        "error": r.error,
        "num_speakers": r.num_speakers,
        "speakerCount": len({x.speaker for x in r.segments}),
        "tags": r.tags or [],
        "language_hint": r.language_hint or "auto",
    }
    if full:
        segs = _segs_list(r)
        sum_data = grounding.verify_summary(r.summary.data, segs) if r.summary else None
        d.update(
            segments=segs,
            summary=sum_data,
            diarizationCheck=(r.summary.data or {}).get("_diarizationCheck") if r.summary else None,
            speakers={x.key: x.name for x in r.speakers},
            speakerMatches=[
                {
                    "key": x.key,
                    "name": x.name,
                    "confidence": x.confidence,
                    "matched_profile_id": x.matched_profile_id,
                    "confirmed": x.confirmed,
                }
                for x in r.speakers
            ],
        )
    else:
        sum_data = r.summary.data if r.summary else None
        d["preview"] = (sum_data or {}).get("summary", "")[:160]
        d["unsupportedCount"] = _unsupported_count(sum_data)
    return d


@app.post("/api/recordings", status_code=201)
def upload(
    req: Request,
    file: UploadFile = File(...),
    duration: float = Form(0),
    num_speakers: int | None = Form(None, ge=1, le=20),
    title: str = Form(""),
    tags: str = Form(""),
    language_hint: str = Form("auto"),
    u=Depends(user),
    s=Depends(db),
):
    ext = TYPES.get((file.content_type or "").split(";")[0])
    if not ext:
        raise HTTPException(415, "Audio files only")
    data = file.file.read(MAX_BYTES + 1)
    if not data:
        raise HTTPException(422, "The recording is empty")
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "Recording is larger than 200 MB")
    lang = language_hint.strip().lower()
    if lang not in VALID_LANGS:
        lang = "auto"
    r = Recording(
        owner_id=u.id,
        title=title.strip()[:120] or time.strftime("Recording %d %b %Y %H:%M"),
        duration=duration,
        num_speakers=num_speakers or 0,
        tags=parse_tags(tags),
        language_hint=lang,
        audio="",
    )
    s.add(r)
    s.flush()
    r.audio = r.id + ext
    try:
        get_storage().save(r.audio, data)
    except (StorageError, OSError, NotImplementedError) as exc:
        logger.exception("Audio upload failed for %s", r.id)
        raise HTTPException(503, "Audio storage unavailable") from exc
    log_audit(s, "recording.upload", user=u, target_type="recording", target_id=r.id, ip=client_ip(req))
    s.commit()
    return {"id": r.id}


def sync_action_items(s, r: Recording, verified_summary: dict) -> None:
    for existing in list(r.action_items):
        s.delete(existing)
    s.flush()
    now = time.time()
    for item in verified_summary.get("actionItems") or []:
        if not isinstance(item, dict) or not item.get("task"):
            continue
        s.add(
            ActionItem(
                recording_id=r.id,
                owner_id=r.owner_id,
                task=str(item.get("task") or ""),
                owner=str(item.get("owner") or "")[:80],
                due_date=str(item.get("dueDate") or "")[:40],
                priority=str(item.get("priority") or "medium") if str(item.get("priority") or "") in VALID_PRIORITIES else "medium",
                status="pending",
                sources=list(item.get("sources") or []),
                unsupported=bool(item.get("unsupported", False)),
                created=now,
                updated=now,
            )
        )


def run(rid, reprocess: bool = False):
    with Session() as s:
        r = s.get(Recording, rid)
        if r is None:
            return
        try:
            if reprocess or not r.segments:
                storage = get_storage()
                with storage.as_local_file(r.audio) as audio_path:
                    ns = None if reprocess else (r.num_speakers if r.num_speakers and r.num_speakers > 0 else None)
                    try:
                        segs = providers.transcribe(audio_path, ns, language_hint=r.language_hint)
                    except TypeError:
                        segs = providers.transcribe(audio_path, ns)

                    # Only replace existing segments after transcription succeeds
                    if reprocess:
                        for old_seg in list(r.segments):
                            s.delete(old_seg)
                        s.flush()
                    r.segments = [
                        Segment(idx=i, speaker=x["speaker"], start=x["start"], end=x["end"], text=x["text"])
                        for i, x in enumerate(segs)
                    ]
                    s.commit()

                    # Auto-match speakers against consented voice profiles
                    if reprocess or not r.speakers:
                        embs = speaker_id.extract_speaker_embeddings(audio_path, segs)
                        seg_embs = speaker_id.extract_segment_embeddings(audio_path, segs)
                        profiles = list(
                            s.scalars(
                                select(VoiceProfile).where(
                                    VoiceProfile.owner_id == r.owner_id,
                                    VoiceProfile.consent_given.is_(True),
                                )
                            )
                        )
                        diar_check = speaker_id.compare_diarization(segs, seg_embs, profiles=profiles) if seg_embs else None
                        if embs:
                            matches = speaker_id.match_speakers(embs, profiles)
                            existing_confirmed = {
                                x.key: x for x in r.speakers if x.confirmed and x.name and not x.name.startswith("Unknown Speaker")
                            }
                            for old_sp in list(r.speakers):
                                s.delete(old_sp)
                            s.flush()
                            for sp_key, info in matches.items():
                                # Preserve user-confirmed speaker name if automatic recognition is uncertain
                                if info["profile_id"] is None and sp_key in existing_confirmed:
                                    prev = existing_confirmed[sp_key]
                                    s.add(
                                        SpeakerName(
                                            recording_id=r.id,
                                            key=sp_key,
                                            name=prev.name,
                                            confidence=info["confidence"],
                                            matched_profile_id=prev.matched_profile_id,
                                            confirmed=True,
                                        )
                                    )
                                else:
                                    s.add(
                                        SpeakerName(
                                            recording_id=r.id,
                                            key=sp_key,
                                            name=info["name"],
                                            confidence=info["confidence"],
                                            matched_profile_id=info["profile_id"],
                                            confirmed=False,
                                        )
                                    )
                            s.commit()

            segs = _segs_list(r)
            owner_user = s.get(User, r.owner_id)
            style = (owner_user.summary_style if owner_user else "standard") or "standard"
            names = {x.key: x.name for x in r.speakers if x.name and not x.name.startswith("Unknown Speaker")}
            try:
                raw_sum = providers.summarize(segs, names, style=style)
            except TypeError:
                raw_sum = providers.summarize(segs, names)
            data = grounding.verify_summary(raw_sum, segs)
            if "diar_check" in locals() and diar_check:
                data["_diarizationCheck"] = diar_check
            elif r.summary and isinstance(r.summary.data, dict) and r.summary.data.get("_diarizationCheck"):
                data["_diarizationCheck"] = r.summary.data["_diarizationCheck"]
            if r.summary:
                r.summary.data, r.summary.created = data, time.time()
            else:
                r.summary = Summary(data=data, model=os.environ.get("GEMINI_MODEL", ""))
            sync_action_items(s, r, data)
            r.status, r.error = "Done", None
            s.commit()
            return
        except AudioMissing:
            error = MISSING_AUDIO
        except providers.ProviderError as e:
            error = str(e)
        except Exception as e:
            logger.exception("Processing failed for %s", rid)
            error = f"Unexpected error ({type(e).__name__})."
        s.rollback()
        s.execute(update(Recording).where(Recording.id == rid, Recording.status == "Processing")
                  .values(status="Failed", error=error))
        s.commit()


@app.post("/api/recordings/{rid}/process", status_code=202)
def process(rid: str, req: Request, bg: BackgroundTasks, u=Depends(user), s=Depends(db)):
    r = own(s, rid, u)
    if r.status == "Processing":
        raise HTTPException(409, "Already processing")
    r.status, r.error = "Processing", None
    log_audit(s, "recording.process", user=u, target_type="recording", target_id=r.id, ip=client_ip(req))
    s.commit()
    bg.add_task(run, rid, False)
    return {"status": "Processing"}


@app.post("/api/recordings/{rid}/reprocess", status_code=202)
def reprocess_recording(rid: str, req: Request, bg: BackgroundTasks, u=Depends(user), s=Depends(db)):
    r = own(s, rid, u)
    if r.status == "Processing":
        raise HTTPException(409, "Already processing")
    r.status, r.error = "Processing", None
    log_audit(s, "recording.reprocess", user=u, target_type="recording", target_id=r.id, ip=client_ip(req))
    s.commit()
    bg.add_task(run, rid, True)
    return {"status": "Processing"}


@app.patch("/api/recordings/{rid}")
def update_recording(rid: str, d: RecordingPatchIn, req: Request, u=Depends(user), s=Depends(db)):
    r = own(s, rid, u)
    if d.title is not None:
        r.title = d.title.strip()[:120]
    if d.tags is not None:
        r.tags = [str(x).strip()[:30] for x in d.tags if str(x).strip()][:10]
    log_audit(s, "recording.rename", user=u, target_type="recording", target_id=r.id, ip=client_ip(req))
    s.commit()
    return out(r, False)


@app.get("/api/recordings")
def listing(
    q: str = Query("", max_length=120),
    status_filter: str = Query("", alias="status"),
    tag: str = Query("", max_length=40),
    speakers: int | None = Query(None, ge=1, le=20),
    date_from: float | None = Query(None),
    date_to: float | None = Query(None),
    sort: str = Query("created"),
    order: str = Query("desc"),
    page: int | None = Query(None, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    u=Depends(user),
    s=Depends(db),
):
    rows = list(s.scalars(select(Recording).where(Recording.owner_id == u.id)))
    items = [out(r, False) for r in rows]

    if q.strip():
        ql = q.strip().lower()
        items = [
            x
            for x in items
            if ql in x["title"].lower()
            or ql in x["preview"].lower()
            or any(ql in t.lower() for t in x["tags"])
        ]
    if status_filter:
        items = [x for x in items if x["status"].lower() == status_filter.lower()]
    if tag:
        tl = tag.strip().lower()
        items = [x for x in items if any(t.lower() == tl for t in x["tags"])]
    if speakers is not None:
        items = [x for x in items if x["speakerCount"] == speakers or x["num_speakers"] == speakers]
    if date_from is not None:
        items = [x for x in items if x["created"] >= date_from]
    if date_to is not None:
        items = [x for x in items if x["created"] <= date_to]

    reverse = order.lower() != "asc"
    sort_key = sort if sort in ("created", "duration", "title", "status") else "created"
    items.sort(key=lambda x: (x[sort_key].lower() if isinstance(x[sort_key], str) else x[sort_key]), reverse=reverse)

    if page is not None:
        total = len(items)
        start = (page - 1) * page_size
        return {"items": items[start : start + page_size], "total": total, "page": page, "page_size": page_size}
    return items


@app.post("/api/recordings/bulk-delete")
def bulk_delete(d: BulkDeleteIn, req: Request, u=Depends(user), s=Depends(db)):
    storage = get_storage()
    deleted = 0
    for rid in d.ids:
        r = s.get(Recording, rid)
        if r and r.owner_id == u.id:
            storage.delete(r.audio)
            s.delete(r)
            deleted += 1
    log_audit(
        s,
        "recording.bulk_delete",
        user=u,
        target_type="recording",
        ip=client_ip(req),
        detail=f"deleted={deleted}",
    )
    s.commit()
    return {"deleted": deleted}


@app.get("/api/recordings/{rid}")
def one(rid: str, u=Depends(user), s=Depends(db)):
    return out(own(s, rid, u))


@app.get("/api/recordings/{rid}/audio")
def audio(rid: str, u=Depends(user), s=Depends(db)):
    r = own(s, rid, u)
    try:
        storage = get_storage()
        if isinstance(storage, LocalStorage):
            with storage.as_local_file(r.audio) as path:
                return FileResponse(path, stat_result=path.stat())
        return Response(content=storage.read(r.audio), media_type="application/octet-stream")
    except (AudioMissing, FileNotFoundError) as exc:
        logger.warning("Missing recording audio rid=%s key=%r", rid, r.audio)
        raise HTTPException(404, MISSING_AUDIO) from exc
    except (StorageError, OSError, NotImplementedError) as exc:
        logger.exception("Audio playback failed for %s", rid)
        raise HTTPException(503, "Audio storage unavailable") from exc


@app.patch("/api/recordings/{rid}/segments")
def edit_segments(rid: str, d: SegmentsPatchIn, req: Request, u=Depends(user), s=Depends(db)):
    r = own(s, rid, u)
    seg_by_id = {f"s{x.idx + 1}": x for x in r.segments}
    for edit in d.segments:
        seg = seg_by_id.get(edit.id)
        if not seg:
            raise HTTPException(404, f"Segment {edit.id} not found")
        if edit.text is not None:
            seg.text = edit.text.strip()
        if edit.speaker is not None and edit.speaker.strip():
            seg.speaker = edit.speaker.strip()[:30]
    if r.summary:
        r.summary.data = grounding.verify_summary(r.summary.data, _segs_list(r))
    log_audit(s, "recording.segments_update", user=u, target_type="recording", target_id=r.id, ip=client_ip(req))
    s.commit()
    s.refresh(r)
    return out(r, True)


@app.patch("/api/recordings/{rid}/speakers")
def rename(rid: str, names: dict[str, str], req: Request, u=Depends(user), s=Depends(db)):
    r = own(s, rid, u)
    clean = {k[:30]: v.strip()[:60] for k, v in names.items() if v.strip()}
    for x in list(r.speakers):
        s.delete(x)
    s.flush()
    s.add_all([SpeakerName(recording_id=rid, key=k, name=v) for k, v in clean.items()])
    log_audit(s, "recording.speakers_update", user=u, target_type="recording", target_id=r.id, ip=client_ip(req))
    s.commit()
    return clean


@app.post("/api/recordings/{rid}/speakers/confirm")
def confirm_speakers(rid: str, d: SpeakerConfirmIn, req: Request, u=Depends(user), s=Depends(db)):
    r = own(s, rid, u)
    clean = {k[:30]: v.strip()[:60] for k, v in d.speakers.items() if v.strip()}
    existing_map = {x.key: x for x in r.speakers}
    for x in list(r.speakers):
        s.delete(x)
    s.flush()
    for k, v in clean.items():
        prev = existing_map.get(k)
        s.add(
            SpeakerName(
                recording_id=rid,
                key=k,
                name=v,
                confidence=prev.confidence if prev else None,
                matched_profile_id=prev.matched_profile_id if prev else None,
                confirmed=True,
            )
        )
    s.flush()

    saved_profiles = 0
    if d.consent and d.save_profiles and r.segments:
        segs = _segs_list(r)
        with get_storage().as_local_file(r.audio) as audio_path:
            embs = speaker_id.extract_speaker_embeddings(audio_path, segs)
        now = time.time()
        for sp_key, sp_name in clean.items():
            if not sp_name or sp_name.startswith("Unknown Speaker"):
                continue
            emb = embs.get(sp_key)
            if not emb:
                continue
            existing_prof = s.scalar(
                select(VoiceProfile).where(VoiceProfile.owner_id == u.id, VoiceProfile.name == sp_name)
            )
            if existing_prof:
                existing_prof.embedding = speaker_id.merge_embeddings(
                    existing_prof.embedding, emb, existing_prof.sample_count
                )
                existing_prof.sample_count += 1
                existing_prof.consent_given = True
                existing_prof.consent_timestamp = now
                existing_prof.updated = now
                s.add(VoiceProfileSample(profile_id=existing_prof.id, recording_id=r.id, embedding=emb, created=now))
                # Keep up to 10 most recent samples per profile
                if len(existing_prof.samples) > 10:
                    for old_samp in sorted(existing_prof.samples, key=lambda x: x.created)[:-10]:
                        s.delete(old_samp)
            else:
                prof = VoiceProfile(
                    owner_id=u.id,
                    name=sp_name,
                    embedding=emb,
                    sample_count=1,
                    consent_given=True,
                    consent_timestamp=now,
                    created=now,
                    updated=now,
                )
                s.add(prof)
                s.flush()
                s.add(VoiceProfileSample(profile_id=prof.id, recording_id=r.id, embedding=emb, created=now))
            saved_profiles += 1
        if saved_profiles:
            log_audit(
                s,
                "voice_profile.enroll",
                user=u,
                target_type="recording",
                target_id=r.id,
                ip=client_ip(req),
                detail=f"profiles={saved_profiles}",
            )

    if d.regenerate_summary and r.segments:
        segs = _segs_list(r)
        names = {k: v for k, v in clean.items() if v and not v.startswith("Unknown Speaker")}
        try:
            raw_sum = providers.summarize(segs, names, style=u.summary_style or "standard")
            verified = grounding.verify_summary(raw_sum, segs)
            if r.summary:
                r.summary.data = verified
                r.summary.created = time.time()
            else:
                r.summary = Summary(data=verified, model=os.environ.get("GEMINI_MODEL", ""))
            sync_action_items(s, r, verified)
            r.status, r.error = "Done", None
        except providers.ProviderError as e:
            r.error = str(e)

    log_audit(s, "recording.speakers_confirm", user=u, target_type="recording", target_id=r.id, ip=client_ip(req))
    s.commit()
    s.refresh(r)
    return out(r, True)


@app.get("/api/voice-profiles")
def list_voice_profiles(u=Depends(user), s=Depends(db)):
    rows = s.scalars(
        select(VoiceProfile).where(VoiceProfile.owner_id == u.id).order_by(VoiceProfile.name.asc())
    )
    return [
        {
            "id": p.id,
            "name": p.name,
            "sample_count": p.sample_count,
            "consent_given": p.consent_given,
            "consent_timestamp": p.consent_timestamp,
            "created": p.created,
            "updated": p.updated,
        }
        for p in rows
    ]


@app.delete("/api/voice-profiles/{pid}", status_code=204)
def delete_voice_profile(pid: str, req: Request, u=Depends(user), s=Depends(db)):
    p = s.get(VoiceProfile, pid)
    if not p or p.owner_id != u.id:
        raise HTTPException(404, "Voice profile not found")
    log_audit(s, "voice_profile.delete", user=u, target_type="voice_profile", target_id=p.id, ip=client_ip(req))
    s.delete(p)
    s.commit()


@app.post("/api/recordings/{rid}/speakers/merge")
def merge_speakers(rid: str, d: SpeakerMergeIn, req: Request, u=Depends(user), s=Depends(db)):
    r = own(s, rid, u)
    if d.source == d.target:
        raise HTTPException(400, "Source and target speakers must differ")
    changed = 0
    for seg in r.segments:
        if seg.speaker == d.source:
            seg.speaker = d.target
            changed += 1
    if not changed:
        raise HTTPException(404, "Source speaker not found")
    for sp in list(r.speakers):
        if sp.key == d.source:
            s.delete(sp)
    log_audit(
        s,
        "recording.speakers_merge",
        user=u,
        target_type="recording",
        target_id=r.id,
        ip=client_ip(req),
        detail=f"{d.source}->{d.target}",
    )
    s.commit()
    s.refresh(r)
    return out(r, True)


@app.post("/api/recordings/{rid}/speakers/split")
def split_speaker(rid: str, d: SpeakerSplitIn, req: Request, u=Depends(user), s=Depends(db)):
    r = own(s, rid, u)
    existing = {seg.speaker for seg in r.segments}
    new_label = (d.new_speaker or "").strip()[:30]
    if not new_label:
        idx = len(existing) + 1
        while f"Speaker {idx}" in existing:
            idx += 1
        new_label = f"Speaker {idx}"
    seg_by_id = {f"s{x.idx + 1}": x for x in r.segments}
    for sid in d.segment_ids:
        seg = seg_by_id.get(sid)
        if not seg:
            raise HTTPException(404, f"Segment {sid} not found")
        seg.speaker = new_label
    log_audit(
        s,
        "recording.speakers_split",
        user=u,
        target_type="recording",
        target_id=r.id,
        ip=client_ip(req),
        detail=f"new={new_label}",
    )
    s.commit()
    s.refresh(r)
    return out(r, True)


@app.patch("/api/recordings/{rid}/summary")
def update_summary(rid: str, body: dict, req: Request, u=Depends(user), s=Depends(db)):
    r = own(s, rid, u)
    if not r.segments:
        raise HTTPException(400, "No transcript available")
    merged = dict(r.summary.data) if r.summary else {}
    for k, v in body.items():
        if k in VALID_SECTIONS:
            merged[k] = v
    verified = grounding.verify_summary(merged, _segs_list(r))
    if r.summary:
        r.summary.data = verified
        r.summary.created = time.time()
    else:
        r.summary = Summary(data=verified, model=os.environ.get("GEMINI_MODEL", ""))
    if "actionItems" in body:
        sync_action_items(s, r, verified)
    log_audit(s, "recording.summary_update", user=u, target_type="recording", target_id=r.id, ip=client_ip(req))
    s.commit()
    s.refresh(r)
    return out(r, True)


@app.post("/api/recordings/{rid}/summary/regenerate")
def regenerate_summary(rid: str, d: SummaryRegenIn, req: Request, u=Depends(user), s=Depends(db)):
    r = own(s, rid, u)
    if not r.segments:
        raise HTTPException(400, "Transcript is required before generating a summary")
    if d.section and d.section not in VALID_SECTIONS:
        raise HTTPException(400, "Invalid summary section")
    style = (d.style or u.summary_style or "standard").lower()
    if style not in VALID_STYLES:
        style = "standard"
    segs = _segs_list(r)
    names = {x.key: x.name for x in r.speakers}
    try:
        try:
            partial = providers.summarize(segs, names, section=d.section, style=style)
        except TypeError:
            partial = providers.summarize(segs, names, section=d.section) if d.section else providers.summarize(segs, names)
    except providers.ProviderError as e:
        raise HTTPException(502, str(e))
    merged = dict(r.summary.data) if r.summary else {}
    if d.section:
        if d.section in partial:
            merged[d.section] = partial[d.section]
    else:
        merged = partial
    verified = grounding.verify_summary(merged, segs)
    if r.summary:
        r.summary.data = verified
        r.summary.created = time.time()
    else:
        r.summary = Summary(data=verified, model=os.environ.get("GEMINI_MODEL", ""))
    if d.section is None or d.section == "actionItems":
        sync_action_items(s, r, verified)
    r.status, r.error = "Done", None
    log_audit(
        s,
        "recording.summary_regenerate",
        user=u,
        target_type="recording",
        target_id=r.id,
        ip=client_ip(req),
        detail=d.section or "all",
    )
    s.commit()
    s.refresh(r)
    return out(r, True)


@app.get("/api/recordings/{rid}/export")
def export_recording(rid: str, format: str = Query("txt", pattern="^(txt|docx|pdf)$"), u=Depends(user), s=Depends(db)):
    r = own(s, rid, u)
    data = out(r, True)
    safe_name = "".join(c if c.isalnum() or c in "-_ " else "_" for c in r.title).strip() or "meeting"
    if format == "txt":
        content = exports.export_txt(data).encode("utf-8")
        return Response(
            content=content,
            media_type="text/plain; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{safe_name}.txt"'},
        )
    if format == "docx":
        content = exports.export_docx(data)
        return Response(
            content=content,
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={"Content-Disposition": f'attachment; filename="{safe_name}.docx"'},
        )
    content = exports.export_pdf(data)
    return Response(
        content=content,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}.pdf"'},
    )


def _action_out(a: ActionItem, rec_title: str = "") -> dict:
    return {
        "id": a.id,
        "recording_id": a.recording_id,
        "recording_title": rec_title,
        "task": a.task,
        "owner": a.owner,
        "due_date": a.due_date,
        "priority": a.priority,
        "status": a.status,
        "sources": a.sources or [],
        "unsupported": a.unsupported,
        "created": a.created,
        "updated": a.updated,
    }


@app.get("/api/action-items")
def list_action_items(
    status_filter: str = Query("", alias="status"),
    priority: str = Query(""),
    owner: str = Query(""),
    recording_id: str = Query(""),
    q: str = Query("", max_length=120),
    u=Depends(user),
    s=Depends(db),
):
    rows = s.execute(
        select(ActionItem, Recording.title)
        .join(Recording, ActionItem.recording_id == Recording.id)
        .where(ActionItem.owner_id == u.id)
        .order_by(ActionItem.created.desc())
    ).all()
    items = [_action_out(a, title) for a, title in rows]
    if status_filter:
        items = [x for x in items if x["status"] == status_filter]
    if priority:
        items = [x for x in items if x["priority"] == priority]
    if owner.strip():
        ol = owner.strip().lower()
        items = [x for x in items if ol in x["owner"].lower()]
    if recording_id:
        items = [x for x in items if x["recording_id"] == recording_id]
    if q.strip():
        ql = q.strip().lower()
        items = [x for x in items if ql in x["task"].lower() or ql in x["owner"].lower() or ql in x["recording_title"].lower()]
    return items


@app.post("/api/action-items", status_code=201)
def create_action_item(d: ActionItemCreateIn, req: Request, u=Depends(user), s=Depends(db)):
    r = own(s, d.recording_id, u)
    now = time.time()
    item = ActionItem(
        recording_id=r.id,
        owner_id=u.id,
        task=d.task.strip(),
        owner=d.owner.strip(),
        due_date=d.due_date.strip(),
        priority=d.priority,
        status="pending",
        created=now,
        updated=now,
    )
    s.add(item)
    log_audit(s, "action_item.create", user=u, target_type="action_item", target_id=item.id, ip=client_ip(req))
    s.commit()
    return _action_out(item, r.title)


@app.patch("/api/action-items/{aid}")
def update_action_item(aid: str, d: ActionItemPatchIn, req: Request, u=Depends(user), s=Depends(db)):
    item = s.get(ActionItem, aid)
    if not item or item.owner_id != u.id:
        raise HTTPException(404, "Action item not found")
    if d.task is not None:
        item.task = d.task.strip()
    if d.owner is not None:
        item.owner = d.owner.strip()
    if d.due_date is not None:
        item.due_date = d.due_date.strip()
    if d.priority is not None:
        item.priority = d.priority
    if d.status is not None:
        item.status = d.status
    item.updated = time.time()
    log_audit(s, "action_item.update", user=u, target_type="action_item", target_id=item.id, ip=client_ip(req))
    s.commit()
    rec = s.get(Recording, item.recording_id)
    return _action_out(item, rec.title if rec else "")


@app.delete("/api/action-items/{aid}", status_code=204)
def delete_action_item(aid: str, req: Request, u=Depends(user), s=Depends(db)):
    item = s.get(ActionItem, aid)
    if not item or item.owner_id != u.id:
        raise HTTPException(404, "Action item not found")
    log_audit(s, "action_item.delete", user=u, target_type="action_item", target_id=item.id, ip=client_ip(req))
    s.delete(item)
    s.commit()


@app.get("/api/search")
def global_search(q: str = Query("", min_length=1, max_length=120), u=Depends(user), s=Depends(db)):
    ql = q.strip().lower()
    recs = list(s.scalars(select(Recording).where(Recording.owner_id == u.id).order_by(Recording.created.desc())))

    rec_matches = []
    tx_matches = []
    sum_matches = []
    for r in recs:
        if ql in r.title.lower() or any(ql in t.lower() for t in (r.tags or [])):
            rec_matches.append({"id": r.id, "title": r.title, "created": r.created, "status": r.status, "tags": r.tags or []})
        for seg in r.segments:
            if ql in seg.text.lower():
                tx_matches.append(
                    {
                        "recording_id": r.id,
                        "recording_title": r.title,
                        "segment_id": f"s{seg.idx + 1}",
                        "start": seg.start,
                        "speaker": seg.speaker,
                        "text": seg.text[:200],
                    }
                )
        if r.summary and isinstance(r.summary.data, dict):
            blob = json.dumps(r.summary.data, ensure_ascii=False).lower()
            if ql in blob:
                sum_matches.append(
                    {
                        "recording_id": r.id,
                        "recording_title": r.title,
                        "preview": (r.summary.data.get("summary") or "")[:200],
                    }
                )

    action_rows = s.execute(
        select(ActionItem, Recording.title)
        .join(Recording, ActionItem.recording_id == Recording.id)
        .where(ActionItem.owner_id == u.id)
    ).all()
    action_matches = [
        _action_out(a, title)
        for a, title in action_rows
        if ql in a.task.lower() or ql in a.owner.lower()
    ]

    return {
        "query": q.strip(),
        "recordings": rec_matches[:25],
        "transcripts": tx_matches[:40],
        "summaries": sum_matches[:25],
        "actionItems": action_matches[:30],
    }


@app.delete("/api/recordings/{rid}", status_code=204)
def delete(rid: str, req: Request, u=Depends(user), s=Depends(db)):
    r = own(s, rid, u)
    get_storage().delete(r.audio)
    log_audit(s, "recording.delete", user=u, target_type="recording", target_id=r.id, ip=client_ip(req))
    s.delete(r)
    s.commit()
