from pathlib import Path
import sys,hashlib,json
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tests'))
from motion_v2_fixture import create,form,interface,local

def test_v2_local_pipeline_and_v1_compatibility(tmp_path):
    entries=create(tmp_path/'fixture')
    api=form.contract_api()
    assert api['framework_support'](form.V1)['frameworkSha256']=='930925fe3138f1df7837a5d0f1e75508f8d8e6c693e1ef7bf9d91a62f1641d4a'
    assert hashlib.sha256(form.V1_LAYER.read_bytes()).hexdigest()=='201a9d25a9c34bf535b3a3764a117a28fac20c0246c4ae7045bd4c2aeef0fe92'
    base=tmp_path/'fixture/2d';source=base/'state/input.json';old=local.read(base/'maker/content-form.json');old.pop('framework');old['theme']='兼容旧主题'
    for step in old['steps']:step.pop('sourceSection',None)
    old['capabilities']={'inspect':False,'theme':False,'accent':False};form.save(tmp_path/'old-form.json',old)
    maker=tmp_path/'old-maker';maker.mkdir();(maker/'scene.js').write_text('export default {prepareFrame(){},resize(){}};')
    form.compile_input(source,tmp_path/'old-form.json',maker/'scene.js',tmp_path/'old-compiled',tmp_path/'old-assembled')
    olddir=tmp_path/'old-assembled';decl=local.read(olddir/'assets/form-declaration.json');assert decl['framework']==form.V1
    api['validate'](decl,local.read(olddir/'presentation.json'),lambda n:(olddir/n).read_bytes(),local.read(source))
    # v2 declarations cannot smuggle a v1 wrapper, and v1 fingerprints stay exact.
    for entry in entries.values():
        d=Path(entry['assembled']);v=entry['contentForm'];p=entry['presentation'];source=local.read(d.parents[1]/'input.json')
        try:api['validate'](v,p,lambda n: b'changed' if n=='assets/palette-rules.js' else (d/n).read_bytes(),source)
        except ValueError as e:assert 'FRAMEWORK_CHANGED' in str(e)
        else:raise AssertionError('tampered palette accepted')
    # Raw collision audit and safe/direct ctx.color exclusions use runtime math.
    from motion_color_audit import audit_scene
    raw=tmp_path/'colors.js';raw.write_text("// '#fff' ignored\nconst a='#fff',b='#000',c=ctx.color('#fff'),d='#bf633e';")
    audit=audit_scene(raw);assert [r['color'] for r in audit]==['#fff','#000']
    assert all(r['line']==2 and r['themes'][0]['suggested']!=r['color'] for r in audit)

def test_v2_portable_kit_compiles_identical_bytes(tmp_path):
    import os,subprocess,zipfile
    import package_motion_maker_kit as kit
    entries=create(tmp_path/'fixture')
    base=tmp_path/'fixture/3d';assembled=Path(entries['3d']['assembled'])
    package=tmp_path/'kit.zip'
    kit.export(package,base/'state/input.json',base/'maker/content-form.json',assembled)
    portable=tmp_path/'portable'
    with zipfile.ZipFile(package) as z:z.extractall(portable)
    import re
    for name in ('motion-maker-interface.md','kimi-v2-migration-brief.md','motion-agent/01-form-and-admission-rules.md','motion-agent/02-scene-and-runtime-rules.md'):
        path=portable/'docs'/name
        assert path.read_bytes()==(ROOT/'docs'/name).read_bytes()
        for link in re.findall(r'\]\(([^)]+)\)',path.read_text()):
            assert (path.parent/link).is_file(),(name,link)
    result=subprocess.run([sys.executable,str(portable/'scripts/motion_content_form.py'),'compile',
        '--source-file',str(portable/'EXAMPLE/source.json'),'--form-file',str(portable/'EXAMPLE/content-form.json'),
        '--scene-file',str(portable/'EXAMPLE/scene.js'),'--output-dir',str(tmp_path/'compiled'),
        '--assemble-dir',str(tmp_path/'assembled')],cwd=portable,env={**os.environ,'PYTHONPATH':''},capture_output=True,text=True)
    assert result.returncode==0,result.stderr
    files=lambda d:interface.file_records(interface.content_files(d,assembled=True))
    assert files(assembled)==files(tmp_path/'assembled')


