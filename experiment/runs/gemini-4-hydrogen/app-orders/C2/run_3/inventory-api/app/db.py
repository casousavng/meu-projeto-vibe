import os
import asyncpg


def _get_required_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Required environment variable '{name}' is not set")
    return value


async def create_db_pool() -> asyncpg.Pool:
    host = _get_required_env("DB_HOST")
    port = int(_get_required_env("DB_PORT"))
    database = _get_required_env("DB_NAME")
    user = _get_required_env("DB_USER")
    password = _get_required_env("DB_PASSWORD")

    return await asyncpg.create_pool(
        host=host,
        port=port,
        database=database,
        user=user,
        password=password,
        min_size=2,
        max_size=10,
        command_timeout=10.0,
    )
