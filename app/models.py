import time, uuid
from sqlalchemy import Boolean, JSON, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column as col, relationship
from .db import Base

uid = lambda: uuid.uuid4().hex

class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = col(String(32), primary_key=True, default=uid)
    email: Mapped[str] = col(String(200), unique=True, index=True)
    name: Mapped[str] = col(String(100), default="")
    password_hash: Mapped[str] = col(String(100))
    role: Mapped[str] = col(String(10), default="member")
    is_active: Mapped[bool] = col(Boolean, default=True)
    summary_style: Mapped[str] = col(String(20), default="standard")
    default_language: Mapped[str] = col(String(20), default="auto")
    recording_quality: Mapped[str] = col(String(20), default="standard")
    default_speakers: Mapped[int] = col(Integer, default=2)
    notifications_enabled: Mapped[bool] = col(Boolean, default=True)
    created: Mapped[float] = col(Float, default=time.time)

class Recording(Base):
    __tablename__ = "recordings"
    id: Mapped[str] = col(String(32), primary_key=True, default=uid)
    owner_id: Mapped[str] = col(ForeignKey("users.id"), index=True)
    title: Mapped[str] = col(String(120))
    created: Mapped[float] = col(Float, default=time.time, index=True)
    duration: Mapped[float] = col(Float, default=0)
    audio: Mapped[str] = col(String(60))
    status: Mapped[str] = col(String(12), default="Saved")
    error: Mapped[str | None] = col(Text, nullable=True)
    num_speakers: Mapped[int] = col(Integer, default=2)
    tags: Mapped[list] = col(JSON, default=list)
    language_hint: Mapped[str] = col(String(20), default="auto")
    segments = relationship("Segment", cascade="all, delete-orphan", order_by="Segment.idx")
    speakers = relationship("SpeakerName", cascade="all, delete-orphan")
    summary = relationship("Summary", uselist=False, cascade="all, delete-orphan")
    action_items = relationship("ActionItem", cascade="all, delete-orphan")

class Segment(Base):
    __tablename__ = "segments"
    id: Mapped[int] = col(primary_key=True, autoincrement=True)
    recording_id: Mapped[str] = col(ForeignKey("recordings.id"), index=True)
    idx: Mapped[int] = col(Integer)
    speaker: Mapped[str] = col(String(30))
    start: Mapped[float] = col(Float)
    end: Mapped[float] = col(Float)
    text: Mapped[str] = col(Text)

class SpeakerName(Base):
    __tablename__ = "speaker_names"
    recording_id: Mapped[str] = col(ForeignKey("recordings.id"), primary_key=True)
    key: Mapped[str] = col(String(30), primary_key=True)
    name: Mapped[str] = col(String(60))
    confidence: Mapped[float | None] = col(Float, nullable=True)
    matched_profile_id: Mapped[str | None] = col(String(32), nullable=True)
    confirmed: Mapped[bool] = col(Boolean, default=False)


class VoiceProfile(Base):
    __tablename__ = "voice_profiles"
    id: Mapped[str] = col(String(32), primary_key=True, default=uid)
    owner_id: Mapped[str] = col(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = col(String(60))
    embedding: Mapped[list] = col(JSON)
    sample_count: Mapped[int] = col(Integer, default=1)
    consent_given: Mapped[bool] = col(Boolean, default=True)
    consent_timestamp: Mapped[float] = col(Float, default=time.time)
    created: Mapped[float] = col(Float, default=time.time)
    updated: Mapped[float] = col(Float, default=time.time)
    samples = relationship("VoiceProfileSample", cascade="all, delete-orphan")


class VoiceProfileSample(Base):
    __tablename__ = "voice_profile_samples"
    id: Mapped[str] = col(String(32), primary_key=True, default=uid)
    profile_id: Mapped[str] = col(ForeignKey("voice_profiles.id", ondelete="CASCADE"), index=True)
    recording_id: Mapped[str | None] = col(String(32), nullable=True)
    embedding: Mapped[list] = col(JSON)
    created: Mapped[float] = col(Float, default=time.time)

class Summary(Base):
    __tablename__ = "summaries"
    recording_id: Mapped[str] = col(ForeignKey("recordings.id"), primary_key=True)
    data: Mapped[dict] = col(JSON)
    model: Mapped[str] = col(String(80), default="")
    created: Mapped[float] = col(Float, default=time.time)


class AuditLog(Base):
    __tablename__ = "audit_logs"
    id: Mapped[int] = col(Integer, primary_key=True, autoincrement=True)
    created: Mapped[float] = col(Float, default=time.time, index=True)
    user_id: Mapped[str | None] = col(ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    user_email: Mapped[str] = col(String(200), default="")
    action: Mapped[str] = col(String(80), index=True)
    target_type: Mapped[str] = col(String(40), default="")
    target_id: Mapped[str] = col(String(64), default="")
    ip: Mapped[str] = col(String(64), default="")
    detail: Mapped[str] = col(String(255), default="")


class OrgSetting(Base):
    __tablename__ = "org_settings"
    id: Mapped[int] = col(Integer, primary_key=True, default=1)
    recording_notice_enabled: Mapped[bool] = col(Boolean, default=False)
    recording_notice_text: Mapped[str] = col(
        String(500),
        default="This meeting is being recorded and summarised with AI. Please inform participants before recording.",
    )
    retention_days: Mapped[int] = col(Integer, default=0)


class ActionItem(Base):
    __tablename__ = "action_items"
    id: Mapped[str] = col(String(32), primary_key=True, default=uid)
    recording_id: Mapped[str] = col(ForeignKey("recordings.id", ondelete="CASCADE"), index=True)
    owner_id: Mapped[str] = col(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    task: Mapped[str] = col(Text)
    owner: Mapped[str] = col(String(80), default="")
    due_date: Mapped[str] = col(String(40), default="")
    priority: Mapped[str] = col(String(16), default="medium")
    status: Mapped[str] = col(String(20), default="pending", index=True)
    sources: Mapped[list] = col(JSON, default=list)
    unsupported: Mapped[bool] = col(Boolean, default=False)
    created: Mapped[float] = col(Float, default=time.time)
    updated: Mapped[float] = col(Float, default=time.time)
