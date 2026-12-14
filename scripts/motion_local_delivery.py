#!/usr/bin/env python3
"""Local file handoff on the existing assigned task and HTTPS delivery transaction.

No daemon, model calls, account creation or VPS access. A local operator owns the
120s lease and must heartbeat during offline production. Makers get no credential.
"""
from __future__ import annotations
import argparse
import asyncio
import json
import os
from pathlib import Path
import shutil
import tempfile
import motion_deliver as delivery
import motion_content_form as form
import motion_scene_interface as interface

SCHEMA = 'motion-local-handoff/v1'
ROOT = Path(__file__).resolve().parents[1]
PROJECT = ROOT.parents[2] if ROOT.parent.name == 'worktrees' and ROOT.parent.parent.name == '.claude' else ROOT
REPORT_ROOTS = (ROOT/'data/reports', PROJECT/'data/reports')

def read(path): return interface.strict(interface.regular(path))
def save(path,value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True);delivery.save(path,value)
def need(ok,code): interface.need(ok,'LOCAL_'+code)
def state(directory):
    directory=Path(directory)
    info=read(directory/'state.json');source=delivery.source_for(info,directory)
    need('claim' in info,'PREPARE_REQUIRED')
    return info,source

def request(directory,output,framework=form.V2):
    """Export an already legally prepared task. No auto-claim/re-lease."""
    info,source=state(directory);output=Path(output)
    need(not output.exists(),'REQUEST_EXISTS')
    output.mkdir(parents=True,mode=0o700)
    raw=interface.regular(Path(directory)/'input.json');(output/'source.json').write_bytes(raw)
    job={**delivery.motion_identity(source['video']), 'videoId':source['video']['id'], 'schema':SCHEMA,'taskId':info['claim']['taskId'],'attempt':info['claim']['attempt'],
         'inputSha256':info['claim']['inputSha256'],'frameworkSha256':form.contract_api()['declaration'](b'',framework)['frameworkSha256']}
    save(output/'job.json',job);form.save(output/'content-form.json',form.blank(output/'source.json',framework=framework))
    return {'status':'awaiting_maker','job':job,'leaseSeconds':120,
            'leaseOwner':'local operator; run existing heartbeat while producing; expired stops publish',
            'credentialExported':False}

def maker_files(directory, *, offline=False):
    directory=Path(directory)
    need(directory.is_dir() and not any(p.is_symlink() for p in [directory,*directory.parents]),'INPUT_DIRECTORY')
    contents={};total=0
    for p in sorted(directory.rglob('*')):
        need(not p.is_symlink(),'SYMLINK')
        if p.is_dir():continue
        n=p.relative_to(directory).as_posix()
        need(n in ('scene.js','content-form.json','job.json') or n.startswith('assets/'),'MAKER_FILES_ONLY')
        need(p.suffix in interface.EXTENSIONS,'ASSET_TYPE')
        raw=interface.regular(p);total+=len(raw)
        need(total<=interface.MAX_TOTAL and len(contents)<450,'HANDOFF_LIMIT')
        need(n.casefold() not in {k.casefold() for k in contents},'CASE_COLLISION')
        contents[n]=raw
    required = {'scene.js', 'content-form.json'}
    if offline:
        need('job.json' not in contents, 'ALREADY_ASSIGNED_USE_ORIGINAL_TASK')
    else:
        required.add('job.json')
    need(required <= contents.keys(), 'INCOMPLETE_INPUT')
    return contents

def submit(directory,output):
    """Write once into a sibling temporary dir; completion marker is last/atomic."""
    contents=maker_files(directory);job=interface.strict(contents['job.json'])
    need(job.get('schema')==SCHEMA,'JOB_SCHEMA')
    marker={'schema':SCHEMA,'job':job,'files':interface.file_records(contents)}
    output=Path(output)
    need(not any(p.is_symlink() for p in [output,*output.parents]),'OUTPUT_SYMLINK')
    resolved=output.resolve(); incoming=Path(directory).resolve()
    need(resolved!=incoming and resolved not in incoming.parents and incoming not in resolved.parents,'INPUT_OUTPUT_OVERLAP')
    if output.exists():
        need(read(output/'COMPLETE.json')==marker,'HANDOFF_ALREADY_DIFFERENT')
        validate_handoff(output)
        return {'status':'submitted','reused':True,'handoffSha256':delivery.sha(delivery.canonical(marker))}
    output.parent.mkdir(parents=True,exist_ok=True)
    temp=Path(tempfile.mkdtemp(prefix='.'+output.name+'-',dir=output.parent))
    try:
        for n,raw in contents.items():
            p=temp/n;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(raw)
        save(temp/'COMPLETE.json',marker)
        os.rename(temp,output)
    finally:
        if temp.exists():shutil.rmtree(temp)
    return {'status':'submitted','reused':False,'handoffSha256':delivery.sha(delivery.canonical(marker))}