def test_v2_optional_theme_uses_frozen_original_title(tmp_path):
    entries=create(tmp_path/'fixture')
    base=tmp_path/'fixture/2d';source=base/'state/input.json';content=local.read(base/'maker/content-form.json')
    assert 'theme' not in content
    title=local.read(source)['video']['title']
    for value in ('missing','','  ','制作方的可选检索名'):
        candidate=dict(content)
        if value!='missing':candidate['theme']=value
        form.save(tmp_path/'form.json',candidate)
        presentation,slots,_=form.compile_form(source,tmp_path/'form.json')
        assert slots['video']['title']==title
        assert presentation['title']==(value if value=='制作方的可选检索名' else title)
    candidate={**content,'theme':None};form.save(tmp_path/'form.json',candidate)
    try:form.compile_form(source,tmp_path/'form.json')
    except interface.InterfaceError:pass
    else:raise AssertionError('non-string theme accepted')
    candidate.pop('theme');candidate.pop('framework');form.save(tmp_path/'form.json',candidate)
    try:form.compile_form(source,tmp_path/'form.json')
    except interface.InterfaceError:pass
    else:raise AssertionError('legacy required theme relaxed')


def test_v2_theme_required_and_true_motion_end_warning(tmp_path):
    import pytest
    create(tmp_path/'fixture')
    base=tmp_path/'fixture/2d';source=base/'state/input.json'
    content=local.read(base/'maker/content-form.json')
    content['capabilities']['theme']=False
    form.save(tmp_path/'form.json',content)
    with pytest.raises(interface.InterfaceError,match='FORM_V2_THEME_REQUIRED'):
        form.compile_form(source,tmp_path/'form.json')
    content['capabilities']['theme']=True
    content['steps'][0]['motionEnd']=None
    form.save(tmp_path/'form.json',content)
    with pytest.raises(interface.InterfaceError,match='FORM_V2_MOTION_END_REQUIRED'):
        form.compile_form(source,tmp_path/'form.json')
    for i,step in enumerate(content['steps']):
        step.update(start=i*6,boundaryEnd=(i+1)*6,motionEnd=(i+1)*6,timeSource='declared')
    # Keep the original permitted timeSource; timing audit must precede host QA, not invent a time source.
    original=local.read(base/'maker/content-form.json')
    for step,old in zip(content['steps'],original['steps']):step['timeSource']=old['timeSource']
    form.save(tmp_path/'form.json',content)
    _,_,warnings=form.compile_form(source,tmp_path/'form.json')
    assert any(w.get('code')=='MOTION_END_UNIFORM_LONG' for w in warnings)
    content['steps'][-1]['motionEnd']-=1
    form.save(tmp_path/'form.json',content)
    assert not any(w.get('code')=='MOTION_END_UNIFORM_LONG' for w in form.compile_form(source,tmp_path/'form.json')[2])
    scene=tmp_path/'maker';scene.mkdir();(scene/'scene.js').write_text('export function createScene(ctx){return {prepareFrame(){},resize(){}}}')
    with pytest.raises(interface.InterfaceError,match='FORM_V2_SET_THEME_REQUIRED'):
        form.compile_input(source,tmp_path/'form.json',scene/'scene.js',tmp_path/'compiled')
    assert not (tmp_path/'compiled').exists()

    # An SVG namespace URL is a string, not a line comment that can hide the real method.
    (scene/'scene.js').write_text('export function createScene(ctx){const ns="http://www.w3.org/2000/svg";return {prepareFrame(){},resize(){},setTheme(ctx){}}}')
    form.compile_input(source,tmp_path/'form.json',scene/'scene.js',tmp_path/'compiled')

