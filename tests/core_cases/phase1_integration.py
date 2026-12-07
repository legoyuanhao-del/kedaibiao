import os,sys,json,hashlib,sqlite3,asyncio,tempfile,shutil
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]; REPORT=Path(os.environ['BLIH_PHASE1_REPORT_DIR'])
REPORT.mkdir(parents=True,exist_ok=True)
run=Path(tempfile.mkdtemp(prefix='integration-',dir=REPORT))
os.environ['BLIH_DATA_DIR']=str(run);sys.path.insert(0,str(ROOT/'server'))
from app.main import app
from app.core import database
from app.api import shared
from fastapi.testclient import TestClient
client=TestClient(app);checks=[]
def check(ok,label):
 assert ok,label
 checks.append(label);print('[PASS]',label)
async def no_model(*a,**kw):raise AssertionError('收录不应调用模型')
shared.chat_completion=no_model
base={'bvid':'BV1TEST00001','metadata':{'title':'一期测试资料','owner':{'mid':99999001,'name':'一期合成测试UP'},'duration':120,'total_pages':1},'subtitle_text':'一期测试资料。解释知识内容与因果关系。'*50}
r=client.post('/api/videos/capture',json={**base,'subtitle_text':''});check(r.status_code==400,'空资料导入拒绝')
r=client.post('/api/videos/capture',json=base);check(r.status_code==200,'插件收录HTTP通过且零模型调用');vid=r.json()['video_id']
r=client.post('/api/videos/capture',json=base);check(r.status_code==200 and r.json()['video_id']==vid,'重复收录复用同一内容')
r=client.post('/api/videos/capture',json={**base,'subtitle_text':'完全不同的冲突内容'*100});check(r.status_code==409,'冲突内容不静默覆盖')
for path in ['/api/points','/api/comparisons','/api/prompts','/api/videos/1/custom-analyses','/api/relevance/tags']:
 check(client.get(path).status_code==404,'休眠GET拒绝 '+path)
check(client.get('/legacy/').status_code==410,'legacy入口退役')
for path in ['/api/videos/1/run-prompt/1','/api/videos/1/extract-knowledge-async','/api/videos/by-bvid/BV1TEST00001/byok-analysis']:
 check(client.post(path,json={}).status_code==404,'休眠POST拒绝 '+path)
q=client.get(f'/api/videos/{vid}/analysis-chain/quote?scope=both');check(q.status_code==200 and not q.json()['configured'],'未配价格明确关闭申请')
# 真实路由不注入身份，缺Core时503/匿名401均必须拒绝。
r=client.post(f'/api/videos/{vid}/analysis-chain/typed-async');check(r.status_code in (401,503),'匿名无Core不能提交生成')
with database.get_db() as db:
 check(db.execute('SELECT COUNT(*) n FROM jobs').fetchone()['n']==0,'收录与拒绝申请均未创建分析任务')
 check(db.execute('SELECT COUNT(*) n FROM analyses').fetchone()['n']==0,'收录没有自动生成专题')
 db.execute("INSERT INTO summaries(video_id,summary_type,content_markdown,content_json,is_official,origin,publication_status) VALUES (?,'formal',?, ?,1,'system','published')",(vid,'# 一期全文梳理\n\n这是用于阅读页验收的合成内容。\n\n因果关系和分类仍然保留。',json.dumps({'主题':'合成验收'},ensure_ascii=False)))
 db.execute("INSERT INTO analyses(video_id,video_type,prompt_template_id,content_markdown,content_json,is_official,origin,publication_status,version_status) VALUES (?,'科普讲解','typed-writing:science_explanation',?,?,1,'system','published','current')",(vid,'# 一期专题解读\n\n这份合成文章用于检查真实网页。\n\n## 因果说明\n\n输入经过处理形成结果。',json.dumps({'structure':{'status':'completed','components':[]}},ensure_ascii=False)))
