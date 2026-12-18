"""R07邮件适配的离线边界检查，不向外部邮箱发信、不使用真实密钥。"""
import asyncio
import ast
from html import unescape
from html.parser import HTMLParser
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import HTTPException
from app.services import mature_auth as auth
from app.services import account_mail as ses

checks = []
def check(condition, name):
    assert condition, name
    checks.append(name)

def template(reset=False, to='round3@preview.example'):
    return SimpleNamespace(user=SimpleNamespace(email=to), email_verify_link=None if reset else 'https://example.invalid/auth/verify-email?token=fake', password_reset_link='https://example.invalid/auth/reset-password?token=fake' if reset else None)

async def rejected(operation, status, name):
    try: await operation
    except HTTPException as exc: check(exc.status_code == status and 'secret' not in exc.detail, name)
    else: raise AssertionError(name)

async def main():
    tree=ast.parse(Path('server/app/main.py').read_text())
    function=next(node for node in ast.walk(tree) if isinstance(node,ast.FunctionDef) and node.name=='_is_public_read')
    scope={}
    exec(compile(ast.Module(body=[function],type_ignores=[]),'main-public-read','exec'),scope)
    gate=scope['_is_public_read']
    check(gate('GET','/api/auth-status'),'精确匿名GET状态可读')
    check(all(not gate(method,'/api/auth-status') for method in ('POST','PUT','DELETE','PATCH','HEAD')),'其他方法没有放行')
    check(all(not gate('GET',path) for path in ('/api/auth-status/','/api/auth-status-extra','/api/me/ledger')),'不放行类似路径或账本')

    with patch.dict(os.environ, {}, clear=True):
        check(ses.ses_settings_from_env() is None, 'SES缺密钥/模板明确未配置')
        await rejected(auth._UnavailableEmailDelivery().send_email(template(), {}),503,'未配置邮件不能虚报成功')
    settings = dict(secret_id='test-id',secret_key='test-key',region='ap-guangzhou',from_address='noreply@example.invalid',verify_template='11',reset_template='12')
    headers=ses.ses_headers(b'{"hello":1}',settings,1551113065)
    check(headers['X-TC-Timestamp']=='1551113065' and '/2019-02-25/ses/tc3_request' in headers['Authorization'],'TC3使用UTC日期和SES凭据范围')
    check(headers['Authorization'] != ses.ses_headers(b'{"hello":2}',settings,1551113065)['Authorization'],'签名绑定实际发送字节')
    requests=[]
    answer={'Response':{'MessageId':'accepted-only','RequestId':'fake'}}
    def transport(request):
        requests.append(request)
        return httpx.Response(200,json=answer)
    original=httpx.AsyncClient
    def client(**kwargs):return original(transport=httpx.MockTransport(transport),**kwargs)
    with patch.dict(os.environ, {'BLIH_WEBSITE_DOMAIN':'https://example.invalid'}, clear=True),patch.object(ses.httpx,'AsyncClient',client):
        service=ses.TencentSesDelivery(settings)
        await service.send_email(template(),{})
        await service.send_email(template(True),{})
        bodies=[json.loads(x.content) for x in requests]
        check([x['Template']['TemplateID'] for x in bodies]==[11,12],'验证/找回各用配置模板')
        check([json.loads(x['Template']['TemplateData']) for x in bodies] == [
            {"product_name": "B站课代表", "action_url": template().email_verify_link},
            {"product_name": "B站课代表", "action_url": template(True).password_reset_link},
        ], "原模板保留完整链接和默认署名")
        check(all(x.url.host=='ses.tencentcloudapi.com' and x.headers['x-tc-action']=='SendEmail' for x in requests),'只调用SES固定HTTPS端点')
        answer={'Response':{'Error':{'Code':'InvalidParameterValue.TemplateID','Message':'secret internal detail'}}}
        await rejected(service.send_email(template(),{}),503,'供应商拒绝不能变成发送成功或泄露原始错误')
        answer={'Response':{'RequestId':'no-message-id'}}
        await rejected(service.send_email(template(),{}),503,'缺少接受回执不能变成发送成功')
        await rejected(service.send_email(SimpleNamespace(user=SimpleNamespace(email='x@preview.example'),email_verify_link='https://other.invalid/auth/verify-email?token=fake'),{}),503,'验证链接必须回到配置的网站域名')
        answer = {"Response": {"MessageId": "accepted-only"}}
        message = template()
        await ses.TencentSesDelivery({**settings, "product_name": "示例署名"}).send_email(message, {})
        body = json.loads(requests[-1].content)
        check(json.loads(body["Template"]["TemplateData"]) == {
            "product_name": "示例署名", "action_url": message.email_verify_link,
        }, "原模板可明确配置署名并保留完整链接")
        sent = len(requests)
        message.password_reset_link = template(True).password_reset_link
        await rejected(service.send_email(message, {}), 503, "拒绝同一份邮件载荷同时包含验证和重置链接")
        message = template()
        message.email_verify_link = 123
        await rejected(service.send_email(message, {}), 503, "拒绝非字符串链接")
        await rejected(ses.TencentSesDelivery({**settings, "product_name": "bad\r\nheading"})
                       .send_email(template(), {}), 503, "直接构造发信适配器也会拒绝署名中的换行")
        check(len(requests) == sent, "歧义链接和非法署名均在外呼前拒绝")
        service = ses.TencentSesDelivery({
            **settings, "template_origin": "https://example.invalid", "product_name": "课代表",
        })
        query = "token=fake%2Fvalue&rid=emailverification&tenantId=public"
        for path, field, prefix in (
            ("/auth/verify-email", "action_path", "https://example.invalid/"),
            ("/auth/change-email", "action_path", "https://example.invalid/"),
            ("/auth/reset-password", "action_query", "https://example.invalid/auth/reset-password?"),
        ):
            message = template(reset=field == "action_query")
            setattr(message, "email_verify_link" if field == "action_path" else "password_reset_link",
                    f"https://example.invalid{path}?{query}")
            await service.send_email(message, {})
            body = json.loads(requests[-1].content)
            data = json.loads(body["Template"]["TemplateData"])
            check(set(data) == {field}, f"{path} 仅发送对应的固定域名模板变量")
            check("课代表" in body["Subject"] and "B站" not in body["Subject"], f"{path} 使用配置的邮件署名")
            check("&amp;" in data[field] and unescape(prefix + data[field]) == f"https://example.invalid{path}?{query}",
                  f"{path} 从 HTML 恢复完整路径与 URL 编码")

        class LinkParser(HTMLParser):
            def handle_starttag(self, tag, attrs):
                if tag == "a":
                    self.attrs = attrs

        message = template(True)
        message.password_reset_link = 'https://example.invalid/auth/reset-password?token=fake"&rid=emailpassword'
        await service.send_email(message, {})
        data = json.loads(json.loads(requests[-1].content)["Template"]["TemplateData"])
        parser = LinkParser()
        parser.feed(f'<a href="https://example.invalid/auth/reset-password?{data["action_query"]}">重置</a>')
        check("&quot;" in data["action_query"] and parser.attrs == [("href", message.password_reset_link)],
              "原样替换模板变量时，查询中的引号无法跳出 href 属性")
        sent = len(requests)
        for url in (
            "https://other.invalid/auth/verify-email?token=fake",
            "https://example.invalid/auth/unknown?token=fake",
            "https://example.invalid/auth/verify-email?token=fake#anchor",
            "https://example.invalid/auth/verify-email",
        ):
            message = template()
            message.email_verify_link = url
            await rejected(service.send_email(message, {}), 503, "固定域名邮件拒绝不完整或意外链接")
        with patch.dict(os.environ, {"BLIH_WEBSITE_DOMAIN": "https://changed.invalid"}):
            message = template()
            message.email_verify_link = "https://changed.invalid/auth/verify-email?token=fake"
            await rejected(service.send_email(message, {}), 503, "域名变更后拒绝发送旧模板")
        check(len(requests) == sent, "固定域名校验失败时没有提交腾讯云请求")
    class SlowClient:
        async def __aenter__(self):return self
        async def __aexit__(self,*args):pass
        async def post(self,*args,**kwargs):raise httpx.ReadTimeout('fake secret')
    with patch.dict(os.environ,{'BLIH_WEBSITE_DOMAIN':'https://example.invalid'},clear=True),patch.object(ses.httpx,'AsyncClient',lambda **kw: SlowClient()):
        await rejected(ses.TencentSesDelivery(settings).send_email(template(),{}),504,'供应商超时明确结果未知')
    with TemporaryDirectory(prefix='mail-check-',dir=os.environ['BILIUP_TEST_REPORT_DIR']) as td:
        td=Path(td)
        for name in ('id','key'):(td/name).write_text('test-only');(td/name).chmod(0o600)
        env={'BLIH_SES_SECRET_ID_FILE':str(td/'id'),'BLIH_SES_SECRET_KEY_FILE':str(td/'key'),'BLIH_SES_REGION':'ap-guangzhou','BLIH_SES_FROM':'noreply@example.invalid','BLIH_SES_VERIFY_TEMPLATE_ID':'11','BLIH_SES_RESET_TEMPLATE_ID':'12','BLIH_EMAIL_PROVIDER':'tencent_ses'}
        with patch.dict(os.environ,env,clear=True):
            check(isinstance(auth._configured_external_delivery(),ses.TencentSesDelivery),'完整配置选定SES通道')
            os.environ.update(BLIH_WEBSITE_DOMAIN="https://example.invalid",
                              BLIH_SES_TEMPLATE_ORIGIN="https://example.invalid")
            check(ses.ses_settings_from_env() is None, "固定域名模板缺少明确邮件署名时拒绝发信")
            os.environ["BLIH_SES_PRODUCT_NAME"] = "课代表"
            check(ses.ses_settings_from_env()["template_origin"] == "https://example.invalid", "固定模板域名与站点一致")
            for bad_origin in ("https://example.invalid:8443", "https://example.invalid:443",
                               "https://example.invalid:bad", "https://example.invalid:"):
                with patch.dict(os.environ, {"BLIH_WEBSITE_DOMAIN": bad_origin,
                                             "BLIH_SES_TEMPLATE_ORIGIN": bad_origin}):
                    check(ses.ses_settings_from_env() is None, "固定模板拒绝带端口或无效端口的来源")
            os.environ["BLIH_SES_TEMPLATE_ORIGIN"] = "https://other.invalid"
            check(ses.ses_settings_from_env() is None, "固定模板域名不一致时发信配置不可用")
            del os.environ["BLIH_SES_TEMPLATE_ORIGIN"]
            (td/'key').chmod(0o644)
            check(ses.ses_settings_from_env() is None,'凭据文件可被其他用户读取时拒绝使用')
            (td/'key').chmod(0o600)
            os.environ['BLIH_SES_RESET_TEMPLATE_ID']='invalid'
            check(ses.ses_settings_from_env() is None,'无效模板ID明确不可用')
        with patch.dict(os.environ,{},clear=True):
            local=auth._LocalMailboxDelivery(str(td/'mail'))
            await rejected(local.send_email(template(to='someone@real.example'),{}),503,'本地收件箱拒绝向真实邮箱虚报成功')
            await local.send_email(template(),{})
            check(len(list((td/'mail').glob('*.json')))==1,'本地合成邮箱仅写受保护收件箱')
        with patch.dict(os.environ,{'BLIH_LOCAL_MAILBOX_DIR':str(td/'mail')},clear=True):
            state=await auth.account_service_status()
            check(not state['email_available'] and not state['registration_available'],'本地收件箱不能声明真实注册可用')
            check(set(state)=={'login_available','registration_available','email_available','phone_available','message','public_accounts_enabled'},'匿名状态不泄露地址/身份/凭据')
            check(state['phone_available'] is False,'仅配置邮箱时不开放短信入口')
    smtp=dict(host='smtp.example.invalid',port=465,username='test',password='test',from_addr='noreply@example.invalid',from_name='B站课代表',use_tls=True)
    with patch('aiosmtplib.send',AsyncMock(side_effect=RuntimeError('secret'))):
        await rejected(auth._SmtpDelivery(smtp).send_email(template(),{}),503,'SMTP拒绝也明确失败')
    with patch('aiosmtplib.send',AsyncMock(side_effect=asyncio.TimeoutError())):
        await rejected(auth._SmtpDelivery(smtp).send_email(template(),{}),504,'SMTP超时明确结果未知')
    print('PASS',len(checks),'离线检查（不是外部真实收信验收）')
    for name in checks:print(name)

asyncio.run(main())
