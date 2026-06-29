from fastapi import HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from shared.database import AsyncSessionLocal


async def get_session() -> AsyncSession:
    async with AsyncSessionLocal() as session:
        yield session


def require_officer(request: Request) -> dict:
    """Dependency that enforces Google-authenticated officer session."""
    user = request.session.get("user")
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated"
        )
    return user
