from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from typing import List
from uuid import UUID
from sqlalchemy.orm import Session
from app.core.deps import get_db
from app.db.models import UserRole, Role, User

router = APIRouter()

class UserRoleIn(BaseModel):
    role_id: int

class UserRoleOut(BaseModel):
    user_id: UUID
    role_id: int
    class Config: from_attributes = True

@router.get("/users/{user_id}/roles", response_model=List[UserRoleOut])
def list_user_roles(user_id: UUID, db: Session = Depends(get_db)):
    if not db.get(User, user_id): raise HTTPException(404, "user not found")
    return db.query(UserRole).filter(UserRole.user_id == user_id).all()

@router.post("/users/{user_id}/roles", response_model=UserRoleOut, status_code=201)
def add_user_role(user_id: UUID, payload: UserRoleIn, db: Session = Depends(get_db)):
    if not db.get(User, user_id): raise HTTPException(404, "user not found")
    if not db.get(Role, payload.role_id): raise HTTPException(400, "role_id not found")
    exists = db.query(UserRole).filter(UserRole.user_id == user_id, UserRole.role_id == payload.role_id).first()
    if exists: raise HTTPException(409, "already has role")
    ur = UserRole(user_id=user_id, role_id=payload.role_id)
    db.add(ur); db.commit(); db.refresh(ur); return ur

@router.delete("/users/{user_id}/roles/{role_id}", status_code=204)
def remove_user_role(user_id: UUID, role_id: int, db: Session = Depends(get_db)):
    ur = db.query(UserRole).filter(UserRole.user_id == user_id, UserRole.role_id == role_id).first()
    if not ur: raise HTTPException(404)
    db.delete(ur); db.commit()
