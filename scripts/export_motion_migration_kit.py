#!/usr/bin/env python3
"""Read-only migration work package. No claim, upload, init_db or credential export."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import shlex
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'scripts'),str(ROOT/'server')]
import motion_content_form as form
import motion_scene_interface as interface
from app.core.video_key import parse_video_key,make_video_key

RULE_FILES = ('01-form-and-admission-rules.md', '02-scene-and-runtime-rules.md')


def migration_class(refs):
    """Classify reference bytes, never a BV allowlist or the new request's v2 form."""
    declaration = refs.get('assets/form-declaration.json')
    if declaration is None:
        return 'B', 'legacy-reference-without-content-form'
    value = interface.strict(declaration)
    if not isinstance(value, dict) or value.get('schema') != form.SCHEMA or value.get('framework') != form.V1:
        raise ValueError('reference is not v1: already-v2 or unknown declaration is not an old migration input')
    return 'A', form.V1


def agent_documents(video_key, kind, has_task):
    """Export exact rule bytes; only the entry links and per-piece metadata vary."""
    rules = {name: regular(ROOT/'docs/motion-agent'/name) for name in RULE_FILES}
    brief = regular(ROOT/'docs/kimi-v2-migration-brief.md').decode('utf-8')
    for name in RULE_FILES:
        link = '(motion-agent/' + name + ')'
        if link not in brief:
            raise ValueError('migration entry missing rule link: ' + name)
        brief = brief.replace(link, '(' + name + ')')
    label = 'A 类 · v1 动态薄套壳' if kind == 'A' else 'B 类 · 旧作原案保底拆字换壳'
    task = '合法任务 request（交接时仍须由本地执行者核验有效性）' if has_task else '离线快照 SNAPSHOT_ONLY（无合法 job，不可 submit/发布）'
    header = f'> 本篇：`{video_key}`\n> 移植类别：**{label}**\n> 输入状态：{task}\n\n'
    project = ROOT.parents[2] if ROOT.parent.name == 'worktrees' and ROOT.parent.parent.name == '.claude' else ROOT
    command = shlex.join([str(project/'.venv/bin/python'), str(project/'scripts/motion_agent_selfcheck.py')])
    usage = ('\n## 本机官方轻量自检（一行命令）\n\n'
             '把下面三个绝对路径替换为本篇 source、自己的 maker、全新结果目录；不自写预览。\n\n```sh\n'
             + command + ' --source-file /工作包/request/source.json --maker-dir /输出/maker --output-dir /新自检结果\n```\n'
             '每篇固定三图；默认第1步，可用 --shot-step N 选关键步骤。规则与边界只见02。\n')
    return {**rules, 'README.md': (header + brief + usage).encode('utf-8')}


def regular(path):
    path=Path(path)
    if any(p.is_symlink() for p in (path,*path.parents)) or not path.is_file():raise ValueError('regular file required: '+str(path.name))
    return interface.regular(path)

