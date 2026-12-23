"""Prepare operator access before a production API starts."""

import asyncio
import os
import secrets
from datetime import datetime, timezone

from sqlalchemy import select

from app.core.database import async_session_maker, engine
from app.core.security import get_password_hash, verify_password
from app.models import User

DEFAULT_USERS = {
    "admin@airguard.sec": "adminpassword123",
    "analyst@airguard.sec": "analystpassword123",
    "viewer@airguard.sec": "viewerpassword123",
}


async def bootstrap_admin(session_factory=async_session_maker) -> None:
    email = os.getenv("BOOTSTRAP_ADMIN_EMAIL", "admin@airguard.sec").strip().lower()
    password = os.getenv("BOOTSTRAP_ADMIN_PASSWORD", "")
    if not email or "@" not in email or len(password) < 16:
        raise RuntimeError(
            "Set BOOTSTRAP_ADMIN_EMAIL and a password of at least 16 characters "
            f"(email_valid={bool(email and '@' in email)}, password_length={len(password)})."
        )
    async with session_factory() as db:
        async with db.begin():
            for known_email, known_password in DEFAULT_USERS.items():
                user = await db.scalar(select(User).where(User.email == known_email))
                if user and verify_password(known_password, user.hashed_password):
                    user.hashed_password = get_password_hash(secrets.token_urlsafe(48))
            admin = await db.scalar(select(User).where(User.email == email))
            if admin:
                if admin.role != "admin":
                    raise RuntimeError(
                        "Bootstrap email belongs to a non-admin account."
                    )
                admin.hashed_password = get_password_hash(password)
            else:
                db.add(
                    User(
                        email=email,
                        hashed_password=get_password_hash(password),
                        role="admin",
                        created_at=datetime.now(timezone.utc),
                    )
                )


async def main() -> None:
    try:
        await bootstrap_admin()
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
