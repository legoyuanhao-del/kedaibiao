"""Replace only Core identity resolution in isolated HTTP scenarios."""

from unittest.mock import patch

from app.api import shared
from app.core.database import get_db
from app.services import mature_auth
from fastapi.testclient import TestClient


async def resolve_test_session(request):
    shared._set_request_auth_unavailable(False)
    token = request.headers.get("authorization", "").removeprefix("Bearer ")
    with get_db() as db:
        return db.execute(
            "SELECT u.* FROM users u JOIN sessions s ON s.user_id=u.id "
            "WHERE s.token=? AND u.banned=0", (token,),
        ).fetchone()


def account_test_client(create_app):
    mature_auth.resolve_user = resolve_test_session
    core_available = False

    def configured():
        return core_available

    # Skip the Core SDK at startup; exercise the application middleware with
    # its Core availability gate open and a resolver that only reads the fixture.
    with patch.object(mature_auth, "configured", configured):
        app = create_app()
    core_available = True
    return TestClient(app)
