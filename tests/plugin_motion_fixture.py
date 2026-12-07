"""Only synthetic DB/assets, also used by the zero-production-side-effect preview."""
import json
import shutil
import time
from pathlib import Path

BV = 'BV1MKbY6JECF'


def create(root, with_sections=False):
    # Caller MUST set BLIH_DATA_DIR before importing app modules.
    from app.core.database import init_db, get_db, DB_PATH
    from app.services import motion_tasks as tasks, motion_packages as packages
    import motion_v2_fixture as fixture
    root = Path(root).resolve()
    assert DB_PATH.resolve().is_relative_to(root), 'synthetic root only'
    init_db()
    with get_db() as db:
        db.execute("INSERT INTO motion_agents(id,name,token_hash,enabled,expires_at,created_by,created_at) VALUES('preview-agent','synthetic','not-a-credential',0,0,0,0)")
        db.execute("INSERT INTO creators(id,mid,name) VALUES(1,12345,'隔离合成验收')")
        for vid in (1,2,3,4):
            db.execute("INSERT INTO videos(id,bvid,page_number,title,url,creator_id,published_at) VALUES(?,?,?,?,?,1,'2026-11-26')",(vid,BV,vid,'数据从输入到完成',f'https://www.bilibili.com/video/{BV}?p={vid}'))
            db.execute("INSERT INTO video_part_dispositions(bvid,page_number,disposition) VALUES(?,?,'standalone')",(BV,vid))
            text='输入经过核验后成为正式输出。只有完成核验，才显示完成状态。'
            if with_sections:text='# 起点与输入\n\n'+text+'\n\n'+('阅读这段专题文字，理解数据核验的目的。\n\n'*22)+'## 核验与完成\n\n'+text+'\n\n'+('完成态必须有真实结果作为依据。\n\n'*15)
            content={'structure':{'status':'completed','source_analysis_id':vid,'components':[{'component_id':'process','type':'causal_chain','title':'核验过程','steps':[{'label':'输入'},{'label':'核验'},{'label':'完成'}]}]}}
            db.execute("INSERT INTO analyses(id,video_id,video_type,prompt_template_id,is_official,version_status,publication_status,content_markdown,content_json) VALUES(?,?,'知识讲解','typed-writing:plugin-fixture',1,'current','published',?,?)",(vid,vid,text,json.dumps(content,ensure_ascii=False)))
            db.execute("INSERT INTO transcripts(video_id,content_text,segments_json) VALUES(?,?,?)", (vid,text,json.dumps([{'start':0,'end':5,'text':text}])) )
            for kind in ('quick','formal'):
                db.execute("INSERT INTO summaries(video_id,summary_type,content_markdown,is_official,origin,publication_status) VALUES(?,?,?,1,'synthetic-preview','published')",(vid,kind,'# 隔离合成阅读示例\n\n'+text))
        sources={name:tasks.freeze(db,vid) for name,vid in (('2d',1),('3d',2))}
    entries=fixture.create(root/'assembly',sources,source_section='核验与完成' if with_sections else '')
    def store(vid,entry,source,directory):
        aid=entry['artifactId'];tid='task-'+str(vid)
        target=packages.root()/'artifacts'/aid;target.parent.mkdir(parents=True,exist_ok=True);shutil.copytree(directory,target)
        files=fixture.interface.file_records(fixture.interface.content_files(directory,assembled=True))
        manifest={'files':[{'path':n,**v} for n,v in files.items()],'contentForm':entry['contentForm'],'presentation':entry['presentation'],'adapterVersion':'j28-standard-v1'}
        now=time.time()
        with get_db() as db:
            db.execute("INSERT INTO motion_tasks(id,video_id,bvid,page_number,agent_id,mode,input_json,input_sha256,binding_json,status,available_at,create_key,request_hash,created_by,artifact_id,created_at,updated_at) VALUES(?,?,?,?,'preview-agent','manual',?,?,?,'integrated',?,?,?,0,?,?,?)",(tid,vid,BV,vid,tasks.encoded(source),tasks.digest(tasks.encoded(source)),tasks.encoded(source['binding']),now,'key-'+str(vid),'0'*64,aid,now,now))
            db.execute("INSERT INTO motion_artifacts(id,task_id,package_sha256,manifest_json,binding_json,storage_key,title,status,created_at) VALUES(?,?,?,?,?,?,?,'integrated',?)",(aid,tid,entry['packageSha256'],tasks.encoded(manifest),tasks.encoded(source['binding']),aid,entry['title'],now))
        return {'videoKey':f'{BV}_p{vid}','artifactId':aid,'directory':str(target)}
    saved={name:store(vid,entries[name],sources[name],Path(entries[name]['assembled'])) for name,vid in (('2d',1),('3d',2))}
    # Honest v1 compatibility fixture: website can still play it, plugin must hide it.
    with get_db() as db:source=tasks.freeze(db,3)
    base=root/'legacy';base.mkdir();(base/'maker').mkdir();fixture.form.save(base/'input.json',source)
    content=fixture.local.read(root/'assembly/2d/maker/content-form.json');content['framework']=fixture.form.V1;content['theme']='旧版兼容作品';content['sourceSha256']=fixture.interface.digest((base/'input.json').read_bytes());content['capabilities']={'inspect':False,'theme':False,'accent':False}
    for step in content['steps']:step.pop('sourceSection',None)
    fixture.form.save(base/'form.json',content);(base/'maker/scene.js').write_text('export default {prepareFrame(){},resize(){}};')
    fixture.form.compile_input(base/'input.json',base/'form.json',base/'maker/scene.js',base/'compiled',base/'assembled')
    old={**entries['2d'],'artifactId':'44444444-1111-4111-8111-111111111111','contentForm':fixture.local.read(base/'assembled/assets/form-declaration.json'),'presentation':fixture.local.read(base/'assembled/presentation.json')}
    saved['v1']=store(3,old,source,base/'assembled')
    (root/'fixture.json').write_text(json.dumps(saved,indent=2))
    return saved
