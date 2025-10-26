from fastapi import APIRouter, Depends
from pydantic import BaseModel, constr
from typing import List
from datetime import datetime
from sqlalchemy.orm import Session
from app.core.deps import get_db
from app.db.models import Notification

router = APIRouter()

class NotificationIn(BaseModel):
    ticket_id: int | None = None
    channel: constr(min_length=2, max_length=16)  # "email" / "webhook"
    payload: str

class NotificationOut(BaseModel):
    id: int
    ticket_id: int | None
    channel: str
    payload: str
    status: str
    error: str | None
    created_at: datetime
    class Config: from_attributes = True

@router.get("/", response_model=List[NotificationOut])
def list_notifications(status: str | None = None, db: Session = Depends(get_db)):
    q = db.query(Notification)
    if status: q = q.filter(Notification.status == status)
    return q.order_by(Notification.created_at.desc()).limit(200).all()

@router.post("/", response_model=NotificationOut, status_code=201)
def create_notification(payload: NotificationIn, db: Session = Depends(get_db)):
    n = Notification(ticket_id=payload.ticket_id, channel=payload.channel, payload=payload.payload, status="queued")
    db.add(n); db.commit(); db.refresh(n); return n
