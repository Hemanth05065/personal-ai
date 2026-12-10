from datetime import UTC, date, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.models.entities import AuditLog, Todo, now_utc
from backend.security.auth import Principal
from backend.security.dependencies import PrincipalDependency
from backend.services.reminders import aware
from backend.services.todos import briefing

router = APIRouter(tags=["todos"])
Database = Annotated[Session, Depends(get_db)]
DONE_VISIBLE_DAYS = 7


class TodoCreate(BaseModel):
    title: str = Field(min_length=1, max_length=500)
    notes: str = Field(default="", max_length=5000)
    due_on: date | None = None

    @field_validator("title")
    @classmethod
    def not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("The to-do is empty")
        return value.strip()


class TodoRead(BaseModel):
    id: str
    title: str
    notes: str
    due_on: str | None
    done_at: datetime | None
    created_at: datetime

    @classmethod
    def of(cls, item: Todo) -> "TodoRead":
        return cls(id=item.id, title=item.title, notes=item.notes or "", due_on=item.due_on,
                   done_at=aware(item.done_at) if item.done_at else None, created_at=aware(item.created_at))


def _own(db: Session, principal: Principal, todo_id: str) -> Todo:
    todo = db.get(Todo, todo_id)
    if todo is None or todo.owner_id != principal.user_id:
        raise HTTPException(status_code=404, detail="To-do not found")
    return todo


@router.get("/todos", response_model=list[TodoRead])
def list_todos(principal: PrincipalDependency, db: Database) -> list[TodoRead]:
    """Open to-dos (no date last), then ones done in the last week."""
    cutoff = datetime.now(UTC) - timedelta(days=DONE_VISIBLE_DAYS)
    items = db.scalars(select(Todo).where(Todo.owner_id == principal.user_id)).all()
    open_items = sorted((t for t in items if t.done_at is None), key=lambda t: (t.due_on or "9999", aware(t.created_at)))
    done = sorted((t for t in items if t.done_at and aware(t.done_at) >= cutoff), key=lambda t: aware(t.done_at), reverse=True)
    return [TodoRead.of(item) for item in [*open_items, *done]]


@router.post("/todos", response_model=TodoRead, status_code=201)
def create_todo(payload: TodoCreate, principal: PrincipalDependency, db: Database) -> TodoRead:
    todo = Todo(owner_id=principal.user_id, title=payload.title, notes=payload.notes.strip(),
                due_on=payload.due_on.isoformat() if payload.due_on else None)
    db.add(todo)
    db.add(AuditLog(action="todo.create", outcome="success", detail="app"))
    db.commit()
    db.refresh(todo)
    return TodoRead.of(todo)


@router.post("/todos/{todo_id}/done", response_model=TodoRead)
def finish_todo(todo_id: str, principal: PrincipalDependency, db: Database) -> TodoRead:
    todo = _own(db, principal, todo_id)
    if todo.done_at is None:
        todo.done_at = now_utc()
        db.commit()
    return TodoRead.of(todo)


@router.post("/todos/{todo_id}/reopen", response_model=TodoRead)
def reopen_todo(todo_id: str, principal: PrincipalDependency, db: Database) -> TodoRead:
    todo = _own(db, principal, todo_id)
    todo.done_at = None
    db.commit()
    return TodoRead.of(todo)


@router.delete("/todos/{todo_id}", status_code=204)
def delete_todo(todo_id: str, principal: PrincipalDependency, db: Database) -> Response:
    db.delete(_own(db, principal, todo_id))
    db.add(AuditLog(action="todo.delete", outcome="success", detail=todo_id))
    db.commit()
    return Response(status_code=204)


@router.get("/briefing")
def today(principal: PrincipalDependency) -> dict:
    """Today at a glance: overdue and due to-dos, and reminders still to come today."""
    return briefing(principal.user_id)
