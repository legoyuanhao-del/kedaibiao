"""独立小 SQLite 边界，使用隔离身份验证。"""
from __future__ import annotations
import asyncio
import concurrent.futures
import json
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace
from unittest.mock import patch, AsyncMock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'server'))
from app.core import database
from app.services import account_identity as identity, mature_auth
from fastapi import HTTPException
from supertokens_python.types import RecipeUserId
from supertokens_python.recipe.emailpassword.interfaces import SignUpOkResult, SignInOkResult, EmailAlreadyExistsError, WrongCredentialsError


REPORT = Path(sys.argv[1]).resolve()
REPORT.mkdir(parents=True, exist_ok=True)
DB = REPORT / 'identity-unit.sqlite'
if DB.exists():
    raise RuntimeError('只允许新隔离测试库，拒绝覆盖既有文件')
database.DB_PATH = DB
conn = sqlite3.connect(DB)
conn.executescript("CREATE TABLE users(id INTEGER PRIMARY KEY,auth_user_id TEXT UNIQUE,email TEXT UNIQUE,email_verified INTEGER DEFAULT 0,role TEXT DEFAULT 'user',credits INTEGER DEFAULT 0); INSERT INTO users VALUES(7,'legacy-core','old@preview.example',1,'user',381);")
database._migrate_account_identity(conn)
database._migrate_account_identity(conn)
from app.core.stage4_schema import SCHEMA as stage4_schema
conn.executescript(stage4_schema)
conn.commit(); conn.close()
results = []
def record(name, fn):
    fn();results.append(name)
def dbread(sql,args=()):
    with database.get_db() as db:return db.execute(sql,args).fetchall()
def raises(code, fn):
    try:fn()
    except HTTPException as e:assert e.status_code==code;return
    raise AssertionError('expected HTTPException')

def formats():
    assert identity.normalize_username('  Foo_123 ') == 'Foo_123'
    for value in ['ab','a'*25,'中文名','foo-bar','admin','SUPPORT','foo bar',None]:raises(400,lambda:identity.normalize_username(value))
record('ASCII/strip/长度/系统保留词',formats)

def race():
    def attempt(_):
        try:return identity.reserve_username('SameName')[0]
        except HTTPException as exc:return exc.status_code
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:out=list(pool.map(attempt,range(8)))
    assert out.count('SameName')==1 and out.count(409)==7,out
    raises(409,lambda:identity.reserve_username('samename'))
record('8并发占名仅1成功与大小写冲突',race)

def legacy():
    identity.complete_username(7,'OldUser')
    user=dbread('SELECT * FROM users WHERE id=7')[0]
    assert user['auth_user_id']=='legacy-core' and user['credits']==381 and user['username']=='OldUser'
    raises(409,lambda:identity.complete_username(7,'OtherUser'))
    assert not dbread('SELECT * FROM account_username_claims WHERE username=?',('OtherUser',))
record('旧ID资产保留/补名/禁止改名/失败释放',legacy)

def same_user_different_names():
    import threading
    with database.get_db() as db:
        db.execute("INSERT INTO users(id,auth_user_id,email,credits) VALUES (8,'legacy-race','legacy-race@preview.example',727)")
    start = threading.Barrier(8)
    names = ['OldRace_' + str(i) for i in range(8)]
    def attempt(name):
        start.wait()
        try:
            return identity.complete_username(8, name)
        except HTTPException as exc:
            return {'status': exc.status_code}
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(attempt, names))
    successful = [item for item in outcomes if item['status'] == 'OK']
    assert len(successful) == 1 and sum(item['status'] == 409 for item in outcomes) == 7, outcomes
    user = dbread('SELECT * FROM users WHERE id=8')[0]
    assert user['username'] == successful[0]['username'] and user['credits'] == 727
    claims = dbread("SELECT * FROM account_username_claims WHERE username LIKE 'OldRace_%'")
    assert len(claims) == 1 and claims[0]['username'] == user['username'] and claims[0]['auth_user_id'] == 'legacy-race'
record('同一旧号8并发选不同名仅1成功且未采用占名全释放',same_user_different_names)


def bonus():
    with patch('app.services.credit_ledger.grant_signup_bonus') as grant:
        assert mature_auth.grant_signup_bonus_for_verified_user(email='old@preview.example',auth_user_id='attacker') is None
        assert mature_auth.grant_signup_bonus_for_verified_user(email='old@preview.example') is None
        grant.assert_not_called()
record('输入邮箱不能认领旧余额或赠分',bonus)

