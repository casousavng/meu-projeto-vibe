"""Products microservice (FastAPI + PostgreSQL)."""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Response, status

from app import queries
from app.config import get_settings
from app.database import check_connection, close_pool, get_pool
from app.models import ProductCreate, ProductRead

logging.basicConfig(
    level=get_settings().log_level.upper(),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("products-api")


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Soft start: if the database is unreachable the pod stays up and the
    # readiness probe keeps it out of the Service endpoints.
    try:
        await get_pool()
        logger.info("database pool initialised")
    except Exception:  # noqa: BLE001
        logger.exception("database pool initialisation failed; readiness will gate traffic")
    yield
    await close_pool()


app = FastAPI(
    title="Products API",
    version="1.0.0",
    lifespan=lifespan,
)


@app.get("/health", tags=["ops"], summary="Liveness probe")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/ready", tags=["ops"], summary="Readiness probe")
async def ready(response: Response) -> dict[str, str]:
    if not await check_connection():
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "unavailable"}
    return {"status": "ready"}


@app.get(
    "/products/{product_id}",
    response_model=ProductRead,
    tags=["products"],
    summary="Fetch a product by id",
)
async def get_product(product_id: int) -> ProductRead:
    pool = await get_pool()
    row = await pool.fetchrow(queries.SELECT_PRODUCT_BY_ID, product_id)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Product not found",
        )
    return ProductRead.model_validate(dict(row))


@app.post(
    "/products",
    response_model=ProductRead,
    status_code=status.HTTP_201_CREATED,
    tags=["products"],
    summary="Create a product",
)
async def create_product(payload: ProductCreate) -> ProductRead:
    pool = await get_pool()
    row = await pool.fetchrow(
        queries.INSERT_PRODUCT,
        payload.name,
        payload.description,
        payload.price_cents,
    )
    return ProductRead.model_validate(dict(row))