def test_historical_v2_exact_framework_is_accepted_not_mixed(tmp_path):
    import pytest
    entry=create(tmp_path/'fixture')['2d'];d=Path(entry['assembled'])
    api=form.contract_api();historical='e4b6cef9446a0e12d7fa8e2fc0f115cfc04235beb784c8f5f151f225d3d2c33d'
    contents=interface.content_files(d,assembled=True)
    for name in ('form-content-layer.js','palette-rules.js'):
        contents['assets/'+name]=(ROOT/'tests/fixtures/motion-v2-pre-square'/name).read_bytes()
    contents['scene.js']=(ROOT/'tests/fixtures/motion-v2-pre-panzoom-scene.js').read_bytes()
    contents['runtime.js']=interface.frozen_bytes()['runtime.js'];contents.pop('assets/panzoom-2d.js')
    decl=api['declaration'](contents['assets/content-slots.json'],form.V2,historical)
    contents['assets/form-declaration.json']=interface.encoded(decl)+b'\n'
    source=local.read(d.parents[1]/'input.json')
    api['validate'](decl,entry['presentation'],contents.__getitem__,source)
    assert api['contract'](form.V2,historical)['files']['scene.js']==interface.digest(contents['scene.js'])
    assert any(v['frameworkSha256']==historical for v in api['framework_supports']())
    with pytest.raises(ValueError,match='DECLARATION_CHANGED'):api['contract'](form.V2,'f'*64)
    for name in ('scene.js','runtime.js'):
        mixed=dict(contents);mixed[name]=(d/name).read_bytes()
        with pytest.raises(ValueError,match='FRAMEWORK_CHANGED'):api['validate'](decl,entry['presentation'],mixed.__getitem__,source)
    with pytest.raises(ValueError,match='DECLARATION_CHANGED'):
        api['validate']({**decl,'frameworkSha256':'f'*64},entry['presentation'],contents.__getitem__,source)

def test_historical_panzoom_v2_exact_package_still_valid(tmp_path):
    import pytest
    entry=create(tmp_path/'fixture')['2d'];d=Path(entry['assembled']);api=form.contract_api()
    history=next(v for v in api['framework_supports']() if v['frameworkSha256'].startswith('591eb118'))['frameworkSha256']
    contents=interface.content_files(d,assembled=True)
    for name in ('form-content-layer.js','palette-rules.js','panzoom-2d.js'):
        contents['assets/'+name]=(ROOT/'tests/fixtures/motion-v2-pre-square'/name).read_bytes()
    contents['scene.js']=(ROOT/'tests/fixtures/motion-v2-pre-square/picture-form-v2.js').read_bytes()
    decl=api['declaration'](contents['assets/content-slots.json'],form.V2,history)
    contents['assets/form-declaration.json']=interface.encoded(decl)+b'\n'
    source=local.read(d.parents[1]/'input.json')
    api['validate'](decl,entry['presentation'],contents.__getitem__,source)
    for name in ('scene.js','assets/form-content-layer.js','assets/palette-rules.js','assets/panzoom-2d.js'):
        mixed=dict(contents);mixed[name]=(d/name).read_bytes()
        with pytest.raises(ValueError,match='FRAMEWORK_CHANGED'):
            api['validate'](decl,entry['presentation'],mixed.__getitem__,source)


def test_historical_square_079_package_remains_valid(tmp_path):
    import pytest
    entry=create(tmp_path/'fixture')['2d'];d=Path(entry['assembled']);api=form.contract_api()
    history=next(v for v in api['framework_supports']() if v['frameworkSha256'].startswith('04acab0c'))['frameworkSha256']
    contents=interface.content_files(d,assembled=True)
    contents['assets/form-content-layer.js']=contents['assets/form-content-layer.js'].replace(b'height*.87',b'height*.79')
    decl=api['declaration'](contents['assets/content-slots.json'],form.V2,history)
    contents['assets/form-declaration.json']=interface.encoded(decl)+b'\n'
    source=local.read(d.parents[1]/'input.json')
    api['validate'](decl,entry['presentation'],contents.__getitem__,source)
    contents['assets/form-content-layer.js']=(d/'assets/form-content-layer.js').read_bytes()
    with pytest.raises(ValueError,match='FRAMEWORK_CHANGED'):
        api['validate'](decl,entry['presentation'],contents.__getitem__,source)
