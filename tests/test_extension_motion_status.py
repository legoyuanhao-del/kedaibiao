"""0.1.53：真实中间件/有限插件码/详情加法字段，数据库仅隔离子进程。"""
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def test_extension_motion_status(tmp_path):
    env = {**os.environ, 'BLIH_DATA_DIR': str(tmp_path / 'data'),
           'PYTHONPATH': str(ROOT / 'server'), 'PYTHONDONTWRITEBYTECODE': '1',
           'BLIH_PUBLIC_ACCOUNTS_ENABLED': 'true', 'TMPDIR': str(tmp_path)}
    result = subprocess.run([sys.executable, '-B', str(__file__), 'run'], cwd=ROOT,
                            env=env, text=True, capture_output=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr


def run():
    from unittest.mock import patch
    import hashlib
    import json
    from fastapi import HTTPException
    from fastapi.testclient import TestClient
    from app.core.database import init_db, get_db
    from app.main import create_app
    from app.services.extension_authorizations import create_authorization
    from app.services import motion_tasks
    from app.api import routes_motion
    init_db()
    article = 'isolated current article'
    component = {'component_id': 'c', 'type': 'flow', 'title': 'current path'}
    digest = lambda value: hashlib.sha256(value.encode()).hexdigest()
    with get_db() as db:
        owner = db.execute("INSERT INTO users(username,email_verified) VALUES('fixture_ext',1)").lastrowid
        for bvid, page in [('BV1A12345678', 1), ('BV1B12345678', 1), ('BV1B12345678', 2)]:
            db.execute("INSERT INTO videos(bvid,page_number,title,url) VALUES(?,?,?,?)",
                       (bvid, page, 'isolated motion status', 'https://www.bilibili.com/video/' + bvid))
        vid = db.execute("SELECT id FROM videos WHERE bvid='BV1A12345678'").fetchone()['id']
        analysis_id = db.execute("INSERT INTO analyses(video_id,video_type,prompt_template_id,is_official,version_status,publication_status,content_markdown,content_json) VALUES(?,'知识讲解','typed-writing:extension-test',1,'current','published',?,?)", (vid, article, json.dumps({'structure': {'status': 'completed', 'components': [component]}}))).lastrowid
    token = create_authorization(owner, 'isolated ext status')['token']
    headers = {'Authorization': 'Bearer ' + token}
    detail = '/api/videos/by-bvid/BV1A12345678/detail?p=1'
    item = {'title': 'current motion', 'analysisId': analysis_id, 'articleSha256': digest(article),
            'components': [{'componentId': 'c', 'sha256': digest(json.dumps(component, sort_keys=True, separators=(',', ':')))}], 'transport': 'isolated',
            'artifactId': '12345678-1234-1234-1234-123456789abc',
            'playerPath': '/api/motion-player/12345678-1234-1234-1234-123456789abc',
            'packageSha256': 'c' * 64, 'taskId': 'omit', 'inputSha256': 'omit',
            'presentation': {'steps': ['omit-large-step-text']}, 'contentForm': {'omit': 'validated-by-M4'}}
    from app.services.motion_content_form import framework_support
    item['contentForm'] = {'schema':'motion-content-form/v1', **framework_support(), 'slotsPath':'assets/content-slots.json','slotsSha256':'a'*64}
    item['presentation'] = {'schema':'motion-presentation/v1','title':'current motion','binding':{k:item[k] for k in ('analysisId','articleSha256','components')},'capabilities':{'inspect':True,'theme':True,'accent':False},'steps':[{'id':'s1','title':'step','text':'content','sourceQuote':'','fieldPaths':['x'],'start':0,'boundaryEnd':2,'motionEnd':1,'timeSource':'authored'}]}
    with TestClient(create_app()) as client:
        # 真实生产白名单：原新列表请求确实被拒，不能用前端消息替身冒可用。
        for suffix in ('motions', 'static-motions'):
            assert client.get(f'/api/videos/{vid}/{suffix}', headers=headers).status_code == 403
        plain = client.get(detail, headers=headers)
        assert plain.status_code == 200, plain.text
        assert 'motion_status' not in plain.json(), '旧客户端不付新增核验成本，也不改其响应'
        no_work = client.get(detail + '&include_motion=true', headers=headers)
        assert no_work.status_code == 200, no_work.text
        assert no_work.json()['motion_status']['availability'] == 'none'
        # 只替身作品服务返回；认证、详情路由、SQLite可见性和字段投影均为真实应用。
        with patch.object(motion_tasks, 'visible_motions', return_value={'items': [item]}) as dynamic, patch.object(routes_motion, 'static_motions') as static:
            r = client.get(detail + '&include_motion=true', headers=headers)
            status = r.json()['motion_status']
            assert r.status_code == 200 and status['availability'] == 'ready', r.text
            assert status['dynamic'][0]['title'] == 'current motion' and status['fixed'] == []
            assert not {'taskId', 'inputSha256'} & status['dynamic'][0].keys()
            assert {k: v for k, v in r.json().items() if k != 'motion_status'} == plain.json()
            dynamic.assert_called_once_with(vid); static.assert_not_called()
            # 真实HTTP详情投影进入最终插件bundle，确认字段删减没有破坏来源匹配。
            node = r"""
const fs=require('node:fs'),vm=require('node:vm'),crypto=require('node:crypto').webcrypto;
const p=JSON.parse(fs.readFileSync(0,'utf8'));const c=vm.createContext({crypto,TextEncoder});
vm.runInContext(fs.readFileSync('extension/reading-renderer.js','utf8'),c);
(async()=>{const s=p.motion_status;const cards=await c.BlihReading.playableMotionCards(p,s.dynamic,s.fixed);
if(cards.length!==1||cards[0].title!=='current motion')throw Error('HTTP projection must render');
p.analyses[0].content_markdown='changed';if((await c.BlihReading.playableMotionCards(p,s.dynamic,s.fixed)).length)throw Error('stale source');})().catch(e=>{console.error(e);process.exitCode=1});
"""
            bridged = subprocess.run(['node', '-e', node], cwd=ROOT, input=r.text, text=True, capture_output=True, timeout=15)
            assert bridged.returncode == 0, bridged.stderr
            # All registered v2 generations must survive the exact packaged plugin reader.
            from app.services.motion_content_form import framework_supports
            for registered in framework_supports():
                if registered['framework'] != 'motion-picture-form/v2':
                    continue
                payload = r.json()
                payload['motion_status']['dynamic'][0]['contentForm'].update(registered)
                with patch.object(motion_tasks, 'visible_motions', return_value={'items':payload['motion_status']['dynamic']}):
                    assert client.get(detail + '&include_motion=true', headers=headers).json()['motion_status']['availability'] == 'ready'
                compatible = subprocess.run(['node', '-e', node], cwd=ROOT, input=json.dumps(payload),
                                            text=True, capture_output=True, timeout=15)
                assert compatible.returncode == 0, compatible.stderr

            # 凭证无效不能借这个新只读字段降级匿名；私有分P不可读，更不可触发动画服务。
            dynamic.reset_mock()
            assert client.get(detail + '&include_motion=true', headers={'Authorization': 'Bearer blih_ext_invalid'}).status_code == 401
            for p in (1, 2):
                assert client.get(f'/api/videos/by-bvid/BV1B12345678/detail?p={p}&include_motion=true', headers=headers).status_code == 404
            dynamic.assert_not_called()
        fixed_item = {**item, 'videoId': vid, 'status': 'published', 'playerPath': f'/component-motion/player.html?article={vid}&embed=1'}
        with patch.object(motion_tasks, 'visible_motions', return_value={'items': []}), patch.object(routes_motion, 'static_motions', return_value={'availability': 'ready', 'items': [fixed_item]}):
            assert client.get(detail + '&include_motion=true', headers=headers).json()['motion_status']['availability'] == 'none'
        with patch.object(motion_tasks, 'visible_motions', side_effect=HTTPException(409, {'code': 'motion_content_form_invalid'})), patch.object(routes_motion, 'static_motions') as static:
            r = client.get(detail + '&include_motion=true', headers=headers)
            assert r.status_code == 200 and r.json()['motion_status']['availability'] == 'unavailable'
            assert r.json()['motion_status']['dynamic'] == []
            static.assert_not_called()
        with patch.object(motion_tasks, 'visible_motions', return_value={'items': []}), patch.object(routes_motion, 'static_motions', return_value={'availability': 'unknown', 'items': []}):
            assert client.get(detail + '&include_motion=true', headers=headers).json()['motion_status']['availability'] == 'none'
        for form in (None, {'framework':'motion-picture-form/v1'}, {**item['contentForm'],'frameworkSha256':'b'*64}):
            with patch.object(motion_tasks,'visible_motions',return_value={'items':[{**item,'contentForm':form}]}), patch.object(routes_motion,'static_motions') as static:
                assert client.get(detail + '&include_motion=true',headers=headers).json()['motion_status']['availability']=='none'
                static.assert_not_called()
        # 公众关闭时原有限码读路径仍可用；没有开公众，也没有付费/写操作。
        os.environ['BLIH_PUBLIC_ACCOUNTS_ENABLED'] = 'false'
        r = client.get(detail + '&include_motion=true', headers=headers)
        assert r.status_code == 200 and r.json()['motion_status']['availability'] == 'none', r.text
        with get_db() as db:
            assert db.execute('SELECT COUNT(*) AS n FROM jobs').fetchone()['n'] == 0
            assert db.execute('SELECT COUNT(*) AS n FROM credit_transactions').fetchone()['n'] == 0
    print('真实create_app有限插件码：旧白名单不扩/加法只读字段/精确P/无效码/动态优先/静态/坏声明/公众关闭/零模型零账本通过')


if __name__ == '__main__':
    run()
