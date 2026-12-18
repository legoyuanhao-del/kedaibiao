"""正式ASGI/SQLite连接合同；库和文件仅report/runtime，禁止生产连接。"""
import argparse,base64,hashlib,json,os,sys
from pathlib import Path
parser=argparse.ArgumentParser();parser.add_argument('--source',default='.');parser.add_argument('--mode',choices=['main'],required=True);args=parser.parse_args()
source=Path(args.source).resolve();report=Path(os.environ['BILIUP_TEST_REPORT_DIR']);runtime=report/'runtime'/args.mode
runtime.mkdir(parents=True,exist_ok=True)
for p in runtime.glob('app.db*'):p.unlink()
os.environ['BLIH_DATA_DIR']=str(runtime);os.environ.pop('BLIH_SUPERTOKENS_CONNECTION_URI',None)
sys.path.insert(0,str(source/'server'))
from app.core import config
config.DATA_DIR=runtime;config.LIBRARY_DIR=runtime/'library';config.LIBRARY_DIR.mkdir(exist_ok=True)
from app.core import database
database.DATA_DIR=runtime;database.DB_PATH=runtime/'app.db';database.init_db()
from app.services.extension_authorizations import create_authorization,TOKEN_PREFIX,resolve_authorization
from app.api import shared

def pw(value):
 salt=b'0123456789abcdef';return salt.hex()+':'+hashlib.pbkdf2_hmac('sha256',value.encode(),salt,100000).hex()
