#!/usr/bin/env python3
"""Versioned picture form compiler. Preserves immutable v1; new requests use v2."""
import argparse
import json
from pathlib import Path
import motion_scene_interface as interface

SCHEMA = 'motion-content-form/v1'
SLOTS = 'motion-content-slots/v1'
LIMITS = {'theme':24, 'name':18, 'summary':50, 'explanation':80, 'quote':80, 'note':30, 'sourceSection':60}
ROOT = Path(__file__).resolve().parents[1]
import runpy
CONTRACT_MODULE = Path(__file__).with_name('framework')/'motion_content_form.py' if Path(__file__).with_name('framework').is_dir() else ROOT/'server/app/services/motion_content_form.py'
def contract_api():
    return runpy.run_path(str(CONTRACT_MODULE))
LAYER = Path(__file__).with_name('framework')/'form-content-layer.js' if Path(__file__).with_name('framework').is_dir() else ROOT/'web/public/component-motion/runtime/form-content-layer.js'
V1='motion-picture-form/v1'
V2='motion-picture-form/v2'
V1_LAYER=LAYER.with_name('form-content-layer-v1.js')
V2_WRAPPER=LAYER.with_name('picture-form-v2.js')
PANZOOM=LAYER.with_name('panzoom-2d.js')
V2_RUNTIME=LAYER.with_name('picture-runtime-v2.js')
PALETTE=LAYER.with_name('palette-rules.js')
WRAPPER = '''import scene from './assets/maker/scene.js';
import slots from './assets/content-slots.js';
import {mount} from './assets/form-content-layer.js';
const portrait=window.cmJ28Config.height>window.cmJ28Config.width;
const layer=mount(window,slots,{width:portrait?720:1120,height:portrait?1120:720,
  layout:portrait?'portrait':'landscape',host:document.querySelector('#scene')});
export default {...scene,
  prepareFrame(t,index){layer.update(index);return scene.prepareFrame(t,index);},
  resize(width,height){scene.resize(width,height);layer.resize(width,height);},
  setTheme(value){scene.setTheme?.(value);layer.setTheme(value);},
  setAccent(index){scene.setAccent?.(index);layer.setAccent(index);}
};
'''

def read(path):
    return interface.strict(interface.regular(Path(path)))

def save(path, value):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2)+'\n')

def blank(source_path, base_path=None, framework=V1):
    source = read(source_path)
    base = read(base_path) if base_path else {'steps':[{}]}
    return {**({'framework':framework} if framework==V2 else {}), 'schema':SCHEMA, 'sourceSha256':interface.digest(interface.regular(source_path)),
        'theme':'', 'capabilities':base.get('capabilities', {'inspect':False,'theme':framework==V2,'accent':False}),
        'steps':[{**({'sourceSection':''} if framework==V2 else {}),'name':'','summary':'','explanation':'','quote':'','speaker':'','note':'',
                  'fieldPaths':s.get('fieldPaths',[]), 'start':s.get('start',0),
                  'boundaryEnd':s.get('boundaryEnd',0), 'motionEnd':s.get('motionEnd'),
                  'timeSource':s.get('timeSource','unknown')} for s in base['steps']]}

