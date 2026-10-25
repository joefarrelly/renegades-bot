from fastapi import HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from shared.database import AsyncSessionLocal
from web.config import settings


async def get_session() -> AsyncSession:
    async with AsyncSessionLocal() as session:
        yield session


def get_real_user(request: Request) -> dict | None:
    """The actual logged-in identity, ignoring any active impersonation."""
    return request.session.get("user")


def can_access_quiz(user: dict) -> bool:
    """/quiz/ is the super admin plus the `QUIZ_ADMIN_EMAILS` allowlist, not every officer."""
    if user.get("is_super_admin"):
        return True
    return (user.get("email") or "").lower() in settings.quiz_admin_email_set()


def get_effective_user(request: Request) -> dict | None:
    """The identity the current request should be treated as, so a super admin can view the
    site as another officer (see /admin/impersonate) to verify what they can/can't access.
    Falls back to the real user when no impersonation is active.

    `can_access_quiz` is computed here on every request rather than stored in the session at
    login, so a `QUIZ_ADMIN_EMAILS` change applies without anyone needing to log in again.
    """
    real = get_real_user(request)
    if not real:
        return None
    user = real
    impersonate_email = request.session.get("impersonate_email")
    if impersonate_email and real.get("is_super_admin"):
        user = {
            "email": impersonate_email,
            "name": impersonate_email,
            "picture": None,
            "is_super_admin": False,
        }
    return {**user, "can_access_quiz": can_access_quiz(user)}


def require_officer(request: Request) -> dict:
    """Dependency that enforces Google-authenticated officer session."""
    user = get_effective_user(request)
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED)
    return user


def require_super_admin(request: Request) -> dict:
    """Dependency that enforces super admin session."""
    user = get_effective_user(request)
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED)
    if not user.get("is_super_admin"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")
    return user


def require_quiz_admin(request: Request) -> dict:
    """Dependency for /quiz/: see can_access_quiz."""
    user = get_effective_user(request)
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED)
    if not user["can_access_quiz"]:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")
    return user


def require_real_super_admin(request: Request) -> dict:
    """Like require_super_admin, but bypasses any active impersonation: used only to start or
    stop simulating another officer's view, so a super admin can always exit the simulation even
    though the effective user during it has is_super_admin=False.
    """
    user = get_real_user(request)
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED)
    if not user.get("is_super_admin"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")
    return user
