import os
import asyncpg
from fastapi import Depends

_pool: asyncpg.Pool | None = None


async def init_pool() -> asyncpg.Pool:
    """Create a connection pool using environment variables."""
    return await asyncpg.create_pool(
        host=os.getenv("POSTGRES_HOST", "localhost"),
        port=int(os.getenv("POSTGRES_PORT", "5432")),
        user=os.getenv("POSTGRES_USER"),
        password=os.getenv("POSTGRES_PASSWORD"),
        database=os.getenv("POSTGRES_DB"),
        min_size=1,
        max_size=5,
    )


async def get_pool() -> asyncpg.Pool:
    """FastAPI dependency that returns a shared pool."""
    global _pool
    if _pool is None:
        _pool = await init_pool()
    return _pool
```

---
