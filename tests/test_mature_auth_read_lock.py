"""Exercise genuine SQLite transactions with only the upstream Core calls mocked."""

import asyncio
from contextlib import closing, contextmanager
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from fastapi import HTTPException
import pytest
from starlette.requests import Request
from supertokens_python import asyncio as core
from supertokens_python.recipe.emailverification import asyncio as email_verification
from supertokens_python.recipe.session.framework import fastapi as core_session

from app.core import database
from app.services import mature_auth


@pytest.fixture
def account(tmp_path, monkeypatch):
    path = tmp_path / "auth.db"
    monkeypatch.setattr(database, "DB_PATH", path)
    monkeypatch.setattr(database, "SQLITE_BUSY_TIMEOUT_S", 0.1)
    monkeypatch.setenv("BLIH_SIGNUP_BONUS_AMOUNT", "300")
    with closing(sqlite3.connect(path)) as db:
        db.executescript(database.SCHEMA)
        assert db.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)

    container = Mock()
    container.get_user_id.return_value = "fixture-core-id"
    recipe_id = object()
    container.get_recipe_user_id.return_value = recipe_id
    session = Mock(return_value=AsyncMock(return_value=container))
    def core_user(email, *, advertised_emails=None):
        return SimpleNamespace(
            emails=[email] if advertised_emails is None else advertised_emails,
            login_methods=[SimpleNamespace(recipe_id="emailpassword", recipe_user_id=recipe_id, email=email)],
        )

    get_user = AsyncMock(return_value=core_user("member@example.invalid"))
    verified = AsyncMock(return_value=True)
    monkeypatch.setattr(mature_auth, "configured", lambda: True)
    monkeypatch.setattr(core_session, "verify_session", session)
    monkeypatch.setattr(core, "get_user", get_user)
    monkeypatch.setattr(email_verification, "is_email_verified", verified)

    observed = []
    before_write = None

    @contextmanager
    def traced_connection():
        with actual_connection() as db:
            db.set_trace_callback(observed.append)

            class ObservedConnection:
                def execute(self, sql, *args):
                    if sql == "BEGIN IMMEDIATE" and before_write:
                        before_write()
                    return db.execute(sql, *args)

                def __getattr__(self, name):
                    return getattr(db, name)

            yield ObservedConnection()

    actual_connection = database.get_db
    monkeypatch.setattr(database, "get_db", traced_connection)

    def resolve(url="/api/me"):
        request = Request({"type": "http", "path": url, "headers": [], "method": "GET"})
        user = asyncio.run(mature_auth.resolve_user(request))
        assert session.call_args.kwargs["check_database"] is True
        get_user.assert_awaited_with("fixture-core-id")
        verified.assert_awaited_with(recipe_id, email=get_user.return_value.login_methods[0].email.strip().lower())
        assert request.state.account_session is container
        assert request.state.account_identified_user_id
        return user

    def resolve_missing_core_email():
        request = Request({"type": "http", "path": "/api/me", "headers": [], "method": "GET"})
        verified.reset_mock()
        assert asyncio.run(mature_auth.resolve_user(request)) is None
        verified.assert_not_awaited()
        assert getattr(request.state, "account_identified_user_id", None) is None

    def insert(email="member@example.invalid", auth_id="fixture-core-id", email_verified=1):
        with sqlite3.connect(path) as db:
            return db.execute(
                "INSERT INTO users (email,auth_user_id,email_verified,role,credits) VALUES (?,?,?,'user',0)",
                (email, auth_id, email_verified),
            ).lastrowid

    def bonus_entries():
        with sqlite3.connect(path) as db:
            return db.execute(
                "SELECT user_id, amount, billing_key FROM ledger_entries WHERE entry_type='admin_adjust'"
            ).fetchall()

    def set_race(callback):
        nonlocal before_write
        before_write = callback

    return SimpleNamespace(
        path=path, resolve=resolve, insert=insert, bonus_entries=bonus_entries, core_user=core_user,
        observed=observed, verified=verified, get_user=get_user, set_race=set_race,
        resolve_missing_core_email=resolve_missing_core_email,
    )


def writes(trace):
    return [
        sql for sql in trace if sql.strip().upper().startswith(
            ("BEGIN IMMEDIATE", "UPDATE ", "INSERT ", "DELETE ", "REPLACE ")
        )
    ]


def test_repeated_get_has_no_write_lock_even_with_another_writer(account):
    user = account.resolve()
    account.observed.clear()
    with closing(sqlite3.connect(account.path)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        for _ in range(3):
            assert account.resolve()["id"] == user["id"]
        assert writes(account.observed) == []


def test_new_core_identity_creates_row_and_grants_once(account):
    user = account.resolve()
    assert (user["auth_user_id"], user["email_verified"], user["credits"]) == ("fixture-core-id", 1, 300)
    assert "BEGIN IMMEDIATE" in account.observed
    assert account.bonus_entries() == [(user["id"], 300, f"signup_bonus:{user['id']}")]


def test_existing_unbound_email_stays_unbound_with_409(account):
    old_id = account.insert(auth_id=None)
    with pytest.raises(HTTPException) as error:
        account.resolve()
    assert error.value.status_code == 409
    with sqlite3.connect(account.path) as db:
        assert db.execute("SELECT id,auth_user_id FROM users").fetchall() == [(old_id, None)]
    assert account.bonus_entries() == []


def test_verified_state_and_email_are_written_and_bonus_is_idempotent(account):
    old_id = account.insert(email="old@example.invalid", email_verified=0)
    account.verified.return_value = False
    assert account.resolve("/api/videos") is None
    assert account.bonus_entries() == []

    account.verified.return_value = True
    user = account.resolve()
    assert (user["id"], user["email"], user["email_verified"], user["credits"]) == (
        old_id, "member@example.invalid", 1, 300,
    )

    account.get_user.return_value = account.core_user("  Changed@EXAMPLE.INVALID  ")
    assert account.resolve()["email"] == "changed@example.invalid"
    account.get_user.return_value = account.core_user("changed@example.invalid", advertised_emails=[])
    account.observed.clear()
    assert account.resolve()["email"] == "changed@example.invalid"
    assert writes(account.observed) == []
    account.get_user.return_value = account.core_user(None, advertised_emails=[])
    account.observed.clear()
    account.resolve_missing_core_email()
    assert writes(account.observed) == []
    with sqlite3.connect(account.path) as db:
        assert db.execute("SELECT email FROM users WHERE id=?", (old_id,)).fetchone() == ("changed@example.invalid",)
    assert account.bonus_entries() == [(old_id, 300, f"signup_bonus:{old_id}")]


def test_missing_bonus_is_healed_without_rewriting_identity(account):
    user_id = account.insert()
    assert account.resolve()["credits"] == 300
    assert not any(sql.startswith("UPDATE users SET email") for sql in writes(account.observed))
    assert account.bonus_entries() == [(user_id, 300, f"signup_bonus:{user_id}")]


def test_racing_first_request_rechecks_under_the_lock(account):
    account.set_race(account.insert)
    user = account.resolve()
    assert "BEGIN IMMEDIATE" in account.observed
    assert not any(sql.startswith("INSERT INTO users") for sql in writes(account.observed))
    assert account.bonus_entries() == [(user["id"], 300, f"signup_bonus:{user['id']}")]
