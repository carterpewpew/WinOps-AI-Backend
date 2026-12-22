"""User management for admins: list accounts and create new ones."""

import re

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.security import hash_password, require_roles
from app.db.models import User
from app.db.postgres import get_db
from app.services.audit import record_audit

router = APIRouter(prefix="/admin/users", tags=["users"])

ROLES = ("admin", "member")
USERNAME_RE = re.compile(r"^[A-Za-z0-9._-]{3,64}$")
MIN_PASSWORD_LENGTH = 8


class CreateUserRequest(BaseModel):
    username: str
    display_name: str = ""
    email: str = ""
    role: str = "member"
    password: str


def _user_out(user: User) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "display_name": user.display_name,
        "email": user.email,
        "role": user.role,
        "is_active": user.is_active,
        "created_at": user.created_at.isoformat() if user.created_at else None,
    }


def _bad_request(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)


@router.get("")
async def list_users(_: User = Depends(require_roles("admin")), db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(User).order_by(User.created_at))
    return [_user_out(u) for u in result.scalars().all()]


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_user(
    payload: CreateUserRequest,
    admin: User = Depends(require_roles("admin")),
    db: AsyncSession = Depends(get_db),
):
    username = payload.username.strip()
    if not USERNAME_RE.match(username):
        raise _bad_request("Username must be 3–64 characters: letters, numbers, dots, dashes or underscores.")
    if payload.role not in ROLES:
        raise _bad_request(f"Role must be one of: {', '.join(ROLES)}.")
    if len(payload.password) < MIN_PASSWORD_LENGTH:
        raise _bad_request(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")
    email = payload.email.strip() or f"{username.lower()}@winops.local"
    if "@" not in email or len(email) > 255:
        raise _bad_request("Enter a valid email address, or leave it empty.")
    display_name = payload.display_name.strip()[:128] or None

    clash = await db.execute(
        select(User).where(
            or_(func.lower(User.username) == username.lower(), func.lower(User.email) == email.lower())
        )
    )
    existing = clash.scalars().first()
    if existing:
        field = "username" if existing.username.lower() == username.lower() else "email"
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"A user with that {field} already exists.")

    user = User(
        username=username,
        display_name=display_name,
        email=email,
        password_hash=hash_password(payload.password),
        role=payload.role,
    )
    db.add(user)
    await db.flush()
    await record_audit(
        db,
        actor_id=admin.id,
        action="USER_CREATED",
        target_type="user",
        target_id=user.id,
        details={"username": user.username, "role": user.role},
    )
    await db.commit()
    return _user_out(user)
