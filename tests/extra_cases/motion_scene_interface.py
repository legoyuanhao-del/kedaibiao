"""自动装配接口的输入边界、冻结件、防陈旧配置及确定性测试。"""
from __future__ import annotations
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import subprocess

ROOT=Path(__file__).resolve().parents[2]
REPORT=Path(os.environ['BILIUP_TEST_REPORT_DIR'])
REPORT.mkdir(parents=True,exist_ok=True)
sys.path.insert(0,str(ROOT/'scripts'))
import motion_scene_interface as interface
from unittest.mock import patch
import motion_deliver as cli
from motion_scene_interface import assemble_scene,verify_assembled,ASSEMBLY
checks=[]
errors={}
def check(label,condition):
    assert condition,label
    checks.append(label)
def denied(label,operation):
    try:operation()
    except (ValueError,RuntimeError,OSError) as exc:
        check(label+'明确拒绝',str(exc).startswith('SCENE_'))
        errors[label]=str(exc)
        return
    raise AssertionError(label+'未拒绝')
def tree(directory):
    return {p.relative_to(directory).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in directory.rglob('*') if p.is_file()}
def change_file(path,content,operation):
    raw=path.read_bytes()
    mode=path.stat().st_mode & 0o777
    path.chmod(0o600)
    try:
        path.write_bytes(content)
        operation()
    finally:
        path.write_bytes(raw)
        path.chmod(mode)

