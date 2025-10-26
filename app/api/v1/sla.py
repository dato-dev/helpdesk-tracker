from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, constr, conint
from sqlalchemy.orm import Session
from typing import List
from app.core.deps import get_db
from app.db.models import SLAPolicy

router = APIRouter()

class SLAIn(BaseModel):
    name: constr(min_length=2, max_length=100)
    first_response_mins: conint(gt=0)
    resolution_mins: conint(gt=0)

class SLAOut(SLAIn):
    id: int
    class Config: from_attributes = True

@router.get("/", response_model=List[SLAOut])
def list_sla(db: Session = Depends(get_db)):
    return db.query(SLAPolicy).all()

@router.post("/", response_model=SLAOut, status_code=201)
def create_sla(payload: SLAIn, db: Session = Depends(get_db)):
    if db.query(SLAPolicy).filter(SLAPolicy.name == payload.name).first():
        raise HTTPException(409, "SLA exists")
    s = SLAPolicy(**payload.dict())
    db.add(s); db.commit(); db.refresh(s)
    return s

@router.put("/{sla_id}", response_model=SLAOut)
def update_sla(sla_id: int, payload: SLAIn, db: Session = Depends(get_db)):
    s = db.get(SLAPolicy, sla_id)
    if not s: raise HTTPException(404)
    for k, v in payload.dict().items(): setattr(s, k, v)
    db.commit(); db.refresh(s); return s

@router.delete("/{sla_id}", status_code=204)
def delete_sla(sla_id: int, db: Session = Depends(get_db)):
    s = db.get(SLAPolicy, sla_id)
    if not s: raise HTTPException(404)
    db.delete(s); db.commit()