def compile_form(source_path, form_path):
    source, form = read(source_path), read(form_path)
    interface.need(isinstance(form,dict), 'FORM_FIELDS')
    fields=set(form)-{'framework'}
    interface.need(fields=={'schema','sourceSha256','theme','capabilities','steps'} or form.get('framework')==V2 and fields=={'schema','sourceSha256','capabilities','steps'}, 'FORM_FIELDS')
    interface.need(form.get('schema')==SCHEMA, 'FORM_SCHEMA')
    interface.need(form.get('sourceSha256')==interface.digest(interface.regular(source_path)), 'FORM_SOURCE_CHANGED')
    interface.need(form.get('framework',V1) in (V1,V2),'FORM_FRAMEWORK')
    video = source.get('video',{})
    interface.need(isinstance(video.get('title'),str) and isinstance(video.get('creator_name'),str), 'FORM_VIDEO_METADATA_REQUIRED')
    if form.get('framework')==V2:interface.need(len(video['title'])<=80 and len(video['creator_name'])<=30,'FORM_V2_SOURCE_TEXT_BUDGET')
    if form.get('framework')==V2:
        interface.need(isinstance(form.get('capabilities'),dict) and form['capabilities'].get('theme') is True, 'FORM_V2_THEME_REQUIRED')
        interface.need(isinstance(form.get('theme',''),str), 'FORM_THEME_REQUIRED')
        form={**form,'theme':form.get('theme','').strip() or video['title']}
    interface.need(isinstance(form.get('theme'),str) and form['theme'].strip(), 'FORM_THEME_REQUIRED')
    interface.need(isinstance(form.get('steps'),list) and 1<=len(form['steps'])<=256, 'FORM_STEPS_REQUIRED')
    warnings=[]
    def text(row, key, required=False):
        value=row.get(key,'')
        interface.need(isinstance(value,str) and len(value)<=20000 and (not required or value.strip()), 'FORM_'+key.upper()+'_REQUIRED_OR_INVALID')
        if form.get('framework')==V2:interface.need(len(value)<=(80 if key=='theme' and value==video['title'] else LIMITS.get(key,80)),'FORM_V2_TEXT_BUDGET:'+key)
        if len(value)>LIMITS.get(key,20000):warnings.append({'field':key,'characters':len(value),'suggestedMaximum':LIMITS[key]})
        return value
    text(form,'theme',True)
    presentation={'schema':'motion-presentation/v1','binding':source.get('binding'),
                  'title':form['theme'],'capabilities':form.get('capabilities'),'steps':[]}
    slots={'schema':SLOTS,'binding':source.get('binding'),'video':video,'theme':form['theme'],'steps':[]}
    for i,s in enumerate(form['steps']):
        interface.need(isinstance(s,dict) and (set(s)-({'sourceSection'} if form.get('framework')==V2 else set()))=={'name','summary','explanation','quote','speaker','note','fieldPaths','start','boundaryEnd','motionEnd','timeSource'},'FORM_STEP_FIELDS')
        row={k:text(s,k,k in ('name','summary')) for k in ('name','summary','explanation','quote','speaker','note')}
        if form.get('framework')==V2:
            section=text(s,'sourceSection')
            import re
            interface.need(section==section.strip() and not re.search(r'[\x00-\x1f\x7f]',section),'FORM_SOURCE_SECTION_INVALID')
            interface.need(not section or section in contract_api()['source_sections'](source.get('analysis',{}).get('content_markdown','')), 'FORM_SOURCE_SECTION_NOT_FROZEN_SOURCE')
            row['sourceSection']=section
        interface.need(not row['explanation'] or row['summary'].strip()!=row['explanation'].strip(), 'FORM_DUPLICATE_SUMMARY_EXPLANATION')
        if row['quote']:
            corpus=source.get('quoteChoices',[])
            article=source.get('analysis',{}).get('content_markdown','')
            interface.need(row['quote'] in corpus or isinstance(article,str) and row['quote'] in article, 'FORM_QUOTE_NOT_FROZEN_SOURCE')
        if form.get('framework')==V2:
            import math
            interface.need(type(s.get('motionEnd')) in (int,float) and math.isfinite(s['motionEnd']), 'FORM_V2_MOTION_END_REQUIRED')
        timing={k:s.get(k) for k in ('start','boundaryEnd','motionEnd','timeSource','fieldPaths')}
        presentation['steps'].append({'id':'step-'+str(i+1),'title':row['name'],
            'text':'\n'.join(t for t in (row['summary'],row['explanation']) if t),
            'sourceQuote':row['quote'],**timing})
        slots['steps'].append({**row,**timing})
    if form.get('framework')==V2 and len(slots['steps']) > 1:
        durations=[s['motionEnd']-s['start'] for s in slots['steps'] if isinstance(s.get('motionEnd'),(int,float)) and isinstance(s.get('start'),(int,float))]
        if len(durations)==len(slots['steps']) and min(durations)>=5 and max(durations)-min(durations)<1e-9:
            warnings.append({'code':'MOTION_END_UNIFORM_LONG','severity':'warning','seconds':durations[0], 'message':'请逐步核对真实最后动作帧：多步均为同一长时长，禁止用固定秒数代替 motionEnd。真实宿主验收须核对动作终点。'})
    # Existing pinned validator still strips/rejects according to the v1 contract.
    validated=interface.presentation_value(interface.encoded(presentation),source,interface.frozen_bytes())
    return validated,slots,warnings

