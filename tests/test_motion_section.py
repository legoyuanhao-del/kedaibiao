from pathlib import Path
import sys,json,hashlib
import pytest
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'tests'),str(ROOT/'scripts')]
from motion_v2_fixture import create,form,local,interface

def assert_kit_documents(directory, kind):
    from export_motion_migration_kit import RULE_FILES
    import re
    directory=Path(directory)
    assert set(p.name for p in directory.iterdir())=={'request','reference-readonly','README.md','kit-manifest.json',*RULE_FILES}
    manifest=local.read(directory/'kit-manifest.json')
    assert manifest['migrationClass']==kind
    assert f'{kind} 类' in (directory/'README.md').read_text()
    for name in RULE_FILES:
        assert (directory/name).read_bytes()==(ROOT/'docs/motion-agent'/name).read_bytes()
    for name in ('README.md',*RULE_FILES):
        for link in re.findall(r'\]\(([^)]+)\)',(directory/name).read_text()):
            assert (directory/link).is_file(),(name,link)
    for name,record in manifest['files'].items():
        raw=(directory/name).read_bytes()
        assert record=={'bytes':len(raw),'sha256':interface.digest(raw)}

def test_source_section_and_readonly_migration_kit(tmp_path):
    from export_motion_migration_kit import export
    create(tmp_path/'fixtures')
    base=tmp_path/'fixtures/2d';source=local.read(base/'state/input.json')
    article='# 起点\n\n输入经过核验后成为正式输出。\n\n## **核验与完成**\n只有完成核验，才显示完成状态。\n\n```md\n## 假标题\n```\n'
    source['analysis']['content_markdown']=article;source['binding']['articleSha256']=hashlib.sha256(article.encode()).hexdigest()
    form.save(tmp_path/'input.json',source)
    content=local.read(base/'maker/content-form.json');content['sourceSha256']=interface.digest((tmp_path/'input.json').read_bytes())
    content['steps'][0]['sourceSection']='核验与完成';form.save(tmp_path/'content.json',content)
    p,slots,_=form.compile_form(tmp_path/'input.json',tmp_path/'content.json');assert slots['steps'][0]['sourceSection']=='核验与完成'
    form.compile_input(tmp_path/'input.json',tmp_path/'content.json',base/'maker/scene.js',tmp_path/'compiled',tmp_path/'assembled')
    api=form.contract_api();assembled=tmp_path/'assembled'
    api['validate'](local.read(assembled/'assets/form-declaration.json'),p,lambda n:(assembled/n).read_bytes(),source)
    for invalid in ('不存在','假标题','字'*61,'核验与完成\n'):
        content['steps'][0]['sourceSection']=invalid;form.save(tmp_path/'bad.json',content)
        with pytest.raises(interface.InterfaceError):form.compile_form(tmp_path/'input.json',tmp_path/'bad.json')
    # Server checks frozen heading too, even if an attacker re-hashes generated slot declarations.
    slots['steps'][0]['sourceSection']='伪造出处';raw=api['encoded'](slots);decl=api['declaration'](raw)
    overrides={'assets/content-slots.json':raw,'assets/content-slots.js':b'export default '+raw+b';\n','assets/form-declaration.json':api['encoded'](decl)}
    with pytest.raises(ValueError,match='SECTION_NOT_FROZEN_SOURCE'):
        api['validate'](decl,p,lambda n:overrides[n] if n in overrides else (assembled/n).read_bytes(),source)
    request=base/'request';before={p:interface.digest(p.read_bytes()) for p in request.rglob('*') if p.is_file()}
    # Real pinned v1 reference, while the new request remains v2.
    legacy=local.read(base/'maker/content-form.json')
    legacy.update(framework=form.V1,theme='旧版参考')
    for step in legacy['steps']:step.pop('sourceSection',None)
    form.save(tmp_path/'legacy-form.json',legacy)
    legacy_maker=tmp_path/'legacy-maker';legacy_maker.mkdir()
    (legacy_maker/'scene.js').write_text('export default {prepareFrame(){},resize(){}};')
    form.compile_input(request/'source.json',tmp_path/'legacy-form.json',legacy_maker/'scene.js',tmp_path/'legacy-input',tmp_path/'legacy-assembled')
    reference=tmp_path/'legacy-assembled'
    reference_before={p.relative_to(reference):p.read_bytes() for p in reference.rglob('*') if p.is_file()}
    result=export('BV1MKbY6JECF_p1',tmp_path/'kit',request_dir=request,reference_dir=reference)
    assert result['hasLegalTask'] and result['migrationClass']=='A'
    assert_kit_documents(tmp_path/'kit','A')
    for name,raw in reference_before.items():
        assert (reference/name).read_bytes()==raw==(tmp_path/'kit/reference-readonly'/name).read_bytes()
        assert (tmp_path/'kit/reference-readonly'/name).stat().st_mode & 0o222 == 0
    assert {p:interface.digest(p.read_bytes()) for p in before}==before
    assert json.loads((tmp_path/'kit/request/job.json').read_bytes())==local.read(request/'job.json')
    for name in ('bad_p1','BV1MKbY6JECF','BV1MKbY6JECF_p2'):
        with pytest.raises(ValueError):export(name,tmp_path/'rejected',request_dir=request,reference_dir=assembled)
    assert not (tmp_path/'rejected').exists()
    with pytest.raises(ValueError):export('BV1MKbY6JECF_p1',tmp_path/'kit',request_dir=request,reference_dir=assembled)
    assert api['source_sections']('    假代码标题\n---\n\n- 列表项\n---\n')==[]
    assert api['source_sections']('标题\n===\n\n## [显示标题](https://example.invalid)\n')==['标题','显示标题']

