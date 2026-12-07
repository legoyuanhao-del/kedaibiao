"""Synthetic request -> submit -> receive -> assembly; no real DB, identity or network."""
from pathlib import Path
import hashlib,json,sys
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
import motion_content_form as form
import motion_local_delivery as local
import motion_scene_interface as interface

def create(root, sources=None, source_section=""):
    root=Path(root);root.mkdir(parents=True,exist_ok=True);entries={};checks=[]
    text='输入经过核验后成为正式输出。只有完成核验，才显示完成状态。'
    for dimension in ('2d','3d'):
        base=root/dimension;base.mkdir()
        state=base/'state';state.mkdir()
        binding={'analysisId':501,'articleSha256':hashlib.sha256(text.encode()).hexdigest(),'components':[{'componentId':'process','sha256':'2'*64}]}
        source={'video':{'id':501,'bvid':'BV1MKbY6JECF','page_number':1,'title':'数据从输入到完成','creator_name':'隔离合成验收'},'analysis':{'content_markdown':text},'binding':binding}
        if sources is not None:
            source=sources[dimension];binding=source['binding']
        raw=interface.encoded(source);(state/'input.json').write_bytes(raw)
        info={'videoId':source['video']['id'],'claim':{'taskId':'11111111-1111-4111-8111-111111111111','attempt':1,'inputSha256':interface.digest(raw)}}
        local.save(state/'state.json',info)
        request=base/'request';local.request(state,request)
        maker=base/'maker';maker.mkdir()
        for name in ('job.json','content-form.json'):(maker/name).write_bytes((request/name).read_bytes())
        content=local.read(maker/'content-form.json');content.pop('theme');content['capabilities']={'inspect':dimension=='3d','theme':True,'accent':False}
        first=content['steps'][0];first.update(name='核验后再进入下一步',summary='输入需要经过核验，才能成为正式输出。',explanation='保留输入与核验两个环节，区分正在处理和已经完成。',quote='输入经过核验后成为正式输出。',speaker='合成示例',note='仅用于框架验收，不代表真实作品',fieldPaths=['structure.components[0]'],start=0,boundaryEnd=1.5,motionEnd=1.2,timeSource='authored')
        first['sourceSection']=source_section
        content['steps'].append({**first,'name':'完成后停驻','summary':'结果显示后停在末态，可以重播或查看细节。','explanation':'三维查看只改变视角，不改变当前步骤与时间。','start':1.5,'boundaryEnd':3,'motionEnd':2.7})
        form.save(maker/'content-form.json',content)
        (maker/'scene.js').write_bytes((ROOT/f'tests/motion_v2/scene-{dimension}.js').read_bytes())
        handoff=base/'handoff';local.submit(maker,handoff);received=local.receive(state,handoff)
        assembled=state/'accepted/assembled';api=form.contract_api();presentation=local.read(assembled/'presentation.json');declaration=local.read(assembled/'assets/form-declaration.json')
        api['validate'](declaration,presentation,lambda n:(assembled/n).read_bytes(),source)
        assert declaration['framework']==form.V2 and received['status']=='awaiting_real_qa'
        artifact=('22222222' if dimension=='2d' else '33333333')+'-1111-4111-8111-111111111111'
        entries[dimension]={'videoId':source['video']['id'],'artifactId':artifact,'analysisId':binding['analysisId'],'articleSha256':binding['articleSha256'],'components':binding['components'],'title':presentation['title'],'transport':'isolated','playerPath':'/api/motion-player/'+artifact,'packageSha256':'4'*64,'presentation':presentation,'contentForm':declaration,'assembled':str(assembled)}
        checks.append({'dimension':dimension,'pipeline':'request/submit/receive/assemble/verify/server-pure-validate','colorAudit':received['assembly']['colorAudit'],'files':interface.file_records(interface.content_files(assembled,assembled=True))})
    import os
    if sources is None: os.environ['BLIH_DATA_DIR']=str(root/'unused-isolated-data')
    sys.path.insert(0,str(ROOT/'server'))
    from app.services.motion_packages import render_player,security_headers
    players={}
    for entry in entries.values():
        aid=entry['artifactId'];html,headers=render_player('http://127.0.0.1:8842',aid)
        players[aid]={'html':html,'headers':headers,'assetHeaders':security_headers('http://127.0.0.1:8842',aid),'files':interface.file_records(interface.content_files(entry['assembled'],assembled=True))}
    form.save(root/'players.json',players)
    form.save(root/'entries.json',entries);form.save(root/'checks.json',checks)
    return entries

if __name__=='__main__':create(Path(sys.argv[1]))
