import contextvars
import hashlib
import hmac
import re
import secrets
import time

from fastapi import HTTPException, Request

from app.core.database import get_db

SESSION_SECONDS = 7200
MAX_SESSION_SECONDS = 7 * 86400
TOKEN_PATTERN = re.compile(r'[0-9a-f]{64}')
_current_admin = contextvars.ContextVar('independent_admin_session', default=None)


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def clear():
    _current_admin.set(None)


def current_user():
    return _current_admin.get()


def bearer(request):
    value = request.headers.get('authorization', '')
    return value[7:] if value.startswith('Bearer ') else ''


def has_session(request):
    """Recognize even expired/revoked backend tokens without consuming legacy sessions."""
    token = bearer(request)
    if not TOKEN_PATTERN.fullmatch(token):
        return False
    with get_db() as db:
        return db.execute('SELECT 1 FROM admin_sessions WHERE token_hash=?',
                          (token_hash(token),)).fetchone() is not None


def require_valid_user(row, expired=False):
    if not row:
        raise HTTPException(401, {'code': 'ADMIN_SESSION_EXPIRED' if expired else 'ADMIN_SESSION_INVALID'})
    if row['role'] != 'admin' or row['banned']:
        raise HTTPException(403, {'code': 'ADMIN_REQUIRED'})
    return row


def authenticate(request):
    token = bearer(request)
    if not TOKEN_PATTERN.fullmatch(token):
        raise HTTPException(401, {'code': 'ADMIN_SESSION_INVALID'})
    with get_db() as db:
        row = db.execute('''SELECT u.id,u.phone,u.email,u.role,u.banned,s.token_hash,s.expires_at,s.revoked_at
            FROM admin_sessions s JOIN users u ON u.id=s.user_id WHERE s.token_hash=?''', (token_hash(token),)).fetchone()
    require_valid_user(row)
    if row['revoked_at'] is not None or row['expires_at'] <= time.time():
        raise HTTPException(401, {'code': 'ADMIN_SESSION_EXPIRED'})
    from app.services.mature_auth import require_private_proxy_owner
    require_private_proxy_owner(request, row)
    _current_admin.set(dict(row))
    return dict(row)


def login(identifier, password):
    with get_db() as db:
        row = db.execute('''SELECT id,phone,email,username,role,banned,password_hash FROM users
            WHERE lower(email)=lower(?) OR phone=? OR username=?''', (identifier, identifier, identifier)).fetchone()
    require_valid_user(row)
    from app.api.shared import _verify_password
    if not row['password_hash'] or not _verify_password(password, row['password_hash']):
        raise HTTPException(401, {'code': 'ADMIN_CREDENTIALS_INVALID'})
    return row


def issue(user_id):
    token = secrets.token_hex(32)
    now = time.time()
    with get_db() as db:
        db.execute('DELETE FROM admin_sessions WHERE user_id=? AND (revoked_at IS NOT NULL OR expires_at<?)', (user_id, now))
        db.execute('INSERT INTO admin_sessions(token_hash,user_id,created_at,expires_at) VALUES(?,?,?,?)',
                   (token_hash(token), user_id, now, now + SESSION_SECONDS))
    return token, now + SESSION_SECONDS


def renew(token):
    with get_db() as db:
        row = db.execute('SELECT created_at FROM admin_sessions WHERE token_hash=?', (token_hash(token),)).fetchone()
        expires = min(time.time() + SESSION_SECONDS, row['created_at'] + MAX_SESSION_SECONDS)
        db.execute('UPDATE admin_sessions SET expires_at=? WHERE token_hash=?', (expires, token_hash(token)))
    return expires


def revoke(token):
    with get_db() as db:
        db.execute('UPDATE admin_sessions SET revoked_at=? WHERE token_hash=?', (time.time(), token_hash(token)))


def revoke_legacy(token, user_id):
    if not TOKEN_PATTERN.fullmatch(token):
        raise HTTPException(400, {'code': 'ADMIN_SESSION_INVALID'})
    with get_db() as db:
        row = db.execute('SELECT user_id FROM sessions WHERE token=?', (token,)).fetchone()
        if not row or row['user_id'] != user_id:
            raise HTTPException(403, {'code': 'ADMIN_SESSION_OWNER_MISMATCH'})
        db.execute('DELETE FROM sessions WHERE token=?', (token,))


def verify_fingerprint(token, expected):
    return hmac.compare_digest(token_hash(token), expected)
