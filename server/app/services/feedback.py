"""Small anonymous inbox. Atomic rolling-hour quota, no raw client address storage."""
import hashlib
import hmac
import os
import secrets
import time
from pathlib import Path
from fastapi import HTTPException
from app.core.database import get_db
from app.core.config import DATA_DIR


def ip_hash(address):
    key = os.getenv('FEEDBACK_IP_HASH_KEY', '')
    if not key:
        path = DATA_DIR / '.feedback-ip-key'
        # One stable random secret across web workers/restarts, excluded from public routes.
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(fd, 'w') as f:
                f.write(secrets.token_hex(32))
        if path.is_symlink() or path.stat().st_mode & 0o077:
            raise HTTPException(503, {'code':'FEEDBACK_CONFIG_UNSAFE'})
        key = path.read_text().strip()
    if len(key) < 32:
        raise HTTPException(503, {'code':'FEEDBACK_CONFIG_UNAVAILABLE'})
    return hmac.new(key.encode(), address.encode(), hashlib.sha256).hexdigest()


def submit(payload, address):
    if payload.website:
        raise HTTPException(400, {'code':'FEEDBACK_REJECTED','message':'留言未提交，请检查表单。'})
    hashed = ip_hash(address)
    now = int(time.time())
    with get_db() as db:
        db.execute('BEGIN IMMEDIATE')
        times = db.execute('SELECT created_at FROM user_feedback WHERE client_ip_hash=? AND created_at>? ORDER BY created_at', (hashed, now-3600)).fetchall()
        if len(times) >= 3:
            raise HTTPException(429, {'code':'FEEDBACK_RATE_LIMIT','message':'每小时最多发送3条留言，请稍后再试。'}, headers={'Retry-After':str(max(1,times[0]['created_at']+3600-now))})
        cursor = db.execute('INSERT INTO user_feedback(created_at,message,contact,video_key,source,client_ip_hash) VALUES(?,?,?,?,?,?)',
            (now,payload.message,payload.contact,payload.video_key or None,payload.source,hashed))
        return {'ok':True,'id':cursor.lastrowid,'message':'留言已送达，谢谢你的反馈。'}
