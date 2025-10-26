from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, EmailStr, constr
from sqlalchemy.orm import Session
from app.core.deps import get_db
from app.core.security import hash_password
from app.db.models import User
from typing import List
import uuid

router = APIRouter()

class UserIn(BaseModel):
    email: EmailStr
    full_name: constr(min_length=2, max_length=255)
    password: constr(min_length=6)

class UserOut(BaseModel):
    id: uuid.UUID
    email: EmailStr
    full_name: str
    is_active: bool
    class Config: from_attributes = True

@router.get("/", response_model=List[UserOut])
def list_users(db: Session = Depends(get_db)):
    return db.query(User).all()

@router.post("/", response_model=UserOut, status_code=201)
def create_user(payload: UserIn, db: Session = Depends(get_db)):
    if db.query(User).filter(User.email == payload.email).first():
        raise HTTPException(409, "Email already exists")
    u = User(email=payload.email, full_name=payload.full_name, password_hash=hash_password(payload.password))
    db.add(u); db.commit(); db.refresh(u)
    return u

@router.get("/{user_id}", response_model=UserOut)
def get_user(user_id: uuid.UUID, db: Session = Depends(get_db)):
    u = db.get(User, user_id)
    if not u: raise HTTPException(404)
    return u

@router.delete("/{user_id}", status_code=204)
def delete_user(user_id: uuid.UUID, db: Session = Depends(get_db)):
    u = db.get(User, user_id)
    if not u: raise HTTPException(404)
    db.delete(u); db.commit()