def test_legacy_rules_and_fail_closed_documents(tmp_path, monkeypatch):
    import subprocess
    import export_motion_migration_kit as kit
    create(tmp_path/'fixtures');base=tmp_path/'fixtures/2d'
    reference=tmp_path/'legacy';reference.mkdir();(reference/'scene.js').write_text('// old scene, reference only')
    (reference/'data.js').write_text('const original = "保留原案";')
    result=kit.export('BV1MKbY6JECF_p1',tmp_path/'kit',request_dir=base/'request',reference_dir=reference)
    assert result['migrationClass']=='B';assert_kit_documents(tmp_path/'kit','B')
    assert (tmp_path/'kit/reference-readonly/data.js').read_bytes()==(reference/'data.js').read_bytes()
    cli=subprocess.run([sys.executable,str(ROOT/'scripts/export_motion_migration_kit.py'),
        '--video','BV1MKbY6JECF_p1','--request-dir',str(base/'request'),
        '--reference-dir',str(reference),'--output-dir',str(tmp_path/'cli-kit')],
        cwd=ROOT,text=True,capture_output=True,timeout=30)
    assert cli.returncode==0,cli.stderr
    assert json.loads(cli.stdout)['migrationClass']=='B'
    assert_kit_documents(tmp_path/'cli-kit','B')
    # A renamed arbitrary BV cannot make a v2 or unknown declaration into an old work.
    with pytest.raises(ValueError,match='not v1'):
        kit.export('BV1MKbY6JECF_p1',tmp_path/'v2-rejected',request_dir=base/'request',reference_dir=base/'state/accepted/assembled')
    assert not (tmp_path/'v2-rejected').exists()
    (reference/'assets').mkdir()
    for declaration in ({'schema':form.SCHEMA,'framework':'unknown'},[],{'schema':'unknown','framework':form.V1}):
        form.save(reference/'assets/form-declaration.json',declaration)
        with pytest.raises(ValueError,match='not v1'):
            kit.export('BV1MKbY6JECF_p1',tmp_path/'unknown',request_dir=base/'request',reference_dir=reference)
        assert not (tmp_path/'unknown').exists()
    (reference/'assets/form-declaration.json').unlink()
    fake_root=tmp_path/'docs-unavailable';fake_root.mkdir();monkeypatch.setattr(kit,'ROOT',fake_root)
    with pytest.raises(ValueError,match='regular file required'):
        kit.export('BV1MKbY6JECF_p1',tmp_path/'missing-docs',request_dir=base/'request',reference_dir=reference)
    assert not (tmp_path/'missing-docs').exists()

def test_snapshot_kit_does_not_write_db(tmp_path):
    import os,subprocess
    env={**os.environ,'BLIH_DATA_DIR':str(tmp_path/'fixture/data'),'PYTHONPATH':str(ROOT/'server')+os.pathsep+str(ROOT/'scripts')+os.pathsep+str(ROOT/'tests'),'PYTHONDONTWRITEBYTECODE':'1'}
    code=r'''
from pathlib import Path
import os,hashlib,json,sqlite3
from plugin_motion_fixture import create,BV
root=Path(os.environ['BLIH_DATA_DIR']).parent
create(root)
from export_motion_migration_kit import export
source=root/'data/app.db'
# Produce a closed, standalone synthetic snapshot before testing immutable export.
with sqlite3.connect(source) as db:
    target=sqlite3.connect(root/'frozen.db');db.backup(target);target.close()
source=root/'frozen.db';before=source.read_bytes()
from test_motion_section import assert_kit_documents
result=export(BV+'_p3',root/'kit',snapshot=source,data_root=root/'data')
assert source.read_bytes()==before
assert not source.with_name('frozen.db-wal').exists() and not source.with_name('frozen.db-shm').exists()
assert result['hasLegalTask'] is False
assert not (root/'kit/request/job.json').exists()
assert json.loads((root/'kit/request/SNAPSHOT_ONLY.json').read_bytes())['publishable'] is False
assert json.loads((root/'kit/request/source.json').read_bytes())['video']['page_number']==3
assert result['referenceFiles']>10
assert result['migrationClass']=='A';assert_kit_documents(root/'kit','A')
assert 'SNAPSHOT_ONLY' in (root/'kit/README.md').read_text()
# No dynamic artifact for P4: real fallback path to a static reference.
static=root/'data/motion/static/articles/4';static.mkdir(parents=True)
(static/'scene.js').write_text('// old static scene')
result=export(BV+'_p4',root/'kit-b',snapshot=source,data_root=root/'data')
assert result['migrationClass']=='B';assert_kit_documents(root/'kit-b','B')
assert not result['hasLegalTask'] and not (root/'kit-b/request/job.json').exists()
assert source.read_bytes()==before
print('snapshot BV+P/source projection/reference SHA/no DB or WAL writes: PASS')
'''
    r=subprocess.run([sys.executable,'-B','-c',code],env=env,cwd=ROOT,text=True,capture_output=True,timeout=60)
    assert r.returncode==0,r.stdout+r.stderr
