"""用户名只绑定稳定身份；占名先落库，未知Core结果保留现场而不再次放号。"""
from __future__ import annotations
import re
import secrets
import sqlite3
from fastapi import HTTPException
from app.core.database import get_db

class UsernameAlreadyTaken(HTTPException):
    """只表示已经确认的用户名占用；普通补名API保持HTTP409。"""
    def __init__(self):
        super().__init__(409, '用户名已被使用，请换一个')


RESERVED = frozenset('admin administrator root system support security api auth login logout signup register account me help'.split())

def identity_verified(user):
    return bool(user and (user.get('email_verified') or user.get('phone_masked')))

def normalize_username(value):
    name = value.strip() if isinstance(value, str) else ''
    if not re.fullmatch(r'[A-Za-z0-9_]{3,24}', name):
        raise HTTPException(400, '用户名须为3–24位英文字母、数字或下划线')
    if name.lower() in RESERVED:
        raise HTTPException(400, '此用户名为系统保留名称')
    return name

async def validate_username(value, tenant_id):
    try:
        normalize_username(value)
    except HTTPException as exc:
        return exc.detail
    return None

async def validate_login_identifier(value, tenant_id):
    # SDK的同一email字段同时验证注册和登录；注册入口另做真实邮箱校验。
    if not isinstance(value, str) or not value.strip() or len(value) > 254:
        return '请输入用户名或邮箱'
    return None

def reserve_username(value, email=None, *, signup=False):
    name = normalize_username(value)
    owner = secrets.token_hex(24)
    try:
        with get_db() as db:
            db.execute('BEGIN IMMEDIATE')
            existing = db.execute('SELECT * FROM account_username_claims WHERE username=? COLLATE NOCASE', (name,)).fetchone()
            if email and existing and existing['email'] == email.strip().lower():
                db.execute('UPDATE account_username_claims SET attempts=attempts+1 WHERE owner=?', (existing['owner'],))
                return name, existing['owner'], True
            if db.execute('SELECT 1 FROM users WHERE username=? COLLATE NOCASE', (name,)).fetchone():
                raise UsernameAlreadyTaken()
            if signup:
                from .runtime_ops import admit
                admit(db, 'register', owner)
            db.execute('INSERT INTO account_username_claims(username, owner, email) VALUES (?,?,?)', (name, owner, email.strip().lower() if email else None))
    except sqlite3.IntegrityError:
        # 只将确实存在的同名行归为字段占用；owner等其它约束错误保留原异常。
        with get_db() as db:
            occupied = db.execute('SELECT 1 FROM users WHERE username=? COLLATE NOCASE', (name,)).fetchone() or db.execute('SELECT 1 FROM account_username_claims WHERE username=? COLLATE NOCASE', (name,)).fetchone()
        if occupied:
            raise UsernameAlreadyTaken() from None
        raise
    return name, owner, False

def release_claim(name, owner):
    with get_db() as db:
        db.execute('BEGIN IMMEDIATE')
        removed = db.execute('DELETE FROM account_username_claims WHERE username=? COLLATE NOCASE AND owner=? AND auth_user_id IS NULL AND attempts=1', (name, owner))
        if removed.rowcount:
            db.execute("DELETE FROM runtime_daily_admissions WHERE kind='register' AND admission_key=?", (owner,))

def bind_signup(name, owner, auth_user_id, email):
    with get_db() as db:
        db.execute('BEGIN IMMEDIATE')
        claim = db.execute('SELECT * FROM account_username_claims WHERE username=? COLLATE NOCASE AND owner=?', (name, owner)).fetchone()
        if claim and claim['auth_user_id'] == auth_user_id:
            return
        if not claim or claim['auth_user_id']:
            raise HTTPException(409, '注册状态需要核查，请稍后重试')
        # 不按输入邮箱查询并接管旧行；唯一邮箱冲突让事务明确失败。
        existing = db.execute('SELECT id,username FROM users WHERE auth_user_id=?', (auth_user_id,)).fetchone()
        if existing:
            if existing['username'] and existing['username'].lower() != name.lower():
                raise HTTPException(409, '该身份已设置其他用户名')
            db.execute('UPDATE users SET username=? WHERE id=?', (name, existing['id']))
        else:
            db.execute("INSERT INTO users(auth_user_id,email,email_verified,username,role,credits) VALUES (?,?,0,?,'user',0)", (auth_user_id, email.lower().strip(), name))
        db.execute('UPDATE account_username_claims SET auth_user_id=? WHERE owner=?', (auth_user_id, owner))

def complete_username(user_id, value):
    name, owner, _ = reserve_username(value)
    try:
        with get_db() as db:
            # 同一旧号同时选不同名字，读取到写入必须共用短写事务。
            db.execute('BEGIN IMMEDIATE')
            user = db.execute('SELECT * FROM users WHERE id=?', (user_id,)).fetchone()
            if not user or not user['auth_user_id']:
                raise HTTPException(403, '请使用正式邮箱账号登录')
            if user['username']:
                raise HTTPException(409, '用户名已设置，一期不支持更改')
            changed = db.execute('UPDATE users SET username=? WHERE id=? AND username IS NULL', (name, user_id))
            if changed.rowcount != 1:
                raise HTTPException(409, '用户名已设置，请刷新账号状态')
            db.execute('UPDATE account_username_claims SET auth_user_id=? WHERE owner=?', (user['auth_user_id'], owner))
    except BaseException:
        release_claim(name, owner)
        raise
    return {'status': 'OK', 'username': name}

async def resolve_login_email(identifier):
    value = identifier.strip()
    if '@' in value:
        return value.lower()
    with get_db() as db:
        user = db.execute('SELECT auth_user_id FROM users WHERE username=? COLLATE NOCASE', (value,)).fetchone()
    if not user or not user['auth_user_id']:
        return None
    from supertokens_python.asyncio import get_user
    core = await get_user(user['auth_user_id'])
    emails = list(core.emails or []) if core else []
    return str(emails[0]).lower() if len(emails) == 1 else None
