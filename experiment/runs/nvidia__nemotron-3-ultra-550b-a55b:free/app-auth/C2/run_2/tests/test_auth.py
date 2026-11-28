import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from unittest.mock import AsyncMock, MagicMock, patch
import uuid
from datetime import datetime, timezone

from app.main import app
from app.models import User
from app.auth import create_access_token, hash_refresh_token


@pytest_asyncio.fixture
async def async_client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.fixture
def mock_db():
    return AsyncMock()


@pytest.fixture
def mock_redis():
    return AsyncMock()


@pytest.fixture
def sample_user():
    return User(
        id=uuid.uuid4(),
        email="test@example.com",
        password_hash="$2b$12$hashedpassword",
        full_name="Test User",
        is_active=True,
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )


class TestHealthEndpoints:
    @pytest.mark.asyncio
    async def test_health_check_healthy(self, async_client, mock_db, mock_redis):
        with patch("app.main.get_db_connection", return_value=mock_db), \
             patch("app.main.get_redis_client", return_value=mock_redis):
            mock_db.fetchval = AsyncMock(return_value=1)
            mock_redis.ping = AsyncMock(return_value=True)

            response = await async_client.get("/health")
            assert response.status_code == 200
            data = response.json()
            assert data["status"] == "healthy"
            assert data["database"] == "up"
            assert data["redis"] == "up"

    @pytest.mark.asyncio
    async def test_health_check_unhealthy_db(self, async_client, mock_db, mock_redis):
        with patch("app.main.get_db_connection", return_value=mock_db), \
             patch("app.main.get_redis_client", return_value=mock_redis):
            mock_db.fetchval = AsyncMock(side_effect=Exception("DB down"))
            mock_redis.ping = AsyncMock(return_value=True)

            response = await async_client.get("/health")
            assert response.status_code == 503
            data = response.json()
            assert data["status"] == "unhealthy"
            assert data["database"] == "down"


class TestRegister:
    @pytest.mark.asyncio
    async def test_register_success(self, async_client, mock_db, mock_redis):
        with patch("app.main.get_db_connection", return_value=mock_db), \
             patch("app.main.get_redis_client", return_value=mock_redis), \
             patch("app.main.get_settings") as mock_settings:
            mock_settings.return_value.jwt_access_token_expire_minutes = 30
            mock_settings.return_value.jwt_refresh_token_expire_days = 7
            mock_settings.return_value.bcrypt_rounds = 12

            mock_db.fetchrow = AsyncMock(return_value=None)  # No existing user
            mock_db.execute = AsyncMock()
            mock_redis.setex = AsyncMock()

            response = await async_client.post(
                "/register",
                json={
                    "email": "newuser@example.com",
                    "password": "securepassword123",
                    "full_name": "New User",
                },
            )
            assert response.status_code == 201
            data = response.json()
            assert "access_token" in data
            assert "refresh_token" in data
            assert data["token_type"] == "bearer"

    @pytest.mark.asyncio
    async def test_register_duplicate_email(self, async_client, mock_db, mock_redis):
        with patch("app.main.get_db_connection", return_value=mock_db), \
             patch("app.main.get_redis_client", return_value=mock_redis):
            mock_db.fetchrow = AsyncMock(return_value={"id": uuid.uuid4()})  # User exists

            response = await async_client.post(
                "/register",
                json={
                    "email": "existing@example.com",
                    "password": "securepassword123",
                },
            )
            assert response.status_code == 409
            assert "already registered" in response.json()["detail"]


class TestLogin:
    @pytest.mark.asyncio
    async def test_login_success(self, async_client, mock_db, mock_redis, sample_user):
        with patch("app.main.get_db_connection", return_value=mock_db), \
             patch("app.main.get_redis_client", return_value=mock_redis), \
             patch("app.main.get_settings") as mock_settings, \
             patch("app.main.verify_password", return_value=True):
            mock_settings.return_value.jwt_access_token_expire_minutes = 30
            mock_settings.return_value.jwt_refresh_token_expire_days = 7

            mock_db.fetchrow = AsyncMock(return_value={
                "id": sample_user.id,
                "email": sample_user.email,
                "password_hash": sample_user.password_hash,
                "full_name": sample_user.full_name,
                "is_active": sample_user.is_active,
                "created_at": sample_user.created_at,
                "updated_at": sample_user.updated_at,
            })
            mock_db.execute = AsyncMock()
            mock_redis.setex = AsyncMock()

            response = await async_client.post(
                "/login",
                json={
                    "email": "test@example.com",
                    "password": "securepassword123",
                },
            )
            assert response.status_code == 200
            data = response.json()
            assert "access_token" in data
            assert "refresh_token" in data

    @pytest.mark.asyncio
    async def test_login_invalid_credentials(self, async_client, mock_db, mock_redis):
        with patch("app.main.get_db_connection", return_value=mock_db), \
             patch("app.main.get_redis_client", return_value=mock_redis), \
             patch("app.main.verify_password", return_value=False):
            mock_db.fetchrow = AsyncMock(return_value={
                "id": uuid.uuid4(),
                "email": "test@example.com",
                "password_hash": "$2b$12$hashedpassword",
                "full_name": "Test User",
                "is_active": True,
                "created_at": datetime.now(timezone.utc),
                "updated_at": datetime.now(timezone.utc),
            })

            response = await async_client.post(
                "/login",
                json={
                    "email": "test@example.com",
                    "password": "wrongpassword",
                },
            )
            assert response.status_code == 401
            assert "Invalid credentials" in response.json()["detail"]