with database.get_db() as db:
 user=db.execute("INSERT INTO users(phone,password_hash,role,username) VALUES('local-owner',?,'user','local_owner')",(pw('local-old'),)).lastrowid
 other=db.execute("INSERT INTO users(phone,password_hash,role,username) VALUES('local-other',?,'user','local_other')",(pw('local-other'),)).lastrowid
 adminrow=db.execute("SELECT id FROM users WHERE role='admin'").fetchone()
 admin=adminrow['id'] if adminrow else db.execute("INSERT INTO users(phone,password_hash,role) VALUES('local-admin',?,'admin')",(pw('local-admin'),)).lastrowid
 for token,uid in [('web-owner',user),('web-other',other),('web-admin',admin)]:db.execute('INSERT INTO sessions(token,user_id) VALUES(?,?)',(token,uid))
 def video(bv,p=1,**fields):
  cols={'bvid':bv,'page_number':p,'title':'隔离连接合同','url':'https://www.bilibili.com/video/'+bv,**fields}
  return db.execute('INSERT INTO videos('+','.join(cols)+') VALUES('+','.join('?' for _ in cols)+')',tuple(cols.values())).lastrowid
 vid=video('BV1xx411c7mD');non=video('BV1xx411c7mE',sub_category='非知识类',sub_category_status='not_recommended');raw=video('BV1xx411c7mF',1);video('BV1xx411c7mF',2)
 image=config.LIBRARY_DIR/'test.png';image.write_bytes(base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO/aDs0AAAAASUVORK5CYII='))
 ids=[]
 for v,t,f in [(vid,'summary_image','png'),(vid,'transcript','json'),(non,'summary_image','png'),(raw,'summary_image','png')]:ids.append(db.execute('INSERT INTO artifacts(video_id,artifact_type,path,format) VALUES(?,?,?,?)',(v,t,str(image),f)).lastrowid)
# main没有真实Core，只有网页身份解析用明确测试注入；有限码所有校验/对象权限不替身。
from fixture_account import account_test_client
import app.main as appmain
from fastapi.testclient import TestClient
checks=[]
def check(id,value,detail=None):
 checks.append({'id':id,'ok':bool(value),'detail':detail})
 if not value:print('FAIL',id,detail)
def headers(token):return {'Authorization':'Bearer '+token}
sys.path.insert(0, str(source / 'tests'))
from test_safety_refusal import fingerprints

with account_test_client(appmain.create_app) as client:
 web=headers('web-owner');otherweb=headers('web-other')
 from app.services.extension_authorizations import ensure_schema
 with database.get_db() as db:
  protected_before = fingerprints(db)
  catalogue_tables = {row['name'] for row in db.execute(
   "SELECT name FROM sqlite_schema WHERE type='table' AND name GLOB 'library_*'"
  )}
  assert catalogue_tables == {
   'library_index', 'library_index_changes', 'library_static_state', 'library_transcript_search',
  }
  phone_tables = {row['name'] for row in db.execute(
   "SELECT name FROM sqlite_schema WHERE type='table' AND name GLOB 'phone_*'"
  )}
  assert phone_tables == {'phone_auth_attempts'}
  assert protected_before['tables'] - len(catalogue_tables | phone_tables) == 89
  assert len(protected_before['protected']) == 21
  before=[dict(x) for x in db.execute('SELECT * FROM users ORDER BY id').fetchall()];sessions=[dict(x) for x in db.execute('SELECT * FROM sessions ORDER BY token').fetchall()]
  ensure_schema(db);ensure_schema(db)
  check('schema-idempotent-no-user-session-change',before==[dict(x) for x in db.execute('SELECT * FROM users ORDER BY id').fetchall()] and sessions==[dict(x) for x in db.execute('SELECT * FROM sessions ORDER BY token').fetchall()])
 r=client.get('/api/me',headers=web);check('web-session-still-works',r.status_code==200 and r.json().get('id')==user)
 check('anonymous-cannot-mint',client.post('/api/me/extension-authorizations',json={}).status_code in [401,503])
 r=client.post('/api/me/extension-authorizations',headers=web,json={'label':'local only'});check('web-mints-code',r.status_code==200,r.text if r.status_code!=200 else None);grant=r.json();token=grant['token'];h=headers(token)
 check('prefix-and-authoritative-expiry',token.startswith(TOKEN_PREFIX) and grant['expires_at'].endswith('Z') and grant['expires_in_seconds']==2592000 and grant['ttl_mode']=='30d' and grant['never_expires'] is False)
 with database.get_db() as db:
  stored_grant=db.execute('SELECT * FROM extension_authorizations WHERE user_id=?',(user,)).fetchone();check('hash-only-storage',stored_grant['token_hash']==hashlib.sha256(token.encode()).hexdigest() and token not in json.dumps(dict(stored_grant)))
 r=client.get('/api/me',headers=h);data=r.json();check('finite-identity',r.status_code==200 and data.get('id')==user and data.get('extension_authorization',{}).get('kind')=='extension' and data['extension_authorization']['expires_at']==grant['expires_at'])
 check('finite-me-no-balance-or-secret',not {'credits','password_hash','token_hash','scopes_json'}&data.keys())
 # 升级后的插件只允许按需读自己的可用总数，零也必须返回，登录凭据与账本不可见。
 with database.get_db() as db:
  original=db.execute("SELECT credits FROM users WHERE id=?",(user,)).fetchone()["credits"]
  db.execute("UPDATE users SET credits=67 WHERE id=?",(user,))
 balance=client.get('/api/me?include_credits=1&user_id='+str(other),headers=h)
 check('opt-in-only-own-balance',balance.status_code==200 and balance.json()=={**data,'credits':67})
 assert 'no-store' in balance.headers['cache-control']
 with database.get_db() as db:
  db.execute("UPDATE users SET credits=0 WHERE id=?",(user,))
 assert client.get('/api/me?include_credits=1',headers=h).json()=={**data,'credits':0}
 with database.get_db() as db:
  db.execute("UPDATE users SET credits=? WHERE id=?",(original,user))
 assert 'credits' not in client.get('/api/me',headers=h).json()
 endpoint = '/api/me/extension-authorizations'
 for invalid in ('forever', '', [], None):
  assert client.post(endpoint, headers=web, json={'ttl_mode': invalid}).status_code == 400
 permanent = client.post(endpoint, headers=web, json={'ttl_mode': 'permanent'}).json()
 assert permanent['never_expires'] and permanent['expires_in_seconds'] is None
 assert permanent['expires_at'] == '9999-12-31T23:59:59Z'
 ph = headers(permanent['token'])
 identity = client.get('/api/me', headers=ph).json()['extension_authorization']
 assert identity['ttl_mode'] == 'permanent' and identity['never_expires']
 listed = client.get(endpoint, headers=web).json()
 assert [row['id'] for row in listed] == [permanent['id'], grant['id']]
 for row in listed:
  assert set(row) == {'id','label','created_at','expires_at','ttl_mode','never_expires','scopes'}
 from datetime import datetime, timedelta
 assert datetime.fromisoformat(listed[1]['expires_at']) - datetime.fromisoformat(listed[1]['created_at']) == timedelta(days=30)
 explicit = client.post(endpoint, headers=otherweb, json={'ttl_mode': '30d'}).json()
 assert explicit['expires_in_seconds'] == 2592000 and explicit['never_expires'] is False
 # 旧版签发的 8 小时连接按原日期继续使用；升级不会给存量码续期。
 with database.get_db() as db:
  db.execute("UPDATE extension_authorizations SET expires_at=datetime('now','+8 hours') WHERE id=?", (explicit['id'],))
 legacy = client.get('/api/me', headers=headers(explicit['token'])).json()['extension_authorization']
 assert legacy['expires_at'] < explicit['expires_at'] and legacy['never_expires'] is False
 assert client.delete(endpoint + '/' + str(explicit['id']), headers=otherweb).status_code == 200
 single = endpoint + '/' + str(permanent['id'])
 for method, path in [('GET', endpoint), ('DELETE', single), ('POST', endpoint),
                      ('POST', '/api/me/security/password'), ('POST', '/api/me/security/email-change'),
                      ('POST', '/api/me/redemption'), ('GET', '/api/admin/users')]:
  assert client.request(method, path, headers=ph).status_code == 403
 assert client.get(endpoint, headers=otherweb).json() == []
 assert client.delete(single, headers=otherweb).status_code == 404
 assert client.delete(endpoint + '/999999', headers=web).status_code == 404
 assert client.get('/api/me', headers=ph).status_code == 200
 assert client.delete(single, headers=web).json() == {'revoked': 1}
 assert client.get('/api/me', headers=ph).status_code == 401
 assert [row['id'] for row in client.get(endpoint, headers=web).json()] == [grant['id']]
 with database.get_db() as db:
  details = [json.loads(row["detail_json"]) for row in db.execute('SELECT detail_json FROM account_audit')]
 assert any(detail.get('ttl_mode') == 'permanent' for detail in details)
 for detail in details:
  assert not {'token','token_hash'} & detail.keys()
  for issued in (token, permanent['token']):
   assert issued not in str(detail) and hashlib.sha256(issued.encode()).hexdigest() not in str(detail)
 for label,t in [('unknown',TOKEN_PREFIX+'unknown')]:check(label+'-401-even-public',client.get('/api/health',headers=headers(t)).status_code==401)
 for label,patch in [('expired',"expires_at=datetime('now','-1 second')"),('revoked',"revoked_at=CURRENT_TIMESTAMP"),('bad-scope',"scopes_json='[\"admin\"]'")]:
  bad=create_authorization(user,'local boundary')['token']
  with database.get_db() as db:db.execute('UPDATE extension_authorizations SET '+patch+' WHERE token_hash=?',(hashlib.sha256(bad.encode()).hexdigest(),))
  check(label+'-401',client.get('/api/me',headers=headers(bad)).status_code==401)
 assert not any(row['label'] == 'local boundary' and row['expires_at'] < grant['expires_at']
                for row in client.get(endpoint, headers=web).json())
 for method,path in [('GET','/api/me/ledger'),('GET','/api/videos'),('POST','/api/videos/1/analysis-chain/typed-async'),('POST','/api/me/extension-authorizations'),('DELETE','/api/me/extension-authorizations'),('GET',f'/api/videos/{vid}/prompt-results-full')]:check('deny-'+method+'-'+path,client.request(method,path,headers=h,json={} if method=='POST' else None).status_code==403)
 check('retired-auth-logout',client.post('/api/auth/logout',headers=h).status_code==410)
 for idx,want in zip(ids,[403,403,403,403]):check('image-object-'+str(idx),client.get(f'/api/artifacts/{idx}/file',headers=h).status_code==want)
 admintoken=create_authorization(int(admin),'admin finite')['token'];ah=headers(admintoken)
 r=client.get('/api/me',headers=ah);check('admin-code-effective-user',r.json().get('role')=='user' and r.json().get('is_admin') is False)
 check('admin-code-no-admin',client.get('/api/admin/users',headers=ah).status_code==403)
 token2=create_authorization(user,'device two')['token'];othercode=create_authorization(other,'other account')['token']
 check('disconnect-current',client.delete('/api/me/extension-authorizations/current',headers=h).status_code==200)
 check('current-revoked',client.get('/api/me',headers=h).status_code==401)
 check('other-device-preserved',client.get('/api/me',headers=headers(token2)).status_code==200)
 check('web-session-preserved-after-disconnect',client.get('/api/me',headers=web).json().get('id')==user)
 check('web-cannot-disconnect-current',client.delete('/api/me/extension-authorizations/current',headers=web).status_code==403)
 r=client.delete('/api/me/extension-authorizations',headers=web);check('revoke-all-own',r.status_code==200 and client.get('/api/me',headers=headers(token2)).status_code==401)
 check('other-user-and-session-preserved',client.get('/api/me',headers=headers(othercode)).status_code==200 and client.get('/api/me',headers=web).status_code==200)
 blocked=create_authorization(user,'ban boundary')['token']
 with database.get_db() as db:db.execute('UPDATE users SET banned=1 WHERE id=?',(user,))
 check('ban-invalidates',client.get('/api/me',headers=headers(blocked)).status_code==401)
 with database.get_db() as db:db.execute('UPDATE users SET banned=0 WHERE id=?',(user,))
 # 全程不访问生成路径成功分支，检查没有job/扣费记录。
 with database.get_db() as db:
  check('89-original-tables-4-catalogue-tables-and-21-history-digests', fingerprints(db) == protected_before)
  check('no-model-jobs',db.execute('SELECT COUNT(*) AS n FROM jobs').fetchone()['n']==0)
  check('no-credit-writes',db.execute('SELECT COUNT(*) AS n FROM credit_transactions').fetchone()['n']==0)
result={'mode':args.mode,'source':str(source),'database':str(database.DB_PATH),'web_identity':'real legacy sessions' if args.mode=='legacy' else 'explicit local session identity injection; not SuperTokens E2E','checks':checks,'failed':[c['id'] for c in checks if not c['ok']],'network':'TestClient in-process only; no production writes or model calls'}
(report/f'contract-{args.mode}.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
print(json.dumps({'mode':args.mode,'checks':len(checks),'failed':result['failed']},ensure_ascii=False));sys.exit(bool(result['failed']))