async def hooks():
    async def known_failure(*args):return EmailAlreadyExistsError()
    override=SimpleNamespace(sign_up=known_failure,sign_in=known_failure)
    mature_auth._emailpassword_function_override(override)
    result=await override.sign_up('dup@preview.example','unused','public',None,False,{'account_username':'KnownFail'})
    assert isinstance(result,EmailAlreadyExistsError)
    assert not dbread("SELECT * FROM account_username_claims WHERE username='KnownFail'")
    results.append('SDK已知失败释放本次占名')
    async def unknown(*args):raise TimeoutError('synthetic unknown')
    override=SimpleNamespace(sign_up=unknown,sign_in=known_failure)
    mature_auth._emailpassword_function_override(override)
    try:await override.sign_up('unknown@preview.example','unused','public',None,False,{'account_username':'UnknownName'})
    except TimeoutError:pass
    assert dbread("SELECT * FROM account_username_claims WHERE username='UnknownName'")
    raises(409,lambda:identity.reserve_username('UnknownName','other@preview.example'))
    results.append('SDK未知结果保留占名/不同邮箱不能抢占')
    core=SimpleNamespace(id='recover-core')
    recipe=RecipeUserId('recover-core')
    async def existing(*args):return EmailAlreadyExistsError()
    async def proof(*args):return SignInOkResult(core,recipe)
    override=SimpleNamespace(sign_up=existing,sign_in=proof)
    mature_auth._emailpassword_function_override(override)
    result=await override.sign_up('unknown@preview.example','unused','public',None,False,{'account_username':'UnknownName'})
    assert isinstance(result,SignUpOkResult)
    assert dbread("SELECT * FROM users WHERE auth_user_id='recover-core'")[0]['username']=='UnknownName'
    # 完成后的重试仍用同一身份，不新建钱包。
    await override.sign_up('unknown@preview.example','unused','public',None,False,{'account_username':'UnknownName'})
    assert len(dbread("SELECT * FROM users WHERE auth_user_id='recover-core'"))==1
    results.append('未知结果密码证明恢复/重复重试不新建钱包')
    # 同邮箱异名后Core失败，只有成功者占用和业务身份保留。
    async def success(*args):return SignUpOkResult(SimpleNamespace(id='new-core'),RecipeUserId('new-core'))
    override=SimpleNamespace(sign_up=success,sign_in=proof)
    mature_auth._emailpassword_function_override(override)
    await override.sign_up('new@preview.example','unused','public',None,False,{'account_username':'NewName'})
    override=SimpleNamespace(sign_up=existing,sign_in=proof)
    mature_auth._emailpassword_function_override(override)
    await override.sign_up('new@preview.example','unused','public',None,False,{'account_username':'OtherName'})
    assert not dbread("SELECT * FROM account_username_claims WHERE username='OtherName'")
    assert len(dbread("SELECT * FROM users WHERE email='new@preview.example'"))==1
    results.append('同邮箱异名Core冲突不留第二钱包/占名')
    # API层恢复必须在SDK会提前拒绝已存在邮箱的pre_auth_checks之前完成。
    from supertokens_python.recipe.emailpassword.types import FormField
    from supertokens_python.recipe.emailpassword.interfaces import SignInPostOkResult, SignUpPostOkResult
    original_api_signup = AsyncMock(return_value=EmailAlreadyExistsError())
    original_api_signin = AsyncMock(return_value=SignInPostOkResult(core, SimpleNamespace()))
    api = SimpleNamespace(sign_up_post=original_api_signup, sign_in_post=original_api_signin, password_reset_post=AsyncMock())
    mature_auth._emailpassword_api_override(api)
    options = SimpleNamespace(recipe_implementation=SimpleNamespace(sign_in=AsyncMock(return_value=SignInOkResult(core,recipe))))
    fields = [FormField('email','unknown@preview.example'),FormField('password','synthetic'),FormField('username','UnknownName')]
    recovered = await api.sign_up_post(fields,'public',None,False,options,{})
    assert isinstance(recovered,SignUpPostOkResult)
    original_api_signup.assert_not_called()
    invalid = await api.sign_up_post([FormField('email','invalid'),FormField('password','synthetic'),FormField('username','ValidName')],'public',None,False,options,{})
    assert invalid.status=='GENERAL_ERROR'
    results.append('真实SDK表单API恢复绕过提前占用检查/注册强制有效邮箱')

asyncio.run(hooks())
with database.get_db() as db:assert db.execute('PRAGMA integrity_check').fetchone()['integrity_check']=='ok'
(REPORT/'identity-unit-results.json').write_text(json.dumps({'passed':results,'count':len(results),'database':'identity-unit.sqlite','sdk':'0.31.3'},ensure_ascii=False,indent=2))
print(json.dumps({'passed':len(results),'cases':results},ensure_ascii=False))
