from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, constr, conint
from typing import List, Optional
from sqlalchemy.orm import Session
from datetime import datetime, timedelta
from app.core.deps import get_db
from app.db.models import Ticket, SLAPolicy, Priority, TicketStatus, Category, User
from uuid import UUID
from app.db.models import TicketHistory

router = APIRouter()

class TicketIn(BaseModel):
    subject: constr(min_length=5, max_length=200)
    body: constr(min_length=5)
    requester_id: str
    priority_id: conint (ge=1)
    category_id: Optional[int] = None
    sla_policy_id: Optional[int] = None

class TicketStatusChange(BaseModel):
    status_id: int
    actor_id: UUID | None = None  # кто меняет статус (из фронта передаём свой user_id)

class TicketOut(BaseModel):
    id: int
    subject: str
    body: str
    status_id: int
    priority_id: int
    category_id: int | None
    requester_id: UUID
    assignee_id: UUID | None
    created_at: datetime
    class Config:
        from_attributes = True

@router.get("/", response_model=List[TicketOut])
def list_tickets(
    db: Session = Depends(get_db),
    q: Optional[str] = None,
    priority_id: Optional[int] = None,
    status_id: Optional[int] = None,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    query = db.query(Ticket)
    if q:
        like = f"%{q}%"
        query = query.filter((Ticket.subject.ilike(like)) | (Ticket.body.ilike(like)))
    if priority_id:
        query = query.filter(Ticket.priority_id == priority_id)
    if status_id:
        query = query.filter(Ticket.status_id == status_id)
    return query.order_by(Ticket.created_at.desc()).offset(offset).limit(limit).all()

@router.post("/", response_model=TicketOut, status_code=201)
def create_ticket(payload: TicketIn, db: Session = Depends(get_db)):
    if not db.get(User, payload.requester_id):
        raise HTTPException(400, "requester_id not found")
    if not db.get(Priority, payload.priority_id):
        raise HTTPException(400, "priority_id not found")
    status_new = db.query(TicketStatus).filter_by(code="new").first()
    if not status_new:
        raise HTTPException(500, "Statuses not seeded")

    t = Ticket(
        subject=payload.subject,
        body=payload.body,
        requester_id=payload.requester_id,
        status_id=status_new.id,
        priority_id=payload.priority_id,
        category_id=payload.category_id,
        sla_policy_id=payload.sla_policy_id,
        created_at=datetime.utcnow(),
        updated_at=datetime.utcnow(),
    )
    if payload.sla_policy_id:
        sla = db.get(SLAPolicy, payload.sla_policy_id)
        if sla:
            t.first_response_due_at = datetime.utcnow() + timedelta(minutes=sla.first_response_mins)
            t.due_at = datetime.utcnow() + timedelta(minutes=sla.resolution_mins)
    db.add(t); db.commit(); db.refresh(t)
    return t

@router.get("/{ticket_id}", response_model=TicketOut)
def get_ticket(ticket_id: int, db: Session = Depends(get_db)):
    t = db.get(Ticket, ticket_id)
    if not t: raise HTTPException(404)
    return t

@router.put("/{ticket_id}", response_model=TicketOut)
def update_ticket(ticket_id: int, payload: TicketIn, db: Session = Depends(get_db)):
    t = db.get(Ticket, ticket_id)
    if not t: raise HTTPException(404)
    for k, v in payload.dict().items():
        setattr(t, k, v)
    t.updated_at = datetime.utcnow()
    db.commit(); db.refresh(t)
    return t

@router.delete("/{ticket_id}", status_code=204)
def delete_ticket(ticket_id: int, db: Session = Depends(get_db)):
    t = db.get(Ticket, ticket_id)
    if not t: raise HTTPException(404)
    db.delete(t); db.commit()

@router.patch("/{ticket_id}/status", response_model=TicketOut)
def change_status(ticket_id: int, payload: TicketStatusChange, db: Session = Depends(get_db)):
    t = db.get(Ticket, ticket_id)
    if not t: raise HTTPException(404)
    if not db.get(TicketStatus, payload.status_id):
        raise HTTPException(400, "status_id not found")

    old = t.status_id
    t.status_id = payload.status_id
    t.updated_at = datetime.utcnow()

    # история
    db.add(TicketHistory(
        ticket_id=ticket_id,
        actor_id=payload.actor_id,
        field="status_id",
        old_value=str(old),
        new_value=str(payload.status_id),
        created_at=datetime.utcnow(),
    ))
    db.commit(); db.refresh(t)
    return t
