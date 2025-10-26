from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, constr
from sqlalchemy.orm import Session
from typing import List
from app.core.deps import get_db
from app.db.models import TicketStatus

router = APIRouter()

class StatusIn(BaseModel):
    code: constr(min_length=2, max_length=32)
    name: constr(min_length=2, max_length=64)

class StatusOut(StatusIn):
    id: int
    class Config: from_attributes = True

@router.get("/", response_model=List[StatusOut])
def list_statuses(db: Session = Depends(get_db)):
    return db.query(TicketStatus).order_by(TicketStatus.id).all()

@router.post("/", response_model=StatusOut, status_code=201)
def create_status(payload: StatusIn, db: Session = Depends(get_db)):
    if db.query(TicketStatus).filter(TicketStatus.code == payload.code).first():
        raise HTTPException(409, "status code exists")
    s = TicketStatus(code=payload.code, name=payload.name)
    db.add(s); db.commit(); db.refresh(s); return s

@router.put("/{status_id}", response_model=StatusOut)
def update_status(status_id: int, payload: StatusIn, db: Session = Depends(get_db)):
    s = db.get(TicketStatus, status_id)
    if not s: raise HTTPException(404)
    s.code, s.name = payload.code, payload.name
    db.commit(); db.refresh(s); return s

@router.delete("/{status_id}", status_code=204)
def delete_status(status_id: int, db: Session = Depends(get_db)):
    s = db.get(TicketStatus, status_id)
    if not s: raise HTTPException(404)
    db.delete(s); db.commit()