with tempfile.TemporaryDirectory(prefix='assembly-',dir=REPORT) as temporary:
    base=Path(temporary)
    maker=base/'maker';maker.mkdir()
    # 小型合成场景仅验证装配机械边界；实际258另有真实交付测试。
    (maker/'scene.js').write_text('export default { prepareFrame(t,s){}, resize(w,h){}, rotate(x,y){}, zoom(f){}, reset(){}, setTheme(v){}, setAccent(v){} };\n')
    (maker/'assets').mkdir();(maker/'assets/note.txt').write_text('isolated asset')
    sys.path.insert(0,str(ROOT/'tests/unit_cases'))
    from motion_fixture import presentation as make_presentation
    presentation=make_presentation({'analysisId':1,'articleSha256':'a'*64,'components':[{'componentId':'test','sha256':'b'*64}]})
    source={'binding':copy.deepcopy(presentation['binding'])}
    (maker/'presentation.json').write_text(json.dumps(presentation,ensure_ascii=False))
    output=base/'sealed'
    result=assemble_scene(maker,output,source)
    verify_assembled(output,presentation['binding'])
    check('有效制作输入可装配并复核',bool(result))
    second=base/'deterministic'
    assemble_scene(maker,second,source)
    check('相同输入重复装配逐字节确定',tree(output)==tree(second))
    empty=base/'empty';empty.mkdir()
    denied('空output也不得覆盖',lambda:assemble_scene(maker,empty,source))
    denied('输入输出同目录',lambda:assemble_scene(maker,maker,source))
    denied('输出在输入目录内',lambda:assemble_scene(maker,maker/'nested-output',source))
    denied('输入在输出目录内',lambda:assemble_scene(maker,base,source))
    denied('非空output不覆盖',lambda:assemble_scene(maker,output,source))
    for name in ('runtime.js','index.html','config.js','runtime-config.js','entry.js','scene.css','vendor/three.module.min.js'):
        path=maker/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_text('forbidden override')
        denied('制作输入不得带'+name,lambda:assemble_scene(maker,base/('rejected-'+name.replace('/','-')),source))
        path.unlink()
        if name.startswith('vendor/'):path.parent.rmdir()
    scene=maker/'scene.js';original_scene=scene.read_bytes()
    for label,statement in [
        ('字面http外链',"import 'https://example.invalid/scene.js';"),
        ('绝对路径import',"import '/runtime.js';"),
        ('bare import',"import 'three';"),
        ('包外import',"import '../outside.js';"),
        ('缺失本地依赖',"import './assets/missing.js';"),
        ('动态字面外链',"import('https://example.invalid/a.js');"),
        ('newURL外链',"new URL('https://example.invalid/a.jpg',import.meta.url);"),
    ]:
        scene.write_bytes(statement.encode()+b'\n'+original_scene)
        denied(label,lambda:assemble_scene(maker,base/'bad-reference-output',source))
        check(label+'失败不留输出',not (base/'bad-reference-output').exists())
    scene.write_bytes(original_scene)
    css=maker/'assets/unsafe.css';css.write_text(".x{background:url('https://example.invalid/a.png')}")
    denied('CSS字面外链',lambda:assemble_scene(maker,base/'bad-css-output',source));css.unlink()
    helper=maker/'assets/helper.js';helper.write_text('export const value=1;')
    scene.write_bytes(b"import {value} from './assets/helper.js';\n"+original_scene)
    assemble_scene(maker,base/'closed-dependencies',source)
    check('包内闭合字面依赖通过',True)
    scene.write_bytes(original_scene);helper.unlink()
    # 外部软链与根场景软链不能被复制进可信输出。
    external=base/'external.txt';external.write_text('outside scene input')
    link=maker/'assets/escape.txt';link.symlink_to(external)
    denied('assets外部软链',lambda:assemble_scene(maker,base/'symlink-output',source));link.unlink()
    scene=maker/'scene.js';scene_bytes=scene.read_bytes();scene.unlink();scene.symlink_to(external)
    denied('scene软链',lambda:assemble_scene(maker,base/'scene-symlink-output',source));scene.unlink();scene.write_bytes(scene_bytes)
    link=maker/'assets/..escape.txt';link.symlink_to(external)
    denied('路径越界尝试软链',lambda:assemble_scene(maker,base/'traversal-output',source));link.unlink()
    bad_name=maker/'assets'/'bad\\..\\runtime.js';bad_name.write_text('unsafe name')
    denied('非规范越界路径名',lambda:assemble_scene(maker,base/'invalid-path-output',source));bad_name.unlink()
    # 固定件源文件的信任根来自代码硬编码，不接受制作目录或伪造锁自报指纹。
    original_resources=interface.resources()
    malicious=base/'malicious-framework.js';malicious.write_text('tampered framework')
    for name in interface.FROZEN_SHA256:
        spoof={**original_resources,name:malicious}
        with patch.object(interface,'resources',return_value=spoof):
            denied('冻结源指纹 '+name,lambda:assemble_scene(maker,base/'bad-framework-output',source))
    lock=output/'interface-lock.json'
    check('装配生成明确schema锁',json.loads(lock.read_bytes()).get('schema')==ASSEMBLY)
    records=[{'path':p.relative_to(output).as_posix(),'bytes':p.stat().st_size,'sha256':hashlib.sha256(p.read_bytes()).hexdigest()} for p in sorted(output.rglob('*')) if p.is_file()]
    qa=base/'qa.json';qa.write_text(json.dumps({'schema':'motion-qa/v1','passed':True,'articleSha256':presentation['binding']['articleSha256'],'filesSha256':cli.sha(cli.canonical(records)),'binding':presentation['binding']}))
    state={'claim':{'taskId':'11111111-1111-4111-8111-111111111111','inputSha256':'a'*64}}
    producer={'name':'isolated-contract-test','version':'j28-standard-v1+scene-interface-v1'}
    build=lambda supplied=state:cli.build_package(supplied,source,output,qa,'isolated','mechanical contract only',producer)
    check('有锁正常CLI封包成功',len(build())>0)
    denied('STATE旧指纹不得封包',lambda:build({**state,'sceneInterface':{'interfaceLockSha256':'0'*64}}))
    lock_bytes=lock.read_bytes();lock.unlink()
    denied('删除interface-lock',lambda:verify_assembled(output,presentation['binding']))
    denied('声称接口版本但删除锁CLI拒绝',build);lock.write_bytes(lock_bytes)
    sealed=tree(output)
    frozen_targets=[p for p in output.rglob('*') if p.is_file() and (p.name in ('index.html','entry.js','scene.css','j28-standard.js','runtime.js','three.module.min.js','three.core.min.js','THREE-LICENSE.txt'))]
    for path in frozen_targets:
        denied_operation=lambda:verify_assembled(output,presentation['binding'])
        change_file(path,path.read_bytes()+b'\n/* changed frozen bytes */',lambda:denied('冻结件改动 '+path.relative_to(output).as_posix(),denied_operation))
        old=path.read_bytes();path.unlink()
        try:denied('冻结件删除 '+path.relative_to(output).as_posix(),lambda:verify_assembled(output,presentation['binding']))
        finally:path.write_bytes(old);path.chmod(0o444)
    check('冻结件至少覆盖HTML/CSS/entry/runtime/vendor',len(frozen_targets)>=5)
    config_candidates=[p for p in output.rglob('*') if p.is_file() and 'config' in p.name and p.suffix in ('.json','.js')]
    check('自动生成独立运行配置',len(config_candidates)==1)
    config=config_candidates[0]
    change_file(config,config.read_bytes()+b'\n/* stale */',lambda:denied('陈旧runtime配置',lambda:verify_assembled(output,presentation['binding'])))
    check('攻击后原装配输出字节恢复',tree(output)==sealed)
    changed=copy.deepcopy(presentation)
    changed['steps'][0]['motionEnd']=changed['steps'][0]['start']+0.25
    changed['capabilities']={'inspect':False,'theme':True,'accent':True}
    (maker/'presentation.json').write_text(json.dumps(changed,ensure_ascii=False))
    changed_output=base/'changed'
    assemble_scene(maker,changed_output,source)
    verify_assembled(changed_output,changed['binding'])
    generated=changed_output/config.relative_to(output)
    check('改presentation自动改变运行配置',generated.read_bytes()!=config.read_bytes())
    node = "const fs=require('fs'),vm=require('vm'); const c={URLSearchParams,location:{search:'',hash:''},window:{}};vm.runInNewContext(fs.readFileSync(process.argv[1],'utf8'),c);process.stdout.write(JSON.stringify(c.window.cmJ28Config));"
    derived=json.loads(subprocess.check_output(['node','-e',node,str(generated)],text=True))
    check('生成时间与presentation单一来源一致',derived['steps']==[{k:s[k] for k in ('start','boundaryEnd','motionEnd','timeSource')} for s in changed['steps']])
    check('生成能力与presentation单一来源一致',derived['capabilities']==changed['capabilities'])
    change_file(generated,config.read_bytes(),lambda:denied('新文字配旧配置拒绝',lambda:verify_assembled(changed_output,changed['binding'])))
    state_dir=base/'cli-state';state_dir.mkdir()
    raw=json.dumps({'video':{'id':258},'binding':presentation['binding']}).encode()
    (state_dir/'input.json').write_bytes(raw+b'\n')
    (state_dir/'state.json').write_text(json.dumps({'videoId':258,'claim':{'inputSha256':hashlib.sha256(raw).hexdigest()}}))
    command=[sys.executable,str(ROOT/'scripts/motion_deliver.py'),'assemble','--state-dir',str(state_dir),'--scene-dir',str(maker),'--output-dir',str(base/'bad-source-assembly')]
    rejected=subprocess.run(command,capture_output=True,text=True)
    check('真实CLI装配冻结inputSHA损坏拒绝',rejected.returncode!=0 and 'SCENE_SOURCE_SHA_MISMATCH' in rejected.stderr)
    check('源SHA失败不生成输出',not (base/'bad-source-assembly').exists())
    for label,state_value,has_input,code in [
        ('空STATE',{},True,'SCENE_PREPARE_REQUIRED'),
        ('空claim',{'videoId':258,'claim':{}},True,'SCENE_PREPARE_REQUIRED'),
        ('缺input',{'videoId':258,'claim':{'inputSha256':hashlib.sha256(raw).hexdigest()}},False,'SCENE_PREPARE_REQUIRED'),
        ('已封存STATE',{'videoId':258,'claim':{'inputSha256':hashlib.sha256(raw).hexdigest()},'packageSha256':'a'*64},True,'SCENE_ATTEMPT_ALREADY_SEALED'),
    ]:
        (state_dir/'state.json').write_text(json.dumps(state_value))
        if has_input:(state_dir/'input.json').write_bytes(raw)
        else:(state_dir/'input.json').unlink(missing_ok=True)
        rejected=subprocess.run(command,capture_output=True,text=True)
        check('真实CLI'+label+'准确拒绝',rejected.returncode!=0 and code in rejected.stderr)
        check(label+'失败不生成输出',not (base/'bad-source-assembly').exists())
    (state_dir/'state.json').write_bytes(b'')
    rejected=subprocess.run(command,capture_output=True,text=True)
    check('真实CLI空字节STATE准确拒绝',rejected.returncode!=0 and 'SCENE_PREPARE_REQUIRED' in rejected.stderr)
    check('空字节STATE失败不生成输出',not (base/'bad-source-assembly').exists())
    (state_dir/'state.json').unlink()
    rejected=subprocess.run(command,capture_output=True,text=True)
    check('真实CLI缺STATE准确拒绝',rejected.returncode!=0 and 'SCENE_PREPARE_REQUIRED' in rejected.stderr)
    result={'passed':len(checks),'checks':checks,'rejections':errors,'scope':'仅隔离小型合成场景装配/复核；不浏览器、不生产；实际示例另测'}
    (REPORT/'assembly-evidence.json').write_text(json.dumps(result,ensure_ascii=False,indent=2))
    print(json.dumps(result,ensure_ascii=False))
