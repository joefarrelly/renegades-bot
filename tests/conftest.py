import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from shared.database import engine


@pytest_asyncio.fixture
async def session() -> AsyncSession:
    """A real AsyncSession against the dev Postgres DB (same one docker compose runs against),
    wrapped in a connection-level transaction that's always rolled back after the test. Uses
    join_transaction_mode="create_savepoint" so a test (or the code it calls) is free to call
    session.commit() without ending the outer transaction early -- only the final rollback here
    does that. Real Postgres rather than sqlite/mocks, so tests exercise the actual schema
    (FKs, JSON columns, etc.) production code runs against.
    """
    async with engine.connect() as conn:
        trans = await conn.begin()
        async_session = AsyncSession(
            bind=conn, expire_on_commit=False, join_transaction_mode="create_savepoint"
        )
        try:
            yield async_session
        finally:
            await async_session.close()
            await trans.rollback()
