"""Isolated public demo chat. No real inbound, contact, or outbound workflow is used."""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.config import settings
from app.persistence.session import session_factory

logger = logging.getLogger(__name__)
SESSION_TTL = timedelta(minutes=30)
RATE_LIMIT_RETENTION = timedelta(hours=2)
MAX_TURNS = 12
MAX_MESSAGE_LENGTH = 2000


@dataclass(frozen=True)
class DemoReply:
    body: str
    reply_source: str = "scripted"


class ReplyProvider:
    def reply(self, conversation: list[dict[str, str]], message: str) -> DemoReply:
        raise NotImplementedError


class ScriptedReplyProvider(ReplyProvider):
    """Canned explanations only; never represents live business operations."""

    def reply(self, conversation: list[dict[str, str]], message: str) -> DemoReply:
        normalized = message.casefold()
        if any(word in normalized for word in ("price", "pricing", "cost", "book", "booking", "appointment", "integrat")):
            answer = ("This is an illustrative demo only. It does not quote prices, make bookings, "
                      "check availability, connect integrations, or perform business actions.")
        elif any(word in normalized for word in ("lead", "conversation", "follow", "workflow")):
            answer = ("The example flow shows how an enquiry could be captured, kept with its "
                      "conversation context, and routed for a team's follow-up. No real lead or "
                      "follow-up is created in this demo.")
        else:
            answer = ("You're exploring a scripted Agent Platform demonstration. You can ask how "
                      "an illustrative enquiry, conversation history, or team follow-up flow is represented. "
                      "No live business system is connected.")
        return DemoReply(answer)


reply_provider: ReplyProvider = ScriptedReplyProvider()


class PublicDemoUnavailable(Exception):
    pass


class PublicDemoDenied(Exception):
    pass


class PublicDemoLimited(Exception):
    pass


def cleanup_expired_data(now: datetime | None = None) -> dict[str, int]:
    """Delete expired visitor sessions and old rate-limit buckets in one transaction."""
    cutoff = now or datetime.now(UTC)
    with session_factory() as db, db.begin():
        sessions = db.execute(
            text("DELETE FROM public_demo_sessions WHERE expires_at <= :cutoff"),
            {"cutoff": cutoff},
        )
        rate_limits = db.execute(
            text("DELETE FROM public_demo_rate_limits WHERE window_started_at < :cutoff"),
            {"cutoff": cutoff - RATE_LIMIT_RETENTION},
        )
    return {
        "sessions_deleted": max(sessions.rowcount or 0, 0),
        "rate_limit_buckets_deleted": max(rate_limits.rowcount or 0, 0),
    }


def _digest(value: str) -> str:
    return hmac.new(bytes.fromhex(settings.workspace_session_digest_key), value.encode(), hashlib.sha256).hexdigest()


def _enabled() -> bool:
    return (
        settings.public_demo_chat_enabled
        and settings.environment.casefold() == "staging"
        and bool(settings.public_demo_tenant_id)
        and bool(settings.public_demo_business_id)
    )


def create_session(origin: str | None, client_ip: str | None) -> dict:
    if not _enabled():
        raise PublicDemoUnavailable()
    if not origin or origin.rstrip("/") not in settings.public_demo_allowed_origins:
        raise PublicDemoDenied()
    if not client_ip:
        raise PublicDemoDenied()
    now = datetime.now(UTC)
    token = secrets.token_urlsafe(32)
    session_id = str(uuid4())
    ip_key = _digest("ip:" + client_ip)
    with session_factory() as db, db.begin():
        # Opportunistic fallback; the scheduled cleanup command enforces retention
        # even when no new visitor sessions are created.
        db.execute(text("DELETE FROM public_demo_sessions WHERE expires_at <= :cutoff"), {"cutoff": now})
        db.execute(
            text("DELETE FROM public_demo_rate_limits WHERE window_started_at < :cutoff"),
            {"cutoff": now - RATE_LIMIT_RETENTION},
        )
        _consume_limit(db, "ip:" + ip_key, now, 10, timedelta(hours=1))
        db.execute(text("""
            INSERT INTO public_demo_sessions
            (id, tenant_id, business_id, visitor_token_digest, turn_count, created_at, expires_at)
            VALUES (:id, :tenant, :business, :digest, 0, :now, :expires)
        """), {"id": session_id, "tenant": settings.public_demo_tenant_id,
               "business": settings.public_demo_business_id, "digest": _digest(token),
               "now": now, "expires": now + SESSION_TTL})
    logger.info("public_demo_session_created", extra={"event": "public_demo_session_created", "reply_source": "scripted"})
    return {"conversation_id": session_id, "visitor_token": token, "expires_at": (now + SESSION_TTL).isoformat()}