# 分类根/中间/叶子/空节点、0/1/多结果与UP阅读走真实HTTP。
from app.core import config
features=run/'features.json';features.write_text('{"knowledge_v2_read":true}');config.FEATURES_CONFIG_PATH=features
with database.get_db() as db:
 version=db.execute("INSERT INTO taxonomy_versions(version,status) VALUES ('phase1-test','published')").lastrowid
 parent=None; nodes=[]
 for depth in (1,2,3):
  parent=db.execute("INSERT INTO taxonomy_nodes(version_id,node_key,name,slug,parent_id,depth) VALUES (?,?,?,?,?,?)",(version,'test'+str(depth),'合成分类'+str(depth),'test'+str(depth),parent,depth)).lastrowid;nodes.append(parent)
 empty=db.execute("INSERT INTO taxonomy_nodes(version_id,node_key,name,slug,depth) VALUES (?,'empty','空分类','empty',1)",(version,)).lastrowid
 db.execute("INSERT INTO video_classifications(video_id,knowledge_status,node_id,source,is_current) VALUES (?,'knowledge',?,'manual_correction',1)",(vid,nodes[-1]))
 creator=db.execute('SELECT creator_id FROM videos WHERE id=?',(vid,)).fetchone()['creator_id']
for node in nodes:
 response=client.get('/api/videos',params={'node_id':node})
 check(response.status_code==200 and [v['id'] for v in response.json()]==[vid],'根中间叶子筛选同一内容 '+str(node))
check(client.get('/api/videos',params={'node_id':empty}).json()==[],'空分类0条不误显示')
with database.get_db() as db:
 another=db.execute("INSERT INTO videos(bvid,title,url,creator_id) VALUES ('BV2TEST00001','另一份内容','https://example.invalid',?)",(creator,)).lastrowid
 db.execute("INSERT INTO video_classifications(video_id,knowledge_status,node_id,source,is_current) VALUES (?,'knowledge',?,'manual_correction',1)",(another,nodes[-1]))
check(len(client.get('/api/videos',params={'node_id':nodes[0]}).json())==2,'根分类包含多条结果')
creator_response=client.get('/api/creators/'+str(creator)+'/home')
check(creator_response.status_code==200,'UP阅读保留真实HTTP入口')
check(all(not item['can_manage'] for item in creator_response.json()['groups']),'UP普通读者只有阅读权限标记')
check(client.get('/api/videos',params={'content_status':'kp'}).status_code==422,'观点专用筛选退出一期')

# 新旧账本约束扩展实跑，保留全部行和自增高水位。
conn=sqlite3.connect(':memory:');old=database.SCHEMA.replace("'A', 'B', 'MOTION'","'A', 'B'");conn.executescript(old)
conn.execute("INSERT INTO users(id,email,role,credits) VALUES (101,'migration@example.test','user',97)")
conn.execute("INSERT INTO ledger_entries(id,user_id,entry_type,amount,balance_after,segment) VALUES (101,101,'opening',100,100,'opening')")
conn.execute("INSERT INTO ledger_holds(id,user_id,billing_key,segment,amount,price_snapshot_json,status) VALUES (101,101,'old:A','A',3,'{}','reserved')")
before={t:conn.execute('SELECT * FROM '+t).fetchall() for t in ('ledger_entries','ledger_holds')}
conn.execute("UPDATE sqlite_sequence SET seq=999 WHERE name IN ('ledger_entries','ledger_holds')")
database._migrate_motion_ledger_segments(conn)
check(all(conn.execute('SELECT * FROM '+t).fetchall()==v for t,v in before.items()),'旧约束迁移逐行逐列数据完全保留')
conn.execute("INSERT INTO ledger_holds(user_id,billing_key,segment,amount,price_snapshot_json,status) VALUES (101,'motion:M','MOTION',11,'{}','reserved')")
check(conn.execute("SELECT seq FROM sqlite_sequence WHERE name='ledger_entries'").fetchone()[0]==999,'迁移保留账本自增高水位')
check(conn.execute('PRAGMA foreign_key_check').fetchall()==[],'MOTION新分段插入且外键完整')
(REPORT/'integration-result.json').write_text(json.dumps({'checks':checks,'video_id':vid,'database':str(database.DB_PATH),'note':'真实TestClient/SQLite；不含真实Core登录或付费模型调用'},ensure_ascii=False,indent=2))
shutil.rmtree(run)
print('integration checks',len(checks))