def validate_handoff(directory, with_files=False):
    directory=Path(directory)
    need(directory.is_dir() and not any(p.is_symlink() for p in [directory,*directory.parents]),'INPUT_DIRECTORY')
    marker=read(directory/'COMPLETE.json')
    need(marker.get('schema')==SCHEMA,'COMPLETION_SCHEMA')
    files={};total=0
    import re
    for p in sorted(directory.rglob('*')):
        need(not p.is_symlink(),'SYMLINK')
        if not p.is_file():continue
        n=p.relative_to(directory).as_posix()
        if n=='COMPLETE.json':continue
        need(bool(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/-]{0,239}',n)) and all(x not in ('','.','..') for x in n.split('/')),'PATH')
        need(n in ('scene.js','content-form.json','job.json') or n.startswith('assets/'),'MAKER_FILES_ONLY')
        need(p.suffix.lower() in interface.EXTENSIONS,'ASSET_TYPE')
        raw=interface.regular(p);total+=len(raw)
        need(total<=interface.MAX_TOTAL and len(files)<450,'HANDOFF_LIMIT')
        need(n.casefold() not in {k.casefold() for k in files},'CASE_COLLISION')
        files[n]=raw
    need({'scene.js','content-form.json','job.json'}<=set(files),'INCOMPLETE_INPUT')
    need(interface.file_records(files)==marker.get('files'),'INCOMPLETE_OR_CHANGED')
    need(interface.strict(files['job.json'])==marker.get('job'),'JOB_CHANGED')
    return (marker,files) if with_files else marker

def reviewed_view(path, source):
    """Validate a previously reviewed component subset against the task's full input.

    Legacy metadata is inert in the pinned layer (only title/creator_name render).
    The original view snapshot is retained only as provenance, never authority.
    Derived packages use the task's video metadata and have their own file hashes.
    """
    path=Path(path)
    need(any(path.resolve().is_relative_to(root.resolve()) for root in REPORT_ROOTS),'VIEW_LOCATION')
    raw=interface.regular(path);view=interface.strict(raw)
    need(isinstance(view,dict) and set(view)=={'kind','video','binding','analysis','quoteChoices'},'VIEW_FIELDS')
    need(isinstance(view['kind'],str),'VIEW_KIND')
    video=view['video'];parent=source['video']
    metadata={'aid','cid','creator_id','cover_url','description','category','tags','has_subtitle','imported_by','saved_at',
        'sub_category','sub_category_status','sub_category_status_reason','video_type_override','typed_extraction_status',
        'typed_extraction_at','transcript_check_status','transcript_check_reason','transcript_checked_at',
        'transcript_check_content_hash','transcript_check_stage','transcript_check_model_provider','transcript_check_model_name',
        'analysis_check_status','analysis_check_reason','analysis_checked_at','analysis_check_stage',
        'analysis_check_model_provider','analysis_check_model_name','analysis_check_fingerprint','analysis_check_remediation',
        'profile_url','creator_default_video_type','creator_default_source','creator_default_confidence'}
    need(isinstance(video,dict) and set(video)<=set(parent)|metadata,'VIEW_VIDEO_FIELDS')
    need(all(k in video and video[k]==v for k,v in parent.items()),'VIEW_VIDEO_MISMATCH')
    need(all(v is None or type(v) in (str,int,float,bool) for k,v in video.items() if k not in parent),'VIEW_METADATA_TYPE')
    binding=view['binding'];expected=source['binding']
    need(isinstance(binding,dict) and set(binding)=={'analysisId','articleSha256','components'},'VIEW_BINDING_FIELDS')
    need(binding['analysisId']==expected['analysisId'] and binding['articleSha256']==expected['articleSha256'],'VIEW_ARTICLE_BINDING')
    components=binding['components']
    need(isinstance(components,list) and components and all(c in expected['components'] for c in components),'VIEW_COMPONENTS')
    need(len({c['componentId'] for c in components})==len(components),'VIEW_COMPONENTS')
    article=source['analysis']['content_markdown']
    need(isinstance(view['analysis'],dict) and view['analysis']=={'content_markdown':article}
         and delivery.sha(article.encode())==expected['articleSha256'],'VIEW_ARTICLE_CHANGED')
    quotes=view['quoteChoices']
    need(isinstance(quotes,list) and all(isinstance(q,str) and q in article for q in quotes),'VIEW_QUOTE_NOT_FROZEN')
    return raw

def receive(directory,handoff,reviewed_source=None):
    directory=Path(directory);info,source=state(directory)
    need(not info.get('packageSha256'),'SEALED_ATTEMPT')
    marker,received_files=validate_handoff(handoff,with_files=True);job=marker['job']
    framework=interface.strict(received_files['content-form.json']).get('framework',form.V1)
    expected={'schema':SCHEMA,'taskId':info['claim']['taskId'],'attempt':info['claim']['attempt'],
              'inputSha256':info['claim']['inputSha256'],'frameworkSha256':form.contract_api()['declaration'](b'',framework)['frameworkSha256']}
    identity={**delivery.motion_identity(source['video']), 'videoId':source['video']['id']}
    if any(k in job for k in identity): expected.update(identity)
    need(job==expected,'TASK_SOURCE_OR_FRAMEWORK_MISMATCH')
    view_raw=reviewed_view(reviewed_source,source) if reviewed_source is not None else None
    view_sha=delivery.sha(view_raw) if view_raw is not None else None
    normalized=None
    if view_raw is not None:
        view=interface.strict(view_raw)
        normalized=interface.encoded({**view,'video':source['video']})
    normalized_sha=delivery.sha(normalized) if normalized is not None else None
    digest=delivery.sha(delivery.canonical(marker));result_path=directory/'local-receive.json'
    accepted=directory/'accepted'
    def check_view_snapshot():
        saved=accepted/'reviewed-source.json'
        need((delivery.sha(interface.regular(saved)) if saved.exists() else None)==view_sha,'ACCEPTED_VIEW_CHANGED')
        if view_sha is not None:
            need(delivery.sha(interface.regular(accepted/'normalized-source.json'))==normalized_sha,'ACCEPTED_VIEW_CHANGED')
            adaptation=read(accepted/'source-adaptation.json')
            need(adaptation.get('reviewedSourceSha256')==view_sha and adaptation.get('normalizedSourceSha256')==normalized_sha
                 and adaptation.get('taskBinding')==expected,'ACCEPTED_VIEW_CHANGED')
    if result_path.exists():
        prior=read(result_path);need(prior['handoffSha256']==digest and prior.get('reviewedSourceSha256')==view_sha
            and prior.get('normalizedSourceSha256')==normalized_sha,'RECEIVE_ALREADY_DIFFERENT')
        check_view_snapshot()
        interface.verify_assembled(directory/'accepted/assembled',source['binding']);return prior
    if accepted.exists():
        need(read(accepted/'handoff.json')==marker,'ACCEPTED_HANDOFF_CHANGED')
        check_view_snapshot()
        result=read(accepted/'compile-result.json')
    else:
        with tempfile.TemporaryDirectory(prefix='.receive-',dir=directory) as working:
            work=Path(working)
            incoming=work/'incoming';incoming.mkdir()
            for name,raw in received_files.items():
                target=incoming/name;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(raw)
            save(incoming/'COMPLETE.json',marker);validate_handoff(incoming)
            compile_source=directory/'input.json'
            compile_form=incoming/'content-form.json'
            if view_raw is not None:
                (work/'reviewed-source.json').write_bytes(view_raw)
                compile_source=work/'normalized-source.json';compile_source.write_bytes(normalized)
                original=read(compile_form)
                need(original.get('sourceSha256')==view_sha,'VIEW_FORM_SOURCE_MISMATCH')
                compile_form=work/'normalized-form.json'
                save(compile_form,{**original,'sourceSha256':normalized_sha})
                save(work/'source-adaptation.json',{'reviewedSourceSha256':view_sha,
                    'normalizedSourceSha256':normalized_sha,'taskBinding':expected,
                    'rule':'video exactly from full frozen task input; reviewed component subset preserved'})
            result=form.compile_input(compile_source,compile_form,incoming/'scene.js',work/'compiled',work/'assembled')
            save(work/'handoff.json',marker);save(work/'compile-result.json',result)
            os.rename(work,accepted)
    info['sceneInterface']=interface.verify_assembled(accepted/'assembled',source['binding']);save(directory/'state.json',info)
    prior={'status':'awaiting_real_qa','handoffSha256':digest,'assembly':result,'leaseChecked':False,
           'reviewedSourceSha256':view_sha,'normalizedSourceSha256':normalized_sha,'taskBinding':expected}
    save(result_path,prior);return prior

def qa_ready(directory,qa_path):
    directory=Path(directory);info,source=state(directory);read(directory/'local-receive.json')
    qa=read(qa_path)
    need(qa.get('schema')=='motion-qa/v1' and qa.get('passed') is True and not qa.get('testFixture'),'REAL_QA_REQUIRED')
    evidence=qa.get('evidence')
    need(isinstance(evidence,list) and evidence,'QA_EVIDENCE_REQUIRED')
    kinds=set()
    for item in evidence:
        need(isinstance(item,dict) and item.get('kind') in ('visual','interaction','source'),'QA_EVIDENCE_KIND')
        p=Path(item.get('path','')).resolve()
        need(any(p.is_relative_to(root) for root in REPORT_ROOTS),'QA_EVIDENCE_LOCATION')
        need(delivery.sha(interface.regular(p))==item.get('sha256'),'QA_EVIDENCE_CHANGED')
        kinds.add(item['kind'])
    need({'visual','interaction','source'}<=kinds,'QA_EVIDENCE_INCOMPLETE')
    # Reuse the real gate, including final file/article hashes and source binding.
    title=read(directory/'accepted/assembled/presentation.json')['title']
    delivery.build_package(info,source,directory/'accepted/assembled',qa_path,title,'本地固定框架交付',{'name':'local-picture-form','version':'scene-interface-v1+picture-form-v1'})
    save(directory/'local-qa-ready.json',{'schema':SCHEMA,'qaPath':str(Path(qa_path).resolve()),'qaSha256':delivery.sha(interface.regular(qa_path))})
    return {'status':'qa_ready','uploaded':False}

async def remote(command,directory,token,client):
    directory=Path(directory);info,source=state(directory);auth={'X-Motion-Agent-Token':token}
    receipt=await delivery.get_receipt(client,auth,info,directory)
    if command=='heartbeat':
        delivery.active(receipt,bool(info.get('packageSha256')))
        need(not info.get('packageSha256'),'SEALED_USE_RECEIPT')
        return await delivery.beat(client,auth,info)
    declaration=directory/'accepted/assembled/assets/form-declaration.json'
    version=read(declaration)['framework'] if declaration.is_file() else None
    expected_support=form.contract_api()['framework_support'](version) if version else None
    compatibility=receipt.get('contentFormCompatibility')
    supported=expected_support is not None and expected_support in [receipt.get('contentFormSupport'),*(compatibility if isinstance(compatibility,list) else [])]
    if command=='publish':
        need(supported,'SERVER_FRAMEWORK_NOT_READY')
        approval=read(directory/'local-qa-ready.json');qa=Path(approval['qaPath'])
        need(delivery.sha(interface.regular(qa))==approval['qaSha256'],'QA_CHANGED')
        qa_ready(directory,qa)
        if receipt['status']!='integrated':delivery.active(receipt,bool(info.get('packageSha256')))
        receipt=await delivery.deliver(client,token,directory,directory/'accepted/assembled',qa,
            read(directory/'accepted/assembled/presentation.json')['title'],'本地固定框架交付',{'name':'local-picture-form','version':'scene-interface-v1+picture-form-v1'})
    updated=supported and receipt['status']=='integrated' and receipt.get('selected') is True and bool(receipt.get('artifactId')) and receipt.get('packageSha256')==info.get('packageSha256',read(directory/'state.json').get('packageSha256'))
    result={'status':'updated' if updated else ('integrated_not_selected' if receipt.get('selected') is not True else 'integrated_unverified') if receipt['status']=='integrated' else receipt['status'], 'updated':updated,'receipt':receipt}
    save(directory/'local-result.json',result);return result

async def session(directory, token, client, seconds=3600, interval=30):
    """Explicit finite foreground owner; no task creation, auto-publish or daemon."""
    import time
    need(type(seconds) is int and 1<=seconds<=86400,'SESSION_DEADLINE')
    need(type(interval) is int and 1<=interval<=30,'SESSION_INTERVAL')
    deadline=time.monotonic()+seconds;beats=0
    while True:
        with delivery.transaction(Path(directory)):
            info,_=state(directory)
            receipt=await delivery.get_receipt(client,{'X-Motion-Agent-Token':token},info,Path(directory))
            if receipt['status']=='integrated' or receipt['status'] not in ('leased','producing','produced','uploaded','validating'):
                return {'status':'session_stopped','reason':receipt['status'],'heartbeats':beats,'receipt':receipt}
            delivery.active(receipt,bool(info.get('packageSha256')))
            if not info.get('packageSha256'):
                await delivery.beat(client,{'X-Motion-Agent-Token':token},info);beats+=1
        remaining=deadline-time.monotonic()
        if remaining<=0:return {'status':'session_deadline','heartbeats':beats,'taskReplaced':False}
        await asyncio.sleep(min(interval,remaining))

def main():
    parser=argparse.ArgumentParser(description=__doc__);sub=parser.add_subparsers(dest='command',required=True)
    for name in ('request','submit','receive','qa-ready','publish','receipt','heartbeat','session'):
        p=sub.add_parser(name)
        identity=p.add_mutually_exclusive_group()
        identity.add_argument('--video',type=delivery.checked_video,help='核对BV_pN，避免错交分P')
        identity.add_argument('--video-id',type=int,help='旧数字ID兼容核对')
        if name=='request':p.add_argument('--framework',choices=(form.V1,form.V2),default=form.V2)
        if name=='submit':p.add_argument('--input-dir',type=Path,required=True)
        else:p.add_argument('--state-dir',type=Path,required=True)
        if name in ('request','submit'):p.add_argument('--output-dir',type=Path,required=True)
        if name=='receive':
            p.add_argument('--handoff-dir',type=Path,required=True)
            p.add_argument('--reviewed-source',type=Path)
        if name=='qa-ready':p.add_argument('--qa-file',type=Path,required=True)
        if name=='session':p.add_argument('--seconds',type=int,default=3600);p.add_argument('--interval',type=int,default=30)
        if name in ('publish','receipt','heartbeat','session'):p.add_argument('--token-file',type=Path,required=True)
    a=parser.parse_args()
    try:
        if a.video is not None or a.video_id is not None:
            if a.command=='submit':
                info=read(a.input_dir/'job.json')
            else:
                info,source=state(a.state_dir)
                info={**info, **delivery.motion_identity(source['video'])}
            delivery.matches_video(info,a.video,a.video_id)
        if a.command=='submit':result=submit(a.input_dir,a.output_dir)
        elif a.command=='session':
            async def keep():
                import httpx
                info,_=state(a.state_dir)
                async with httpx.AsyncClient(base_url=delivery.origin(info['origin']),timeout=60,follow_redirects=False) as client:
                    return await session(a.state_dir,delivery.credential(a.token_file),client,a.seconds,a.interval)
            result=asyncio.run(keep())
        else:
            with delivery.transaction(a.state_dir):
                if a.command=='request':result=request(a.state_dir,a.output_dir,a.framework)
                elif a.command=='receive':result=receive(a.state_dir,a.handoff_dir,a.reviewed_source)
                elif a.command=='qa-ready':result=qa_ready(a.state_dir,a.qa_file)
                else:
                    async def run():
                        import httpx
                        info,_=state(a.state_dir)
                        async with httpx.AsyncClient(base_url=delivery.origin(info['origin']),timeout=60,follow_redirects=False) as client:
                            return await remote(a.command,a.state_dir,delivery.credential(a.token_file),client)
                    result=asyncio.run(run())
        print(json.dumps(result,ensure_ascii=False))
    except Exception as e:
        if a.command in ('publish','receipt','heartbeat','session'):
            try:save(a.state_dir/'local-error.json',{'status':'result_unconfirmed','operation':a.command,'errorType':type(e).__name__,'updated':False,'next':'same state receipt; no new task or upload key'})
            except OSError:pass
        # No token/header/HTTP body in failure output. Original receipt/state remain.
        parser.exit(1,'local delivery stopped: '+type(e).__name__+' '+(str(e) if isinstance(e,(ValueError,KeyError)) else '')+'\n')
if __name__=='__main__':main()
