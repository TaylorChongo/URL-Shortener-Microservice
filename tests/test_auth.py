from datetime import datetime, timezone
from types import SimpleNamespace

from fastapi.testclient import TestClient

import app.routers.auth as auth
from app.dependencies import get_user_repository
from app.main import app


def test_registration_is_rate_limited_per_visitor_address(monkeypatch):
    class FakeUsers:
        def __init__(self) -> None:
            self.next_id = 1

        def get_by_email(self, email):
            return None

        def create(self, email, hashed_password):
            user = SimpleNamespace(
                id=self.next_id,
                email=email,
                is_active=True,
                is_premium=False,
                tier="free",
                created_at=datetime.now(timezone.utc),
            )
            self.next_id += 1
            return user

    users = FakeUsers()
    monkeypatch.setattr(auth, "hash_password", lambda password: "hashed")
    monkeypatch.setitem(app.dependency_overrides, get_user_repository, lambda: users)

    with TestClient(app, client=("198.51.100.27", 12345)) as client:
        responses = [
            client.post(
                "/api/v1/auth/register",
                json={"email": f"user{index}@example.com", "password": "secret123"},
            )
            for index in range(6)
        ]

    assert [response.status_code for response in responses] == [201, 201, 201, 201, 201, 429]
