from fastapi import FastAPI, Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker
from sqlalchemy.orm import sessionmaker
from app import models, schemas, auth, database
from app.database import get_db
from datetime import datetime, timedelta

app = FastAPI(title="Auth Microservice")

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/login")

@app.on_event("startup")
async def startup():
    # Create tables
    async with database.engine.begin() as conn:
        await conn.run_sync(models.Base.metadata.create_all)

@app.post("/register", response_model=schemas.UserOut, status_code=status.HTTP_201_CREATED)
async def register(user_in: schemas.UserCreate, db: AsyncSession = Depends(get_db)):
    existing_user = await db.execute(
        models.User.__table__.select().where(models.User.email == user_in.email)
    )
    if existing_user.scalars().first():
        raise HTTPException(status_code=400, detail="Email already registered")
    hashed_password = auth.get_password_hash(user_in.password)
    new_user = models.User(
        email=user_in.email,
        hashed_password=hashed_password,
        created_at=datetime.utcnow()
    )
    db.add(new_user)
    await db.commit()
    await db.refresh(new_user)
    return schemas.UserOut.from_orm(new_user)

@app.post("/login", response_model=schemas.Token)
async def login(form_data: schemas.UserLogin, db: AsyncSession = Depends(get_db)):
    user = await db.execute(
        models.User.__table__.select().where(models.User.email == form_data.email)
    )
    user_obj = user.scalars().first()
    if not user_obj or not auth.verify_password(form_data.password, user_obj.hashed_password):
        raise HTTPException(status_code=400, detail="Invalid credentials")
    access_token_expires = timedelta(minutes=auth.ACCESS_TOKEN_EXPIRE_MINUTES)
    access_token = auth.create_access_token(
        data={"sub": str(user_obj.id)},
        expires_delta=access_token_expires
    )
    # Store token in Redis for session tracking
    await auth.redis.set(
        f"session:{access_token}",
        user_obj.id,
        ex=access_token_expires.total_seconds()
    )
    return schemas.Token(access_token=access_token, token_type="bearer")

@app.get("/me", response_model=schemas.UserOut)
async def read_me(current_user: models.User = Depends(auth.get_current_user)):
    return schemas.UserOut.from_orm(current_user)
