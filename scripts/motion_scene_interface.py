#!/usr/bin/env python3
"""Assemble scene-only inputs into the existing pinned J28 adapter. No network."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import posixpath
import re
import runpy
import shutil
import sys
import zipfile

ASSEMBLY = 'motion-scene-interface/v1'
ADAPTER = 'j28-standard-v1'
# Populated from the reviewed existing runtime/shell/vendor bytes, never from input.
FROZEN_SHA256 = {'index.html': '5c9290d166cf071c53a898973dc6406e1bb7d5c7fceb943bd51e39afc6445b6f', 'entry.js': '6183f4834c07fa67baee763f73eacc3d10cd014a0e2f314d70f070a98338532d', 'scene.css': 'bdfb3d2c0d69ca61093a34258130441ea1a997ed85b885c4efa55709ac1ba5a4', 'runtime.js': '1fe0659a478143b9ad9f810aa74d7df86afb27974042160eb0a2a2db4165ad59', 'vendor/three.module.min.js': 'e2b5ee6bccd38fd6d8a2428546b83c5f2426d84b152ef82be8055556e3b40eb6', 'vendor/three.core.min.js': '61ba0df005b05991361d040d8ff670e1aadfd0ce7aeebd1fdb0725957a8957de', 'presentation-validator.py': '79c04c1b5bc7989f3c374c9c75697e4b1caaaa473511b239102f5af09de32ccf', 'vendor/THREE-LICENSE.txt': '20157176e64e779f72cbf15db678fcd1f3471df94bdc4f44e2aaf8f6eb9997db'}
EXTENSIONS = {'.js','.css','.json','.svg','.png','.jpg','.jpeg','.webp','.gif','.woff','.woff2','.txt'}
MAX_FILE, MAX_TOTAL, MAX_FILES = 10*1024*1024, 50*1024*1024, 490

class InterfaceError(ValueError):
    def __init__(self, code):
        self.scene_interface_code = code
        super().__init__(code)

def need(test, code):
    if not test: raise InterfaceError(code)

def digest(raw): return hashlib.sha256(raw).hexdigest()
def encoded(value): return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
def strict(raw):
    def pairs(items):
        result={}
        for k,v in items:
            need(k not in result,'SCENE_DUPLICATE_JSON_KEY');result[k]=v
        return result
    try:return json.loads(raw,object_pairs_hook=pairs,parse_constant=lambda _: (_ for _ in ()).throw(InterfaceError('SCENE_NONFINITE_JSON')))
    except (UnicodeError,json.JSONDecodeError):raise InterfaceError('SCENE_INVALID_JSON') from None

def regular(path):
    path=Path(path)
    need(not any(p.is_symlink() for p in [path,*path.parents]),'SCENE_SYMLINK')
    need(path.is_file() and path.stat().st_size<=MAX_FILE,'SCENE_FILE_INVALID_OR_TOO_LARGE')
    raw=path.read_bytes();need(len(raw)<=MAX_FILE,'SCENE_FILE_INVALID_OR_TOO_LARGE');return raw

def resources():
    here=Path(__file__).resolve().parent
    portable=here/'framework'
    if portable.is_dir():return {name:portable/name for name in FROZEN_SHA256}
    root=here.parent;template=root/'.agents/skills/component-motion/assets/j28-template'
    return {name:(template/'THREE-LICENSE.txt' if name=='vendor/THREE-LICENSE.txt' else root/'web/public/component-motion'/name if name.startswith('vendor/') else root/'server/app/services/motion_presentation.py' if name=='presentation-validator.py' else template/name) for name in FROZEN_SHA256}

def frozen_bytes():
    result={}
    for name,path in resources().items():
        raw=regular(path);need(digest(raw)==FROZEN_SHA256[name],'SCENE_FRAMEWORK_FINGERPRINT_MISMATCH');result[name]=raw
    return result

def content_files(directory, assembled=False):
    directory=Path(directory)
    need(directory.is_dir() and not any(p.is_symlink() for p in [directory,*directory.parents]),'SCENE_INPUT_DIRECTORY')
    contents={};total=0
    for path in sorted(directory.rglob('*')):
        need(not path.is_symlink(),'SCENE_SYMLINK')
        if path.is_dir():continue
        name=path.relative_to(directory).as_posix()
        need(bool(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/-]{0,239}',name)) and all(p not in ('','.','..') for p in name.split('/')),'SCENE_ASSET_PATH')
        if not assembled:
            need(name in ('scene.js','presentation.json') or name.startswith('assets/'),'SCENE_INPUT_EDITABLE_FILES_ONLY')
            need(path.suffix.lower() in EXTENSIONS,'SCENE_UNSUPPORTED_ASSET_TYPE')
        raw=regular(path);total+=len(raw)
        need(total<=MAX_TOTAL and len(contents)<(500 if assembled else MAX_FILES),'SCENE_INPUT_LIMIT')
        need(name.casefold() not in {p.casefold() for p in contents},'SCENE_CASE_COLLISION')
        contents[name]=raw
    need('scene.js' in contents and 'presentation.json' in contents,'SCENE_REQUIRED_INPUT_MISSING')
    return contents

def presentation_value(raw, source, frozen):
    value=strict(raw);expected=source.get('binding') if isinstance(source,dict) else None
    need(isinstance(value,dict) and isinstance(expected,dict),'SCENE_FROZEN_SOURCE_REQUIRED')
    binding=value.get('binding') or expected
    need(isinstance(binding,dict) and binding.get('analysisId')==expected.get('analysisId') and binding.get('articleSha256')==expected.get('articleSha256'),'SCENE_SOURCE_BINDING_MISMATCH')
    components=binding.get('components')
    need(isinstance(components,list) and components and all(c in expected.get('components',[]) for c in components),'SCENE_COMPONENT_BINDING_MISMATCH')
    need(len({c.get('componentId') for c in components if isinstance(c,dict)})==len(components),'SCENE_COMPONENT_BINDING_MISMATCH')
    value={**value,'binding':binding}
    module=resources()['presentation-validator.py']
    # Pure, pinned validation module; importing it does not initialize an app/DB.
    try:return runpy.run_path(str(module))['validate'](value,binding)
    except (ValueError,TypeError,KeyError):raise InterfaceError('SCENE_PRESENTATION_INVALID') from None

def config_bytes(presentation):
    values={'adapter':ADAPTER,'steps':[{k:s[k] for k in ('start','boundaryEnd','motionEnd','timeSource')} for s in presentation['steps']],'capabilities':presentation['capabilities']}
    return ("(function(){const p=new URLSearchParams(location.search),h=new URLSearchParams(location.hash.slice(1));const portrait=(p.get('layout')||h.get('cmLayout'))==='portrait';window.cmJ28Config="+encoded(values).decode()+";Object.assign(window.cmJ28Config,{width:portrait?720:1120,height:portrait?1120:720});})();\n").encode()

def file_records(contents):
    return {n:{'bytes':len(raw),'sha256':digest(raw)} for n,raw in sorted(contents.items())}

def check_literal_references(contents):
    # Check ordinary literal dependencies. Constructed/obfuscated requests remain
    # subject to the existing package-only CSP and real-host QA, not this parser.
    patterns = [r'''\b(?:import|export)\s*(?:[^;\n]*?\bfrom\s*)?["']([^"']+)["']''',
                r'''\bimport\s*\(\s*["']([^"']+)["']''',
                r'''\bnew\s+URL\(\s*["']([^"']+)["']''',
                r'''url\(\s*["']?([^\s"')]+)''']
    for name,raw in contents.items():
        if Path(name).suffix not in ('.js','.css'):continue
        try:text=raw.decode('utf-8')
        except UnicodeError:raise InterfaceError('SCENE_INVALID_TEXT_ASSET') from None
        for pattern in patterns:
            for ref in re.findall(pattern,text):
                if ref.startswith('#'):continue
                need(not re.match(r'^[A-Za-z][A-Za-z0-9+.-]*:',ref) and not ref.startswith('/'),'SCENE_EXTERNAL_REFERENCE')
                need(ref.startswith('.'),'SCENE_BARE_IMPORT_OR_URL')
                path=posixpath.normpath(posixpath.join(posixpath.dirname(name),ref.split('?')[0].split('#')[0]))
                need(path!='..' and not path.startswith('../'),'SCENE_REFERENCE_OUTSIDE_PACKAGE')
                need(path in contents or ref.endswith('/') and any(n.startswith(path+'/') for n in contents),'SCENE_REFERENCED_ASSET_MISSING')

def public_bytes(contents, frozen, *, verify=False):
    public={n:raw for n,raw in frozen.items() if n!='presentation-validator.py'}
    declaration=strict(contents['assets/form-declaration.json']) if 'assets/form-declaration.json' in contents else {}
    if declaration.get('framework') == 'motion-picture-form/v2':
        here=Path(__file__).resolve().parent
        portable=here/'framework'
        service=portable/'motion_content_form.py' if portable.is_dir() else here.parent/'server/app/services/motion_content_form.py'
        api=runpy.run_path(str(service))
        contract=api['contract'](declaration['framework'],declaration.get('frameworkSha256'))
        path=portable/'picture-runtime-v2.js' if portable.is_dir() else here.parent/'web/public/component-motion/runtime/picture-runtime-v2.js'
        raw=contents.get('runtime.js',b'') if verify else regular(path)
        need(digest(raw)==contract['files']['runtime.js'],'SCENE_FROZEN_OUTPUT_CHANGED')
        public['runtime.js']=raw
    return public

def assemble_scene(scene_dir, output_dir, source):
    output=Path(output_dir)
    scene=Path(scene_dir).resolve()
    resolved_output=output.resolve()
    need(scene!=resolved_output and scene not in resolved_output.parents and resolved_output not in scene.parents,'SCENE_INPUT_OUTPUT_OVERLAP')
    need(not output.exists() and not output.is_symlink(),'SCENE_OUTPUT_ALREADY_EXISTS')
    need(not any(p.is_symlink() for p in output.parents),'SCENE_SYMLINK')
    incoming=content_files(scene_dir);frozen=frozen_bytes()
    presentation=presentation_value(incoming['presentation.json'],source,frozen)
    incoming['presentation.json']=encoded(presentation)+b'\n'
    public=public_bytes(incoming,frozen)
    contents={**incoming,**public,'runtime-config.js':config_bytes(presentation)}
    check_literal_references(contents)
    lock={'schema':ASSEMBLY,'adapterVersion':ADAPTER,'frozen':file_records(public),'content':file_records(incoming),'configSha256':digest(contents['runtime-config.js'])}
    contents['interface-lock.json']=encoded(lock)+b'\n'
    output.parent.mkdir(parents=True,exist_ok=True)
    output.mkdir(mode=0o755)
    try:
        for name,raw in contents.items():
            target=output/name;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(raw);target.chmod(0o444)
        verify_assembled(output,presentation['binding'])
    except BaseException:
        shutil.rmtree(output);raise
    return {'status':'assembled','assembly':ASSEMBLY,'adapterVersion':ADAPTER,'files':len(contents),'bytes':sum(map(len,contents.values())),'presentationSha256':digest(contents['presentation.json']),'interfaceLockSha256':digest(contents['interface-lock.json'])}

def verify_assembled(directory, expected_binding=None):
    contents=content_files(directory,assembled=True);frozen=frozen_bytes()
    need('interface-lock.json' in contents,'SCENE_INTERFACE_LOCK_REQUIRED')
    lock=strict(contents['interface-lock.json'])
    need(isinstance(lock,dict) and lock.get('schema')==ASSEMBLY and lock.get('adapterVersion')==ADAPTER,'SCENE_INTERFACE_LOCK_INVALID')
    public=public_bytes(contents,frozen,verify=True)
    for name,raw in public.items():need(contents.get(name)==raw,'SCENE_FROZEN_OUTPUT_CHANGED')
    need(lock.get('frozen')==file_records(public),'SCENE_INTERFACE_LOCK_INVALID')
    editable={n:raw for n,raw in contents.items() if n in ('scene.js','presentation.json') or n.startswith('assets/')}
    need(set(contents)==set(public)|set(editable)|{'runtime-config.js','interface-lock.json'},'SCENE_UNDECLARED_OUTPUT')
    need(lock.get('content')==file_records(editable),'SCENE_CONTENT_CHANGED_REASSEMBLE')
    value=strict(contents['presentation.json'])
    binding=expected_binding if expected_binding is not None else value.get('binding')
    presentation=presentation_value(contents['presentation.json'],{'binding':binding},frozen)
    wanted=config_bytes(presentation)
    need(contents.get('runtime-config.js')==wanted and lock.get('configSha256')==digest(wanted),'SCENE_GENERATED_CONFIG_CHANGED')
    check_literal_references(contents)
    return {'status':'verified','assembly':ASSEMBLY,'adapterVersion':ADAPTER,'presentationSha256':digest(contents['presentation.json']),'interfaceLockSha256':digest(contents['interface-lock.json'])}

def export_kit(destination, example_dir, baseline):
    """One portable tool + pinned resources + scene-only example, not another player."""
    output=Path(destination);need(not output.exists(),'SCENE_KIT_ALREADY_EXISTS')
    frozen=frozen_bytes();example=content_files(example_dir)
    source={'binding':strict(example['presentation.json'])['binding']}
    readme=f'''# 只填动画场景的接入包

基线 {baseline}；装配工具 {ASSEMBLY}；复用现有适配器 {ADAPTER}。
只编辑 INPUT/scene.js、INPUT/presentation.json、INPUT/assets/**。
framework目录是固定公共实现，不是要制作方维护的模板。

可直接离线运行（不领取任务、不上传）：
python3 assemble.py assemble --source-file example-source.json --scene-dir INPUT --output-dir assembled
python3 assemble.py verify assembled

正式接入：先使用项目已分配的制作身份和既有任务，沿motion_deliver.py prepare
取得STATE/state.json和冻结的STATE/input.json；空队列204不能凭空制作/换任务。
然后运行：
python3 scripts/motion_deliver.py assemble --state-dir STATE --scene-dir INPUT --output-dir OUTPUT
在当前网站宿主检查OUTPUT，用实际OUTPUT文件清单生成既有QA，再沿原deliver：
python3 scripts/motion_deliver.py --base-url ORIGIN --token-file TOKEN --state-dir STATE --video-id VIDEO deliver --production-stopped --assets-dir OUTPUT --qa-file QA --title TITLE --scope SCOPE --producer-name AGENT --producer-version j28-standard-v1+scene-interface-v1

时间/能力只填presentation.json，运行配置由工具生成。OUTPUT不可编辑；修改画面后
改INPUT并重装配到新OUTPUT、重新QA。已封存attempt不允许重装配，不自动新建任务。
本包只接现有网站按钮/文字布局，不含另一个独立播放器。assembled/index.html
须经现有网站隔离wrapper和宿主打开，直接双击不会出现自制按钮。

SCENE_PREPARE_REQUIRED：先完成原prepare且确已领取任务。
SCENE_SOURCE_SHA_MISMATCH：冻结输入被改，保留状态核查，不换ID重做。
SCENE_FROZEN_OUTPUT_CHANGED/SCENE_FRAMEWORK_FINGERPRINT_MISMATCH：公共件被改或版本不符，取同版包。
SCENE_GENERATED_CONFIG_CHANGED：不要手填config，改presentation后重新装配。
SCENE_INPUT_EDITABLE_FILES_ONLY/SCENE_INPUT_OUTPUT_OVERLAP：只交允许输入，输出放独立新目录。
SCENE_EXTERNAL_REFERENCE/SCENE_REFERENCED_ASSET_MISSING：补齐本包资源，沿既有CSP，不放宽联网。

强校验层：本地装配与deliver客户端会校验固定指纹、生成配置、冻结状态和QA。
服务器沿现有motion-package/v1校验文件SHA、来源、QA、租约、权限、CSP；它不因
本次客户端增强就自动拥有公共运行件指纹白名单。最终仍需真实网站宿主验收。
本次包未上线；示例沿用258原画面，只用于接口接线，不是新生产任务/发布授权。
'''
    files={'assemble.py':regular(Path(__file__)),'README.md':readme.encode(),'example-source.json':encoded(source)+b'\n'}
    files.update({'framework/'+name:raw for name,raw in frozen.items()})
    files.update({'INPUT/'+name:raw for name,raw in example.items()})
    output.parent.mkdir(parents=True,exist_ok=True)
    with zipfile.ZipFile(output,'w',zipfile.ZIP_DEFLATED) as archive:
        for name,raw in sorted(files.items()):
            info=zipfile.ZipInfo(name,(2026,1,1,0,0,0));info.compress_type=zipfile.ZIP_DEFLATED;info.external_attr=0o100444<<16
            archive.writestr(info,raw)
    return {'status':'exported','bytes':output.stat().st_size,'sha256':digest(output.read_bytes()),'assembly':ASSEMBLY,'adapterVersion':ADAPTER}

def main():
    parser=argparse.ArgumentParser(description='只提交scene.js、presentation.json和assets；自动复用现有J28运行接口，不联网。')
    commands=parser.add_subparsers(dest='command',required=True)
    assemble=commands.add_parser('assemble');assemble.add_argument('--source-file',type=Path,required=True);assemble.add_argument('--scene-dir',type=Path,required=True);assemble.add_argument('--output-dir',type=Path,required=True)
    verify=commands.add_parser('verify');verify.add_argument('directory',type=Path)
    kit=commands.add_parser('kit');kit.add_argument('--output-file',type=Path,required=True);kit.add_argument('--example-dir',type=Path,required=True);kit.add_argument('--baseline',required=True)
    args=parser.parse_args()
    try:
        result=assemble_scene(args.scene_dir,args.output_dir,strict(regular(args.source_file))) if args.command=='assemble' else verify_assembled(args.directory) if args.command=='verify' else export_kit(args.output_file,args.example_dir,args.baseline)
        print(json.dumps(result,ensure_ascii=False))
    except InterfaceError as exc:
        print('scene interface stopped: '+exc.scene_interface_code,file=sys.stderr);raise SystemExit(1)

if __name__=='__main__':main()
