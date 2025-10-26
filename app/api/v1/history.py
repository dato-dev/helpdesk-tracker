from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session
from typing import List
from datetime import datetime
from uuid import UUID
from app.core.deps import get_db
from app.db.models import TicketHistory, Ticket

router = APIRouter()

class HistoryOut(BaseModel):
    id: int
    ticket_id: int
    actor_id: UUID | None
    field: str
    old_value: str | None
    new_value: str | None
    created_at: datetime
    class Config: from_attributes = True

@router.get("/tickets/{ticket_id}/history", response_model=List[HistoryOut])
def list_history(ticket_id: int, db: Session = Depends(get_db)):
    if not db.get(Ticket, ticket_id): raise HTTPException(404, "ticket not found")
    return db.query(TicketHistory).filter(TicketHistory.ticket_id == ticket_id).order_by(TicketHistory.created_at.asc()).all()
