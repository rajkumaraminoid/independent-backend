from __future__ import annotations

from sqlalchemy.orm import Session

from .models import AuditLog, User


def log_audit(
    s: Session,
    action: str,
    user: User | None = None,
    user_email: str = "",
    target_type: str = "",
    target_id: str = "",
    ip: str = "",
    detail: str = "",
) -> None:
    """Record a security/audit event without storing secrets, transcripts, or audio."""
    s.add(
        AuditLog(
            user_id=user.id if user else None,
            user_email=(user.email if user else user_email)[:200],
            action=action[:80],
            target_type=target_type[:40],
            target_id=target_id[:64],
            ip=ip[:64],
            detail=detail[:255],
        )
    )
