from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.bootstrap_admin import bootstrap_admin
from app.core.security import get_password_hash, verify_password
from app.models import User


@pytest.mark.asyncio
async def test_bootstrap_rotates_known_passwords_and_creates_operator(
    isolated_postgres_schema, monkeypatch
):
    _, sessions = isolated_postgres_schema
    monkeypatch.setenv("BOOTSTRAP_ADMIN_EMAIL", "operator@example.org")
    monkeypatch.setenv("BOOTSTRAP_ADMIN_PASSWORD", "a-unique-long-demo-password")
    async with sessions() as db:
        db.add(
            User(
                email="viewer@airguard.sec",
                hashed_password=get_password_hash("viewerpassword123"),
                role="viewer",
                created_at=datetime.now(timezone.utc),
            )
        )
        await db.commit()

    await bootstrap_admin(sessions)
    await bootstrap_admin(sessions)

    async with sessions() as db:
        users = (await db.execute(select(User))).scalars().all()
    assert len(users) == 2
    by_email = {user.email: user for user in users}
    assert not verify_password(
        "viewerpassword123", by_email["viewer@airguard.sec"].hashed_password
    )
    assert by_email["operator@example.org"].role == "admin"
    assert verify_password(
        "a-unique-long-demo-password",
        by_email["operator@example.org"].hashed_password,
    )


@pytest.mark.asyncio
async def test_bootstrap_requires_strong_password(
    isolated_postgres_schema, monkeypatch
):
    _, sessions = isolated_postgres_schema
    monkeypatch.setenv("BOOTSTRAP_ADMIN_EMAIL", "operator@example.org")
    monkeypatch.setenv("BOOTSTRAP_ADMIN_PASSWORD", "short")
    with pytest.raises(RuntimeError, match="at least 16"):
        await bootstrap_admin(sessions)
