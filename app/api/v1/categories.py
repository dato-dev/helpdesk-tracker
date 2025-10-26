from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, constr
from sqlalchemy.orm import Session
from typing import List, Optional
from app.core.deps import get_db
from app.db.models import Category

router = APIRouter()

class CategoryIn(BaseModel):
    name: constr(min_length=2, max_length=100)
    parent_id: Optional[int] = None

class CategoryOut(CategoryIn):
    id: int
    class Config: from_attributes = True

@router.get("/", response_model=List[CategoryOut])
def list_categories(db: Session = Depends(get_db)):
    return db.query(Category).all()

@router.post("/", response_model=CategoryOut, status_code=201)
def create_category(payload: CategoryIn, db: Session = Depends(get_db)):
    if db.query(Category).filter(Category.name == payload.name).first():
        raise HTTPException(409, "Category exists")
    c = Category(**payload.dict())
    db.add(c); db.commit(); db.refresh(c)
    return c

@router.put("/{cat_id}", response_model=CategoryOut)
def update_category(cat_id: int, payload: CategoryIn, db: Session = Depends(get_db)):
    c = db.get(Category, cat_id)
    if not c: raise HTTPException(404)
    for k, v in payload.dict().items(): setattr(c, k, v)
    db.commit(); db.refresh(c); return c

@router.delete("/{cat_id}", status_code=204)
def delete_category(cat_id: int, db: Session = Depends(get_db)):
    c = db.get(Category, cat_id)
    if not c: raise HTTPException(404)
    db.delete(c); db.commit()