def compile_input(source_path, form_path, scene_file, output_dir, assembled_dir=None):
    output=Path(output_dir)
    scene=Path(scene_file).resolve().parent
    resolved=output.resolve()
    interface.need(scene!=resolved and scene not in resolved.parents and resolved not in scene.parents, 'FORM_INPUT_OUTPUT_OVERLAP')
    interface.need(not any(p.is_symlink() for p in output.parents), 'FORM_OUTPUT_SYMLINK')
    interface.need(not output.exists() and not output.is_symlink(), 'FORM_OUTPUT_EXISTS')
    presentation,slots,warnings=compile_form(source_path,form_path)
    raw=interface.regular(scene_file)
    framework=read(form_path).get('framework',V1)
    layer=LAYER if framework==V2 else V1_LAYER
    wrapper=interface.regular(V2_WRAPPER) if framework==V2 else WRAPPER.encode()
    audit=[]
    if framework==V2:
        interface.need(b'createScene' in raw,'FORM_V2_SCENE_FACTORY_REQUIRED')
        # Advisory source inspection is followed by the runtime's actual function check and host QA.
        import re
        tokens=r'''//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`'''
        code=re.sub(tokens, lambda m: '' if m[0].startswith(('//','/*')) else m[0], raw.decode('utf-8'))
        interface.need(re.search(r'\bsetTheme\b',code) is not None,'FORM_V2_SET_THEME_REQUIRED')
        from motion_color_audit import audit_scene
        audit=audit_scene(scene_file)
    output.mkdir(parents=True)
    (output/'scene.js').write_bytes(wrapper)
    (output/'assets/maker').mkdir(parents=True)
    (output/'assets/maker/scene.js').write_bytes(raw)
    assets=Path(scene_file).parent/'assets'
    if assets.exists():
        interface.need(not assets.is_symlink(),'FORM_ASSET_SYMLINK')
        for file in assets.rglob('*'):
            interface.need(not file.is_symlink(),'FORM_ASSET_SYMLINK')
            if file.is_file():
                name=file.relative_to(assets)
                interface.need(file.suffix.lower() in interface.EXTENSIONS,'FORM_ASSET_TYPE')
                target=output/'assets/maker/assets'/name
                target.parent.mkdir(parents=True,exist_ok=True)
                target.write_bytes(interface.regular(file))
    save(output/'presentation.json',presentation)
    save(output/'assets/content-slots.json',slots)
    (output/'assets/content-slots.js').write_text('export default '+interface.encoded(slots).decode()+';\n')
    (output/'assets/form-content-layer.js').write_bytes(interface.regular(layer))
    if framework==V2:
        (output/'assets/palette-rules.js').write_bytes(interface.regular(PALETTE))
        (output/'assets/panzoom-2d.js').write_bytes(interface.regular(PANZOOM))
    save(output/'assets/form-declaration.json',contract_api()['declaration'](interface.regular(output/'assets/content-slots.json'),framework))
    save(output/'assets/form-framework-lock.json',{'schema':SCHEMA,
        'wrapperSha256':interface.digest(wrapper),
        'layerSha256':interface.digest(interface.regular(layer))})
    result={'status':'compiled','schema':SCHEMA,'warnings':warnings, 'colorAudit':audit, 'framework':framework,
            'presentationSha256':interface.digest(interface.encoded(presentation)),
            'contentSlotsSha256':interface.digest(interface.encoded(slots))}
    if assembled_dir:
        result['assembly']=interface.assemble_scene(output,assembled_dir,read(source_path))
        result['verification']=interface.verify_assembled(assembled_dir,presentation['binding'])
    return result

def verify_form(directory):
    directory=Path(directory)
    version=read(directory/'assets/form-declaration.json')['framework']
    api=contract_api();frozen=api['contract'](version,read(directory/'assets/form-declaration.json')['frameworkSha256'])
    for name in ('scene.js','assets/form-content-layer.js',*(['assets/palette-rules.js'] if version==V2 else [])):
        interface.need(interface.digest(interface.regular(directory/name))==frozen['files'][name],'FORM_PUBLIC_FRAMEWORK_CHANGED:'+name)
    if 'assets/panzoom-2d.js' in frozen['files']:
        interface.need(interface.digest(interface.regular(directory/'assets/panzoom-2d.js'))==frozen['files']['assets/panzoom-2d.js'],'FORM_PUBLIC_FRAMEWORK_CHANGED:assets/panzoom-2d.js')
    slots=read(directory/'assets/content-slots.json')
    interface.need(interface.regular(directory/'assets/content-slots.js')==('export default '+interface.encoded(slots).decode()+';\n').encode(),'FORM_SLOT_MODULE_CHANGED')
    return {'status':'form-framework-verified','schema':SCHEMA,'framework':version}

