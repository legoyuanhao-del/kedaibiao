"""A dedicated, assignment-only identity; never a website user or generic worker."""
from __future__ import annotations
import hashlib
import hmac
import re
import secrets
import time
import uuid
from fastapi import HTTPException
from app.core.database import get_db

_TASK = r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
_ALLOWED = {
    'POST': [r'/api/motion-agent/v1/local-tasks', r'/api/motion-agent/v1/claims', rf'/api/motion-agent/v1/tasks/{_TASK}/(?:heartbeat|failure|claim)'],
    'GET': [rf'/api/motion-agent/v1/tasks/{_TASK}/(?:input|receipt)'],
    'PUT': [rf'/api/motion-agent/v1/tasks/{_TASK}/artifact'],
}

def allowed(method: str, path: str) -> bool:
    return any(re.fullmatch(pattern, path) for pattern in _ALLOWED.get(method.upper(), []))

def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()

def authenticate(token: str) -> dict:
    if not re.fullmatch(r'ma_[A-Za-z0-9_-]{43}', token):
        raise HTTPException(401, 'invalid motion credential')
    with get_db() as db:
        agent = db.execute('SELECT * FROM motion_agents WHERE token_hash=?', (token_hash(token),)).fetchone()
    if not agent or not agent['enabled'] or agent['expires_at'] <= time.time():
        raise HTTPException(401, 'invalid motion credential')
    return {'id': agent['id'], 'expires_at': agent['expires_at']}

def assert_active(db, agent_id: str):
    row = db.execute('SELECT enabled,expires_at,created_by FROM motion_agents WHERE id=?', (agent_id,)).fetchone()
    if not row or not row['enabled'] or row['expires_at'] <= time.time():
        raise HTTPException(401, 'invalid motion credential')
    return row

def create_agent(name: str, lifetime_seconds: int, user_id: int) -> dict:
    if type(lifetime_seconds) is not int or not 60 <= lifetime_seconds <= 2592000:
        raise HTTPException(422, 'motion credential lifetime must be 60..2592000 seconds')
    token = 'ma_' + secrets.token_urlsafe(32)
    ident = str(uuid.uuid4()); now = time.time()
    with get_db() as db:
        db.execute('INSERT INTO motion_agents(id,name,token_hash,enabled,expires_at,created_by,created_at) VALUES(?,?,?,1,?,?,?)',
                   (ident, name, token_hash(token), now + lifetime_seconds, user_id, now))
    return {'agentId': ident, 'token': token, 'expiresAt': now + lifetime_seconds}


def credential_status(agent_id: str) -> dict:
    """仅管理员路由调用；指纹用于并发轮换核对，不返回明文凭据。"""
    with get_db() as db:
        row = db.execute('SELECT * FROM motion_agents WHERE id=?', (agent_id,)).fetchone()
    if not row:
        raise HTTPException(404, 'motion agent not found')
    return {'agentId': row['id'], 'name': row['name'], 'enabled': bool(row['enabled']),
            'expiresAt': row['expires_at'], 'credentialFingerprint': row['token_hash']}


def rotate_agent(agent_id: str, lifetime_seconds: int, expected_fingerprint: str) -> dict:
    """同一身份原子换钥匙；不重建任务、不恢复撤销、不赋予制作端续权。"""
    if type(lifetime_seconds) is not int or not 60 <= lifetime_seconds <= 2592000:
        raise HTTPException(422, 'motion credential lifetime must be 60..2592000 seconds')
    if not re.fullmatch(r'[0-9a-f]{64}', expected_fingerprint):
        raise HTTPException(422, 'invalid credential fingerprint')
    token = 'ma_' + secrets.token_urlsafe(32)
    now = time.time()
    with get_db() as db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute('SELECT * FROM motion_agents WHERE id=?', (agent_id,)).fetchone()
        if not row:
            raise HTTPException(404, 'motion agent not found')
        if not row['enabled']:
            raise HTTPException(409, 'revoked motion identity cannot be renewed')
        if not hmac.compare_digest(row['token_hash'], expected_fingerprint):
            raise HTTPException(409, 'motion credential changed; inspect current status before retry')
        db.execute('UPDATE motion_agents SET token_hash=?,expires_at=? WHERE id=?',
                   (token_hash(token), now + lifetime_seconds, agent_id))
    return {'agentId': agent_id, 'token': token, 'expiresAt': now + lifetime_seconds,
            'credentialFingerprint': token_hash(token), 'previousCredentialInvalidated': True}

def revoke_agent(agent_id: str):
    with get_db() as db:
        db.execute('BEGIN IMMEDIATE')
        if not db.execute('SELECT id FROM motion_agents WHERE id=?', (agent_id,)).fetchone():
            raise HTTPException(404, 'motion agent not found')
        db.execute('UPDATE motion_agents SET enabled=0 WHERE id=?', (agent_id,))
        # A sealed package is finished even if its transfer is pending. Revocation
        # cannot turn it back into unknown execution or permit reproduction.
        # Conversely, an unconfirmed remote process still occupies its global slot.
        now = time.time()
        db.execute("""UPDATE motion_tasks SET status=CASE
          WHEN status IN ('producing','uploaded','validating','execution_unknown') AND mode='manual'
            AND NOT EXISTS (SELECT 1 FROM motion_attempts m
              WHERE m.task_id=motion_tasks.id AND m.attempt=motion_tasks.attempt
              AND m.package_sha256 IS NOT NULL AND m.upload_key IS NOT NULL)
          THEN 'execution_unknown' ELSE 'cancelled' END,error_code='agent_revoked',updated_at=?
          WHERE agent_id=? AND status IN
            ('queued','retry_wait','leased','producing','produced','uploaded','validating','execution_unknown')""", (now, agent_id))
        # 仅已明确取消的任务退款；未知执行仍需管理员确认停止，避免重复制作。
        from app.services.motion_requests import apply_terminal
        for task in db.execute("SELECT * FROM motion_tasks WHERE agent_id=? AND status='cancelled' AND error_code='agent_revoked'", (agent_id,)).fetchall():
            apply_terminal(db, task, 'cancelled', 'agent_revoked')
        # Existing integrated public works retain the original source-based read
        # contract: rotating a producer credential is not source withdrawal.
        db.execute("""UPDATE motion_attempts SET status=(SELECT t.status FROM motion_tasks t WHERE t.id=motion_attempts.task_id),
          error_code='agent_revoked',updated_at=? WHERE agent_id=? AND EXISTS
          (SELECT 1 FROM motion_tasks t WHERE t.id=motion_attempts.task_id
           AND t.attempt=motion_attempts.attempt AND t.error_code='agent_revoked')""", (now, agent_id))
    return {'agentId': agent_id, 'enabled': False}