def export(video_key,output,request_dir=None,snapshot=None,data_root=None,reference_dir=None):
    bvid,page=parse_video_key(video_key)
    if page is None:raise ValueError('exact BV+P required')
    video_key=make_video_key(bvid,page)
    output=Path(output).absolute()
    if output.exists() or any(p.is_symlink() for p in (output,*output.parents)):raise ValueError('new non-symlink output required')
    sources=[Path(p).resolve() for p in (request_dir,snapshot,data_root,reference_dir) if p]
    if any(output==p or output in p.parents or p in output.parents for p in sources):raise ValueError('input/output overlap')
    job=None;reference=None;expected_files=None
    if request_dir:
        request_dir=Path(request_dir)
        raw=regular(request_dir/'source.json');source=interface.strict(raw)
        original=interface.strict(regular(request_dir/'job.json'))
        if original.get('inputSha256')!=interface.digest(raw):raise ValueError('frozen request hash mismatch')
        if original.get('frameworkSha256')!=form.contract_api()['framework_support']()['frameworkSha256']:raise ValueError('request framework outdated; request a current task')
        # Export only the public task contract, never state/lease/headers/credentials.
        allowed=('schema','videoId','videoKey','video_key','bvid','pageNumber','page_number','taskId','attempt','inputSha256','frameworkSha256')
        job={k:original[k] for k in allowed if k in original}
        if job.get('schema')!='motion-local-handoff/v1' or not job.get('taskId'):raise ValueError('invalid task job')
    elif snapshot:
        snapshot=Path(snapshot)
        if not snapshot.is_file() or any(p.is_symlink() for p in (snapshot,*snapshot.parents)):raise ValueError('regular snapshot required')
        if any(snapshot.with_name(snapshot.name+suffix).exists() for suffix in ('-wal','-journal')):raise ValueError('standalone frozen snapshot required; active WAL/journal rejected')
        # freeze uses the same official visibility / source binding as production; BEGIN is read-only.
        from app.services.motion_tasks import freeze,encoded
        with sqlite3.connect(snapshot.resolve().as_uri()+'?mode=ro&immutable=1',uri=True) as db:
            db.row_factory=lambda cursor,row:dict(zip((c[0] for c in cursor.description),row));db.execute('PRAGMA query_only=ON');db.execute('BEGIN')
            row=db.execute('SELECT id FROM videos WHERE bvid=? AND page_number=?',(bvid,page)).fetchone()
            if not row:raise ValueError('video not in snapshot')
            source=freeze(db,row['id']);raw=interface.encoded(source)
            if data_root and not reference_dir:
                artifact=db.execute("SELECT a.storage_key,a.manifest_json FROM motion_tasks t JOIN motion_artifacts a ON a.id=t.artifact_id AND a.task_id=t.id WHERE t.video_id=? AND t.binding_json=? AND t.mode='manual' AND t.status='integrated' AND a.status='integrated' ORDER BY t.created_at DESC,t.id DESC LIMIT 1",(row['id'],encoded(source['binding']))).fetchone()
                if artifact:
                    key=artifact['storage_key']
                    if Path(key).name!=key:raise ValueError('unsafe storage key')
                    reference=Path(data_root)/'motion/artifacts'/key
                    expected_files=json.loads(artifact['manifest_json'])['files']
                else:reference=Path(data_root)/'motion/static/articles'/str(row['id'])
    else:raise ValueError('request-dir or read-only snapshot required')
    video=source.get('video',{})
    if video.get('bvid')!=bvid or video.get('page_number')!=page:raise ValueError('source BV+P mismatch')
    if job and (job.get('videoId')!=video.get('id') or job.get('videoKey') not in (None,video_key) or job.get('bvid') not in (None,bvid) or job.get('pageNumber') not in (None,page)):raise ValueError('job identity mismatch')
    binding=source.get('binding',{})
    if binding.get('articleSha256')!=hashlib.sha256(source['analysis']['content_markdown'].encode()).hexdigest():raise ValueError('article binding mismatch')
    reference=Path(reference_dir) if reference_dir else reference
    if reference is None:raise ValueError('reference-dir required for frozen request')
    if not reference.is_dir() or any(p.is_symlink() for p in (reference,*reference.parents)):raise ValueError('missing or unsafe old reference')
    # Fixed file types and no credential/config trees. Entire original package is reference only.
    refs={};total=0
    for p in sorted(reference.rglob('*')):
        if p.is_symlink():raise ValueError('reference symlink')
        if p.is_dir():continue
        rel=p.relative_to(reference).as_posix()
        if p.suffix.lower() not in (interface.EXTENSIONS|{'.html','.map'}) or any(part.startswith('.') for part in p.relative_to(reference).parts):raise ValueError('unexpected reference file: '+rel)
        if p.name in ('state.json','job.json','config.json') or any(word in p.name.lower() for word in ('credential','secret','cookie','session')):raise ValueError('private file excluded: '+rel)
        content=regular(p);total+=len(content)
        if total>interface.MAX_TOTAL or len(refs)>=450:raise ValueError('reference too large')
        refs[rel]=content
    if not any(Path(n).name=='scene.js' for n in refs):raise ValueError('old scene.js missing')
    if expected_files:
        for record in expected_files:
            value=refs.get(record['path'])
            if value is None or len(value)!=record['bytes'] or interface.digest(value)!=record['sha256']:raise ValueError('old reference fingerprint mismatch')
    kind, reference_framework = migration_class(refs)
    documents = agent_documents(video_key, kind, bool(job))
    output.parent.mkdir(parents=True,exist_ok=True)
    stage=Path(tempfile.mkdtemp(prefix='.'+output.name+'-',dir=output.parent))
    try:
        (stage/'request').mkdir();(stage/'request/source.json').write_bytes(raw)
        if job:form.save(stage/'request/job.json',job)
        else:form.save(stage/'request/SNAPSHOT_ONLY.json',{'videoKey':video_key,'publishable':False,'message':'只读预制作快照，不含任务或身份。取得合法 task request 后重核来源，才可 submit/receive。'})
        form.save(stage/'request/content-form.json',form.blank(stage/'request/source.json',framework=form.V2))
        for name,value in refs.items():
            target=stage/'reference-readonly'/name;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(value);target.chmod(0o444)
        form.save(stage/'reference-readonly/REFERENCE.json',{'readOnlyReference':True,'videoKey':video_key,'files':interface.file_records(refs),'notAnUploadPackage':True})
        for name, raw_document in documents.items():
            (stage/name).write_bytes(raw_document)
        form.save(stage/'kit-manifest.json',{'schema':'motion-migration-kit/v1','videoKey':video_key,'migrationClass':kind,'referenceFramework':reference_framework,'hasLegalTask':bool(job),'inputSha256':interface.digest(raw),'referenceFiles':len(refs),'referenceBytes':total,'files':{p.relative_to(stage).as_posix():{'sha256':interface.digest(p.read_bytes()),'bytes':p.stat().st_size} for p in stage.rglob('*') if p.is_file()}})
        # Reserve once; never overwrite another operator's output.
        output.mkdir()
        for p in stage.iterdir():os.rename(p,output/p.name)
    finally:shutil.rmtree(stage)
    return {'videoKey':video_key,'output':str(output),'migrationClass':kind,'hasLegalTask':bool(job),'referenceFiles':len(refs),'credentialExported':False}

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--video',required=True);p.add_argument('--output-dir',type=Path,required=True)
    g=p.add_mutually_exclusive_group(required=True);g.add_argument('--request-dir',type=Path);g.add_argument('--snapshot',type=Path)
    p.add_argument('--data-root',type=Path);p.add_argument('--reference-dir',type=Path);a=p.parse_args()
    try:print(json.dumps(export(a.video,a.output_dir,a.request_dir,a.snapshot,a.data_root,a.reference_dir),ensure_ascii=False))
    except (ValueError,OSError,sqlite3.Error) as e:p.exit(2,'未导出：'+str(e)+'\n')
