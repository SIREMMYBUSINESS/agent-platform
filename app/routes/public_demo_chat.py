"""Public, anonymous demo-chat API; intentionally separate from /inbound."""

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, Field

from app.services.public_demo_chat import (
    PublicDemoDenied, PublicDemoLimited, PublicDemoUnavailable, create_session, send_message,
)

router = APIRouter(prefix="/public-demo", tags=["public-demo"])


class DemoMessageRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)


@router.post("/sessions", status_code=201)
def start_demo(request: Request, origin: str | None = Header(default=None)) -> dict:
    try:
        return create_session(origin, request.client.host if request.client else None)
    except PublicDemoUnavailable:
        raise HTTPException(status_code=404, detail="Demo unavailable")
    except PublicDemoDenied:
        raise HTTPException(status_code=403, detail="Demo access denied")
    except PublicDemoLimited:
        raise HTTPException(status_code=429, detail="Demo rate limit reached")


@router.post("/sessions/{conversation_id}/messages")
def post_demo_message(
    conversation_id: str,
    payload: DemoMessageRequest,
    request: Request,
    authorization: str | None = Header(default=None),
    origin: str | None = Header(default=None),
) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Visitor session required")
    try:
        return send_message(conversation_id, authorization[7:], payload.message, origin,
                            request.client.host if request.client else None)
    except PublicDemoUnavailable:
        raise HTTPException(status_code=404, detail="Demo unavailable")
    except PublicDemoDenied:
        raise HTTPException(status_code=404, detail="Demo session unavailable")
    except PublicDemoLimited:
        raise HTTPException(status_code=429, detail="Demo rate or turn limit reached")