def example69(output_dir):
    output=Path(output_dir)
    interface.need(not output.exists(),'FORM_OUTPUT_EXISTS')
    import os
    static=Path(os.environ.get('BLIH_STATIC_MOTION_DIR',str(ROOT/'data/motion/static')))
    original=static/'articles/69'
    raw=interface.regular(original/'data.js').decode()
    data=json.JSONDecoder().raw_decode(raw.split('window.HUASHU_DATA["69"]=',1)[1].lstrip())[0]
    base=read(static/'presentations/69.json')
    source={'kind':'offline-reviewed-original-69-not-a-production-task', 'binding':base['binding'],
            'video':{'id':69,'bvid':data['bvid'],'title':data['video_title'],'creator_name':data['creator_name']},
            'quoteChoices':[s['source_quote'] for s in data['steps']]}
    output.mkdir(parents=True)
    save(output/'source.json',source)
    form=blank(output/'source.json',static/'presentations/69.json')
    save(output/'blank-form.json',form)
    form['theme']=data['title']
    # The unchanged original renderer/materials have no complete dark palette.
    form['capabilities']['theme']=False
    for row,old in zip(form['steps'],data['steps']):
        row.update(name=old['title'],summary=old['caption'],quote=old['source_quote'],speaker=old['speaker'],
                   note='嘉宾观点图解 · 关系示意')
    save(output/'69-form.json',form)
    maker=output/'maker';maker.mkdir()
    (maker/'scene.js').write_bytes(interface.regular(ROOT/'scripts/motion_content_examples/legacy69-scene.js'))
    names=['bootstrap-0.js','runtime/om-engine.js','vendor/gsap.min.js','vendor/three.min.js',
           'runtime/om.js','runtime/cm-components.js','runtime/cm-3d-fx.js','data.js','scene.js',
           'fonts/fonts.css','fonts/NotoSansSC-500.woff','fonts/Inter-var.woff']
    for name in names:
        target=maker/'assets/legacy'/name;target.parent.mkdir(parents=True,exist_ok=True)
        target.write_bytes(interface.regular(original/name))
    (maker/'assets/legacy/inspect-controls.js').write_bytes(interface.regular(ROOT/'web/public/component-motion/runtime/inspect-controls.js'))
    return {'status':'original69-example-created','source':'source.json','blank':'blank-form.json',
            'example':'69-form.json','maker':'maker/scene.js','newExplanationAdded':False,'productionTaskCreated':False}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    commands=p.add_subparsers(dest='command',required=True)
    new=commands.add_parser('new');new.add_argument('--source-file',type=Path,required=True);new.add_argument('--base-presentation',type=Path);new.add_argument('--output-file',type=Path,required=True);new.add_argument('--framework',choices=(V1,V2),default=V2)
    compile=commands.add_parser('compile')
    for name in ('source-file','form-file','scene-file','output-dir'):compile.add_argument('--'+name,type=Path,required=True)
    compile.add_argument('--assemble-dir',type=Path)
    verify=commands.add_parser('verify');verify.add_argument('directory',type=Path)
    example=commands.add_parser('example69');example.add_argument('--output-dir',type=Path,required=True)
    a=p.parse_args()
    try:
        if a.command=='new':
            interface.need(not a.output_file.exists(),'FORM_OUTPUT_EXISTS');save(a.output_file,blank(a.source_file,a.base_presentation,a.framework));result={'status':'blank-created'}
        elif a.command=='example69':result=example69(a.output_dir)
        elif a.command=='verify':result=verify_form(a.directory)
        else:result=compile_input(a.source_file,a.form_file,a.scene_file,a.output_dir,a.assemble_dir);result['formFramework']=verify_form(a.output_dir)
        print(json.dumps(result,ensure_ascii=False))
    except (interface.InterfaceError,ValueError,KeyError,TypeError) as e:
        p.exit(1,'content form stopped: '+str(e)+'\n')

if __name__=='__main__':main()
