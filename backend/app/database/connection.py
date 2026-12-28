import os
from collections.abc import AsyncIterator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

DATABASE_URL = os.environ["DATABASE_URL"]

engine = create_async_engine(
    DATABASE_URL,
    pool_pre_ping=True,
)

AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


async def set_tx_scope(
    db: AsyncSession,
    *,
    role_code: str,
    branch_id: int | None,
) -> None:
    await db.execute(
        text(
            """
            SELECT
                set_config('app.current_role', :role_code, true),
                set_config('app.current_branch_id', :branch_id, true)
            """
        ),
        {
            "role_code": role_code,
            "branch_id": "" if branch_id is None else str(branch_id),
        },
    )


async def get_db() -> AsyncIterator[AsyncSession]:
    async with AsyncSessionLocal() as session:
        yield session