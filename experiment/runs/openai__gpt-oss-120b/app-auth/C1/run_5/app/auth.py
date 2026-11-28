from datetime import datetime, timezone


def utcnow() -> datetime:
    """Return timezone‑aware UTC now (used for JWT exp claim)."""
    return datetime.now(timezone.utc)
