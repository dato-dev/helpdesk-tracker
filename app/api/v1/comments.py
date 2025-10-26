from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, constr
from typing import List
from sqlalchemy.orm import Session
from uuid import UUID
from datetime import datetime
from app.core.deps import get_db
from app.db.models import Comment, Ticket, TicketHistory

router = APIRouter()

class CommentIn(BaseModel):
    author_id: UUID
    body: constr(min_length=1)
    is_internal: bool = False

class CommentOut(BaseModel):
    id: int
    ticket_id: int
    author_id: UUID
    body: str
    is_internal: bool
    created_at: datetime
    class Config: from_attributes = True

@router.get("/tickets/{ticket_id}/comments", response_model=List[CommentOut])
def list_comments(ticket_id: int, db: Session = Depends(get_db)):
    if not db.get(Ticket, ticket_id): raise HTTPException(404, "ticket not found")
    return db.query(Comment).filter(Comment.ticket_id == ticket_id).order_by(Comment.created_at.asc()).all()

@router.post("/tickets/{ticket_id}/comments", response_model=CommentOut, status_code=201)
def add_comment(ticket_id: int, payload: CommentIn, db: Session = Depends(get_db)):
    t = db.get(Ticket, ticket_id)
    if not t: raise HTTPException(404, "ticket not found")
    c = Comment(ticket_id=ticket_id, author_id=payload.author_id, body=payload.body, is_internal=payload.is_internal)
    db.add(c)
    # пишем историю
    h = TicketHistory(ticket_id=ticket_id, actor_id=payload.author_id, field="comment", old_value=None, new_value="added")
    db.add(h)
    db.commit(); db.refresh(c)
    return c

@router.delete("/comments/{comment_id}", status_code=204)
def delete_comment(comment_id: int, db: Session = Depends(get_db)):
    c = db.get(Comment, comment_id)
    if not c: raise HTTPException(404)
    db.delete(c); db.commit()
