"""官方注册字段错误合同；ASGI内存调用，不启动服务或连接Core。"""
from __future__ import annotations
import asyncio
import concurrent.futures
import json
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'server'))
from app.core import database
from app.services import account_identity as identity, mature_auth
from fastapi import FastAPI, HTTPException
from supertokens_python import init,InputAppInfo,SupertokensConfig
from supertokens_python.framework.fastapi import get_middleware
from supertokens_python.recipe import emailpassword,session
from supertokens_python.recipe.emailpassword.types import FormField
from supertokens_python.recipe.emailpassword.exceptions import FieldError
from supertokens_python.types import GeneralErrorResponse
import httpx

REPORT=Path(sys.argv[1]).resolve();REPORT.mkdir(parents=True,exist_ok=True)
DB=REPORT/'field-contract.sqlite'
if DB.exists():raise RuntimeError('拒绝覆盖既有文件')
database.DB_PATH=DB
conn=sqlite3.connect(DB)
conn.executescript("CREATE TABLE users(id INTEGER PRIMARY KEY,auth_user_id TEXT UNIQUE,email TEXT UNIQUE,email_verified INTEGER DEFAULT 0,role TEXT,credits INTEGER);INSERT INTO users VALUES(1,'fixture-core','owner@preview.example',1,'user',381);")
database._migrate_account_identity(conn);conn.commit();conn.close()
identity.complete_username(1,'TakenName')
results=[]
async def original_signup(form_fields,*args):
    values={f.id:f.value for f in form_fields}
    if values['email']=='business-conflict@preview.example':raise HTTPException(409,'旧业务邮箱冲突')
    if values['email']=='unknown@preview.example':raise TimeoutError('synthetic Core outcome unknown')
    identity.reserve_username(values['username'],values['email'])
    return GeneralErrorResponse('probe-only')
async def original_signin(*args):return GeneralErrorResponse('probe-only')
def override(impl):
    impl.sign_up_post=original_signup
    impl.sign_in_post=original_signin
    return mature_auth._emailpassword_api_override(impl)
init(app_info=InputAppInfo(app_name='field-contract',api_domain='http://localhost',website_domain='http://localhost',api_base_path='/api/auth',website_base_path='/auth'),supertokens_config=SupertokensConfig(connection_uri='http://127.0.0.1:8816'),framework='fastapi',recipe_list=[emailpassword.init(sign_up_feature=emailpassword.InputSignUpFeature(form_fields=[emailpassword.InputFormField(id='username',validate=identity.validate_username),emailpassword.InputFormField(id='email',validate=identity.validate_login_identifier)]),override=emailpassword.InputOverrideConfig(apis=override)),session.init()])
app=FastAPI();app.add_middleware(get_middleware())
async def main():
    from supertokens_python.querier import Querier
    from supertokens_python.recipe.emailpassword.recipe import EmailPasswordRecipe
    # 如任何SDK路径意外尝试Core请求，测试立即失败，绝不访问现役Core。
    with patch.object(Querier,'send_get_request',AsyncMock(side_effect=AssertionError('unexpected Core GET'))),patch.object(Querier,'send_post_request',AsyncMock(side_effect=AssertionError('unexpected Core POST'))):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://localhost') as client:
            for name in ['TakenName','tAkEnNaMe']:
                response=await client.post('/api/auth/signup',json={'formFields':[{'id':'email','value':'different@preview.example'},{'id':'password','value':'synthetic-pass-A1!'},{'id':'username','value':name}]})
                assert response.status_code==200,response.status_code
                assert response.json()=={'status':'FIELD_ERROR','formFields':[{'id':'username','error':'用户名已被使用，请换一个'}]},response.json()
        results.append('真实SDK ASGI注册API重名及大小写重名均HTTP200/username FIELD_ERROR')
        api=EmailPasswordRecipe.get_instance().api_implementation
        for email,expected in [('business-conflict@preview.example',HTTPException),('unknown@preview.example',TimeoutError)]:
            try:await api.sign_up_post([FormField('email',email),FormField('password','synthetic-pass'),FormField('username','FreeName')],'public',None,False,None,{})
            except expected as exc:
                assert not isinstance(exc,FieldError)
                if isinstance(exc,HTTPException):assert exc.status_code==409
            else:raise AssertionError('other errors must not become username FIELD_ERROR')
        results.append('旧业务邮箱冲突保留409/Core未知异常不吞成字段占用')
    try:identity.complete_username(1,'takenname')
    except identity.UsernameAlreadyTaken as exc:assert exc.status_code==409
    else:raise AssertionError('补名API应保持409')
    results.append('补名专用异常继续HTTP409')
    def attempt(i):
        try:identity.reserve_username('RaceName','race'+str(i)+'@preview.example');return 'OK'
        except identity.UsernameAlreadyTaken:return 'TAKEN'
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:out=list(pool.map(attempt,range(8)))
    assert out.count('OK')==1 and out.count('TAKEN')==7,out
    results.append('8并发同名仅1占用成功且7个明确占用异常')
    with database.get_db() as db:owner=db.execute('SELECT owner FROM account_username_claims LIMIT 1').fetchone()['owner']
    with patch.object(identity.secrets,'token_hex',return_value=owner):
        try:identity.reserve_username('OtherConstraint')
        except sqlite3.IntegrityError:pass
        else:raise AssertionError('owner唯一约束不能误报用户名占用')
    results.append('非用户名约束错误保留原异常')
asyncio.run(main())
(REPORT/'field-contract-results.json').write_text(json.dumps({'count':len(results),'passed':results,'real_sdk':'0.31.3','core_accessed':False,'http_mode':'ASGI in-process, no service'},ensure_ascii=False,indent=2))
DB.unlink()
print(json.dumps({'passed':len(results),'cases':results},ensure_ascii=False))