def send_message(conversation_id: str, token: str, body: str, origin: str | None, client_ip: str | None) -> dict:
    if not _enabled():
        raise PublicDemoUnavailable()
    if not origin or origin.rstrip("/") not in settings.public_demo_allowed_origins:
        raise PublicDemoDenied()
    if not client_ip or not body.strip() or len(body) > MAX_MESSAGE_LENGTH:
        raise PublicDemoDenied()
    now = datetime.now(UTC)
    with session_factory() as db, db.begin():
        session = db.execute(text("""
            SELECT id, tenant_id, business_id, turn_count, expires_at
            FROM public_demo_sessions
            WHERE id=:id AND visitor_token_digest=:digest
            FOR UPDATE
        """), {"id": conversation_id, "digest": _digest(token)}).mappings().first()
        if not session or session["expires_at"] <= now:
            raise PublicDemoDenied()
        if session["turn_count"] >= MAX_TURNS:
            raise PublicDemoLimited()
        _consume_limit(db, "ip:" + _digest("ip:" + client_ip), now, 10, timedelta(hours=1))
        _consume_limit(db, "conversation:" + _digest(conversation_id), now, 6, timedelta(minutes=1))
        turn = session["turn_count"] + 1
        history = db.execute(text("""
            SELECT role, body FROM public_demo_messages
            WHERE session_id=:id ORDER BY turn_number, CASE role WHEN 'visitor' THEN 0 ELSE 1 END
        """), {"id": conversation_id}).mappings().all()
        reply = reply_provider.reply([dict(row) for row in history], body)
        db.execute(text("""
            INSERT INTO public_demo_messages (id, session_id, turn_number, role, body, reply_source)
            VALUES (:visitor_id, :session, :turn, 'visitor', :body, 'scripted'),
                   (:assistant_id, :session, :turn, 'assistant', :reply, 'scripted')
        """), {"visitor_id": str(uuid4()), "assistant_id": str(uuid4()), "session": conversation_id,
               "turn": turn, "body": body.strip(), "reply": reply.body})
        db.execute(text("""
            UPDATE public_demo_sessions SET turn_count=:turn, last_turn_at=:now WHERE id=:id
        """), {"turn": turn, "now": now, "id": conversation_id})
    logger.info("public_demo_turn_completed", extra={"event": "public_demo_turn_completed", "reply_source": reply.reply_source, "turn": turn})
    return {"conversation_id": conversation_id, "turn": turn, "reply": reply.body, "reply_source": reply.reply_source}


def _consume_limit(db, scope_key: str, now: datetime, limit: int, window: timedelta) -> None:
    row = db.execute(text("""
        SELECT window_started_at, request_count FROM public_demo_rate_limits
        WHERE scope_key=:key FOR UPDATE
    """), {"key": hashlib.sha256(scope_key.encode()).hexdigest()}).mappings().first()
    key = hashlib.sha256(scope_key.encode()).hexdigest()
    if row is None or row["window_started_at"] + window <= now:
        db.execute(text("""
            INSERT INTO public_demo_rate_limits (scope_key, window_started_at, request_count)
            VALUES (:key, :now, 1)
            ON CONFLICT (scope_key) DO UPDATE SET window_started_at=:now, request_count=1
        """), {"key": key, "now": now})
    elif row["request_count"] >= limit:
        raise PublicDemoLimited()
    else:
        db.execute(text("UPDATE public_demo_rate_limits SET request_count=request_count+1 WHERE scope_key=:key"), {"key": key})