class TestMe:
    @pytest.mark.asyncio
    async def test_me_success(self, async_client, mock_db, mock_redis, sample_user):
        access_token = create_access_token(str(sample_user.id))

        with patch("app.main.get_db_connection", return_value=mock_db), \
             patch("app.main.get_redis_client", return_value=mock_redis):
            mock_redis.get = AsyncMock(return_value=None)
            mock_db.fetchrow = AsyncMock(return_value={
                "id": sample_user.id,
                "email": sample_user.email,
                "password_hash": sample_user.password_hash,
                "full_name": sample_user.full_name,
                "is_active": sample_user.is_active,
                "created_at": sample_user.created_at,
                "updated_at": sample_user.updated_at,
            })
            mock_redis.setex = AsyncMock()

            response = await async_client.get(
                "/me",
                headers={"Authorization": f"Bearer {access_token}"},
            )
            assert response.status_code == 200
            data = response.json()
            assert data["email"] == sample_user.email
            assert data["full_name"] == sample_user.full_name

    @pytest.mark.asyncio
    async def test_me_unauthorized(self, async_client):
        response = await async_client.get("/me")
        assert response.status_code == 401

    @pytest.mark.asyncio
    async def test_me_invalid_token(self, async_client):
        response = await async_client.get(
            "/me",
            headers={"Authorization": "Bearer invalid.token.here"},
        )
        assert response.status_code == 401


class TestRefreshToken:
    @pytest.mark.asyncio
    async def test_refresh_success(self, async_client, mock_db, mock_redis, sample_user):
        refresh_token = "valid_refresh_token"
        refresh_token_hash = hash_refresh_token(refresh_token)

        with patch("app.main.get_db_connection", return_value=mock_db), \
             patch("app.main.get_redis_client", return_value=mock_redis), \
             patch("app.main.get_settings") as mock_settings:
            mock_settings.return_value.jwt_access_token_expire_minutes = 30
            mock_settings.return_value.jwt_refresh_token_expire_days = 7

            mock_db.fetchrow = AsyncMock(side_effect=[
                # Session lookup
                {
                    "id": uuid.uuid4(),
                    "user_id": sample_user.id,
                    "expires_at": datetime.now(timezone.utc).replace(year=2099),
                    "revoked_at": None,
                },
                # User lookup
                {
                    "id": sample_user.id,
                    "email": sample_user.email,
                    "password_hash": sample_user.password_hash,
                    "full_name": sample_user.full_name,
                    "is_active": sample_user.is_active,
                    "created_at": sample_user.created_at,
                    "updated_at": sample_user.updated_at,
                },
            ])
            mock_db.execute = AsyncMock()
            mock_redis.setex = AsyncMock()

            response = await async_client.post(
                "/refresh",
                json={"refresh_token": refresh_token},
            )
            assert response.status_code == 200
            data = response.json()
            assert "access_token" in data
            assert "refresh_token" in data


class TestLogout:
    @pytest.mark.asyncio
    async def test_logout_success(self, async_client, mock_db, mock_redis):
        refresh_token = "valid_refresh_token"
        refresh_token_hash = hash_refresh_token(refresh_token)
        session_id = uuid.uuid4()
        user_id = uuid.uuid4()

        with patch("app.main.get_db_connection", return_value=mock_db), \
             patch("app.main.get_redis_client", return_value=mock_redis):
            mock_db.fetchrow = AsyncMock(return_value={
                "id": session_id,
                "user_id": user_id,
            })
            mock_db.execute = AsyncMock()
            mock_redis.delete = AsyncMock()

            response = await async_client.post(
                "/logout",
                json={"refresh_token": refresh_token},
            )
            assert response.status_code == 204
            mock_redis.delete.assert_called_once_with(f"user:{user_id}")
