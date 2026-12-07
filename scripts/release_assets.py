#!/usr/bin/env python3
"""准确代码/依赖档案：独立pinned restic快照，不混入每日业务备份，不删除原件。"""
from __future__ import annotations
import argparse
from contextlib import contextmanager
from types import SimpleNamespace
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import sys
import tempfile
from html.parser import HTMLParser
from urllib.parse import unquote,urlsplit
from restic_backup import Restic, repository_lock, BackupError
from shared_build import source_entries, tree_sha, dist_entries, BuildError

FORMAT='biliup-release-asset-v1'
ID=re.compile(r'[0-9a-f]{64}\Z')


@contextmanager
def locked_restic():
    # SSD2 latest可能由副本轮换更换；必须先取显式共用锁，再解析仓库路径。
    configured=os.environ.get('BILI_BACKUP_LOCK_FILE')
    if configured:
        holder=SimpleNamespace(lock_file=Path(configured).expanduser().absolute())
        with repository_lock(holder):
            yield Restic()
    else:
        restic=Restic()
        with repository_lock(restic):
            yield restic


def fail(message): raise BackupError(message)
def sha(path):
    h=hashlib.sha256()
    with path.open('rb') as stream:
        for part in iter(lambda:stream.read(1024*1024),b''):h.update(part)
    return h.hexdigest()
def canonical(value): return json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()
def fingerprint(entries):return hashlib.sha256(canonical(entries)).hexdigest()
def save(path,value):
    with path.open('x',encoding='utf-8') as stream:
        json.dump(value,stream,ensure_ascii=False,indent=2);stream.write('\n');stream.flush();os.fsync(stream.fileno())
def sync_dir(path):
    fd=os.open(path,os.O_RDONLY)
    try:os.fsync(fd)
    finally:os.close(fd)
def relative(text):
    if not isinstance(text,str) or not text or '\\' in text or '\0' in text:fail('非法相对路径')
    path=PurePosixPath(text)
    if path.is_absolute() or any(x in ('','.','..') for x in text.split('/')):fail(f'非法相对路径：{text}')
    return text


def scan(root,skip=()):
    """不跟随软链接，登记类型/权限/空目录/文件SHA/链接目标；mtime不作为恢复内容。"""
    if root.is_symlink() or not root.is_dir():fail(f'扫描根必须是实体目录：{root}')
    result=[]
    def walk(directory):
        for path in sorted(directory.iterdir(),key=lambda p:p.name):
            rel=path.relative_to(root).as_posix()
            if rel in skip:continue
            info=path.lstat();entry={'path':rel,'mode':stat.S_IMODE(info.st_mode)}
            if stat.S_ISLNK(info.st_mode):entry.update(type='symlink',target=os.readlink(path))
            elif stat.S_ISDIR(info.st_mode):entry.update(type='directory')
            elif stat.S_ISREG(info.st_mode):entry.update(type='file',bytes=info.st_size,sha256=sha(path))
            else:fail(f'不归档设备/socket/特殊文件：{rel}')
            result.append(entry)
            if entry['type']=='directory':walk(path)
    result.append({'path':'.','type':'directory','mode':stat.S_IMODE(root.stat().st_mode)})
    walk(root);return sorted(result,key=lambda e:e['path'])


def copy_tree(source,target,skip=()):
    expected=scan(source,skip)
    def ignore(directory,names):
        base=Path(directory)
        return [n for n in names if (base/n).relative_to(source).as_posix() in skip]
    shutil.copytree(source,target,symlinks=True,ignore=ignore,copy_function=shutil.copy2)
    restore_symlink_modes(target,expected)


def validate_entries(entries):
    if not isinstance(entries,list) or not entries:fail('空或非法档案清单')
    seen=set();types={e.get('path'):e.get('type') for e in entries if isinstance(e,dict)}
    for entry in entries:
        if not isinstance(entry,dict):fail('非法档案条目')
        name=entry.get('path')
        if name!='.':relative(name)
        if name in seen:fail('档案路径重复')
        seen.add(name)
        if entry.get('type') not in ('file','directory','symlink') or type(entry.get('mode')) is not int or not 0<=entry['mode']<=0o7777:fail('非法档案类型/权限')
        if entry['type']=='file' and (type(entry.get('bytes'))is not int or not ID.fullmatch(str(entry.get('sha256','')))):fail('非法文件SHA/大小')
        if entry['type']=='symlink' and not isinstance(entry.get('target'),str):fail('非法链接目标')
        # 禁止通过档案内软链接的子路径写出目标树。
        for parent in PurePosixPath(name).parents:
            if str(parent)=='.':continue
            if str(parent) in types and types[str(parent)]!='directory':fail('档案含非目录父节点')
    if '.' not in seen:fail('缺少根目录权限')


def set_symlink_mode(path,mode,expected_target):
    """只操作链接 inode；不创建链接、不重新指定 target，也绝不 chmod 目标实体。"""
    before=path.lstat()
    if not stat.S_ISLNK(before.st_mode) or os.readlink(path)!=expected_target:fail('链接类型或目标变化，拒绝调整权限')
    if stat.S_IMODE(before.st_mode)==mode:return
    try:
        if callable(getattr(os,'lchmod',None)):
            os.lchmod(path,mode)
        elif os.chmod in os.supports_follow_symlinks:
            os.chmod(path,mode,follow_symlinks=False)
        else:
            fail('平台不支持不跟随目标的链接权限还原，不能精确恢复')
    except (OSError,NotImplementedError) as error:
        fail(f'平台/文件系统不能精确还原链接自身权限：{path.name}：{error}')
    after=path.lstat()
    if (not stat.S_ISLNK(after.st_mode) or (before.st_dev,before.st_ino)!=(after.st_dev,after.st_ino)
            or os.readlink(path)!=expected_target or stat.S_IMODE(after.st_mode)!=mode):
        fail('链接 inode/目标/权限没有准确保持，拒绝完成')


def restore_symlink_modes(root,expected):
    """全树预检通过后，仅还原跨平台可表达的 link inode mode；最后仍全字段判等。"""
    validate_entries(expected)
    actual=scan(root)
    if len(actual)!=len(expected):fail('还原链接权限前发现路径集合不符')
    corrections=[]
    for found,wanted in zip(actual,expected):
        if found==wanted:continue
        if (found['type']=='symlink' and wanted['type']=='symlink'
                and dict(found,mode=wanted['mode'])==wanted):
            corrections.append(wanted)
        else:
            fail(f'还原链接权限前发现路径/类型/内容/链接目标/普通权限不符：{wanted["path"]}')
    # 先检查所有条目，再调整任何链接；不能边修边漏过后面的普通文件损坏。
    for entry in corrections:
        set_symlink_mode(root/entry['path'],entry['mode'],entry['target'])
    if scan(root)!=expected:fail('链接元数据还原后全字段严格校验失败')


class IndexParser(HTMLParser):
    def __init__(self):super().__init__();self.paths=[]
    def handle_starttag(self,tag,attrs):
        for key,value in attrs:
            if value and ((tag=='script' and key=='src') or (tag=='link' and key=='href')):
                kind=dict(attrs).get('rel','').lower()
                self.paths.append((value,tag=='script' or kind in ('stylesheet','modulepreload','preload')))


def verify_build_binding(release,allow_legacy=False):
    path=release/'web/dist/release-build.json'
    if not path.exists():
        if not allow_legacy:fail('缺少新构建清单；新发布不能降级为legacy原件观察')
        return {'kind':'legacy-observed','note':'显式历史原件保全；没有原构建环境证明，不伪造'}
    if path.is_symlink() or not path.is_file():fail('构建清单必须是档案内普通文件')
    build=json.loads(path.read_text())
    if not isinstance(build,dict) or build.get('format')!='biliup-release-build-v1':fail('未知构建清单格式')
    for key in ('asset_id','request_key','tree_sha','source_tree_sha256','dist_tree_sha256','build_environment_sha256'):
        if not ID.fullmatch(str(build.get(key,''))):fail(f'构建清单缺少合法身份：{key}')
    if tree_sha(source_entries(release/'web'))!=build['source_tree_sha256']:fail('构建完成后源码发生变化，拒绝混版代码恢复点')
    built_dist_entries=dist_entries(release/'web/dist')
    if tree_sha(built_dist_entries)!=build['dist_tree_sha256']:fail('构建完成后dist发生变化，拒绝沿用旧构建证明')
    for name in ('package.json','package-lock.json'):
        actual=release/'web'/name
        if build.get('packages',{}).get(name)!={'bytes':actual.stat().st_size,'sha256':sha(actual)}:fail('构建清单package/lock与源码不符')
    if not isinstance(build.get('toolchain'),dict) or not isinstance(build.get('installation_inputs'),dict):fail('构建清单缺少环境及安装输入身份')
    return {'kind':'managed-verified','source_tree_sha256':build['source_tree_sha256'],'dist_tree_sha256':build['dist_tree_sha256'],'asset_id':build['asset_id'],'request_key':build['request_key'],'build_environment_sha256':build['build_environment_sha256']}


def verify_dist(release,allow_legacy=False):
    web=release/'web';dist=web/'dist'
    if web.is_symlink() or not web.is_dir() or dist.is_symlink() or not dist.is_dir():fail('web和dist必须是档案树内实体目录')
    if (dist/'index.html').is_symlink():fail('dist入口不能是软链接')
    for entry in scan(dist):
        if entry['type']=='symlink':fail('dist资产必须实体自足，不接受软链接')
    if not (dist/'index.html').is_file():fail('代码恢复点缺少已构建web/dist/index.html')
    parser=IndexParser();parser.feed((dist/'index.html').read_text(encoding='utf-8'))
    checked=[]
    remote_optional=[]
    for value,required in parser.paths:
        url=urlsplit(value)
        if url.scheme or url.netloc:
            if required and url.scheme!='data':fail(f'dist运行必需资源依赖远端，不能称独立代码恢复包：{value}')
            if url.scheme!='data':remote_optional.append(value)
            continue
        if not url.path:continue
        path=PurePosixPath(unquote(url.path).lstrip('/')).as_posix()
        relative(path)
        target=dist/path
        if not target.is_file() or target.is_symlink() or not target.resolve().is_relative_to(dist.resolve()):fail(f'dist静态资源缺失或逃逸：{value}')
        checked.append(path)
    return {'index_sha256':sha(dist/'index.html'),'index_assets':sorted(checked),'optional_remote_links':sorted(remote_optional),'build_binding':verify_build_binding(release,allow_legacy)}


def validate_payload(payload,expected_hash=None):
    manifest_path=payload/'manifest.json'
    if manifest_path.is_symlink() or not manifest_path.is_file():fail('缺少档案manifest')
    if expected_hash and sha(manifest_path)!=expected_hash:fail('档案manifest与引用SHA不符')
    manifest=json.loads(manifest_path.read_text())
    if manifest.get('format')!=FORMAT:fail('不是代码/依赖档案格式')
    validate_entries(manifest.get('entries'))
    if scan(payload/'tree')!=manifest['entries'] or fingerprint(manifest['entries'])!=manifest.get('tree_sha256'):fail('档案路径/类型/权限/SHA/链接与manifest不符')
    if manifest['kind']=='code':verify_dist(payload/'tree',manifest.get('provenance')=='legacy-observed')
    elif manifest['kind']!='dependencies':fail('未知档案类别')
    return manifest


def restore_payload(restic,snapshot_id,target,expected_hash=None):
    if not ID.fullmatch(snapshot_id):fail('必须使用完整snapshot-id')
    nodes=restic.run(['ls','--json',snapshot_id])
    known={}
    for line in nodes.splitlines():
        node=json.loads(line)
        if node.get('struct_type')=='snapshot':continue
        path=node.get('path','')
        if not path.startswith('/payload/') and path!='/payload':fail('档案快照含范围外路径')
        relative(path[1:])
        if node.get('type') not in ('file','dir','symlink'):fail('档案含设备/特殊节点')
        if path in known:fail('快照路径重复')
        known[path]=node.get('type')
    for path in known:
        for parent in PurePosixPath(path).parents:
            if known.get(str(parent))=='symlink':fail('拒绝通过归档链接的子路径恢复')
    restic.run(['restore',snapshot_id,'--target',str(target)])
    payload=target/'payload';manifest_path=payload/'manifest.json'
    if manifest_path.is_symlink() or not manifest_path.is_file():fail('缺少档案manifest')
    if expected_hash and sha(manifest_path)!=expected_hash:fail('档案manifest与引用SHA不符')
    manifest=json.loads(manifest_path.read_text())
    if not isinstance(manifest,dict) or manifest.get('format')!=FORMAT:fail('不是代码/依赖档案格式')
    validate_entries(manifest.get('entries'))
    if fingerprint(manifest['entries'])!=manifest.get('tree_sha256'):fail('档案manifest树指纹不符')
    restore_symlink_modes(payload/'tree',manifest['entries'])
    return payload


def read_ref(path):
    if path.is_symlink() or not path.is_dir():fail('引用必须是实体目录')
    for name in ('archive.json','.complete.json'):
        if (path/name).is_symlink() or not (path/name).is_file():fail('引用文件必须是普通文件')
    ref=json.loads((path/'archive.json').read_text());marker=json.loads((path/'.complete.json').read_text())
    if not isinstance(ref,dict) or not isinstance(marker,dict):fail('引用和完成标记必须是对象')
    if ref.get('format')!=FORMAT or marker.get('format')!=FORMAT or marker.get('status')!='complete':fail('档案引用未验证完成')
    for key in ('snapshot_id','manifest_sha256'):
        if not ID.fullmatch(str(ref.get(key,''))) or marker.get(key)!=ref[key]:fail('档案引用与完成标记不符')
    return ref


def archive(args):
    source=Path(args.release_dir if args.command=='archive-release' else args.asset_dir).absolute()
    root=Path(args.archive_root).resolve();name=args.name
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*',name):fail('档案name不合法')
    destination=root/name
    if destination.exists() or destination.is_symlink():fail('档案引用已存在，不覆盖')
    if root.is_relative_to(source.resolve()) or source.resolve().is_relative_to(root):fail('来源与档案工作目录重叠')
    skip=[];split=[];kind='code' if args.command=='archive-release' else 'dependencies'
    if kind=='code':
        verify_dist(source,args.legacy_observed)
        # runtime链接精确保留，绝不跟随其目标；实体运行目录须先由A处理。
        for runtime in ('data','config','.venv'):
            path=source/runtime
            if path.exists() and not path.is_symlink():fail(f'发现实体{runtime}，拒绝混入业务数据/密钥/运行依赖')
        for text in args.split_path or ['web/node_modules']:
            text=relative(text);path=source/text
            if path.exists() and not path.is_symlink():
                entries=scan(path)
                split.append({'path':text,'tree_sha256':fingerprint(entries),'entries':entries})
                skip.append(text)
    if kind=='code':
        # 只看名字、不读取可能的真实认证值。拒绝而不静默排除，不把秘密带进代码恢复点。
        for base,dirs,files in os.walk(source,followlinks=False):
            parent=Path(base)
            for filename in dirs+files:
                if filename=='.npmrc' or filename.startswith('.env'):
                    fail(f'代码中发现实际环境/认证配置，停止并报A而不读取或丢弃：{(parent/filename).relative_to(source)}')
            dirs[:]=[d for d in dirs if (parent/d).relative_to(source).as_posix() not in skip and not (parent/d).is_symlink()]
    all_before=scan(source)
    if kind=='code':
        for entry in all_before:
            rel=entry['path']
            if '.workbuddy' in Path(rel).parts or rel.startswith(('web/public/component-motion/articles/', 'web/public/component-motion/presentations/', 'web/public/component-motion/standard-258/', 'web/public/component-motion/pilot/', 'web/dist/component-motion/articles/', 'web/dist/component-motion/presentations/', 'web/dist/component-motion/standard-258/', 'web/dist/component-motion/pilot/')) or rel in ('web/public/component-motion/bindings.json','web/public/component-motion/manifest.json','web/public/component-motion/manifest-j28.json','web/dist/component-motion/bindings.json','web/dist/component-motion/manifest.json','web/dist/component-motion/manifest-j28.json'):
                fail('代码归档混入工具记忆或动画作品：'+rel)
    before=[e for e in all_before if not any(e['path']==p or e['path'].startswith(p+'/') for p in skip)]
    with locked_restic() as restic:
        root.mkdir(parents=True,exist_ok=True)
        work=Path(tempfile.mkdtemp(prefix='.archive-',dir=root))
        try:
            payload=work/'payload';payload.mkdir();copy_tree(source,payload/'tree',skip)
            if scan(source)!=all_before or scan(payload/'tree')!=before:fail('归档捕获期间源码/目录/权限变化，未发布完成')
            for item in split:
                if scan(source/item['path'])!=item['entries']:fail('归档捕获期间依赖资产变化')
            manifest={'format':FORMAT,'full_tree_sha256':fingerprint(all_before),'kind':kind,'provenance':'legacy-observed' if getattr(args,'legacy_observed',False) else 'managed-required','created_at':datetime.now(timezone.utc).isoformat(),'source_name':source.name,'source_path':str(source),'entries':before,'tree_sha256':fingerprint(before),'split_assets':split,'dist':verify_dist(payload/'tree',args.legacy_observed) if kind=='code' else None}
            save(payload/'manifest.json',manifest)
            tags=['biliup-code-assets','pinned',kind,'name:'+name,'tree:'+manifest['tree_sha256']]
            tags += ['requires:'+item['tree_sha256'] for item in split]
            if kind=='dependencies':
                tags.append('provides:'+fingerprint(scan(payload/'tree'/'node_modules') if (payload/'tree'/'node_modules').is_dir() else scan(payload/'tree')))
            command=['backup','--force','--json']
            for tag in tags:command+=['--tag',tag]
            output=restic.run(command+['payload'],cwd=work)
            summary=[json.loads(line) for line in output.splitlines() if json.loads(line).get('message_type')=='summary']
            if len(summary)!=1:fail('restic没有唯一成功摘要')
            snapshot=restic.full_id(summary[0].get('snapshot_id'))
            verify=work/'verify';restored=restore_payload(restic,snapshot,verify,sha(payload/'manifest.json'))
            validate_payload(restored,sha(payload/'manifest.json'))
            reference=work/'reference';reference.mkdir()
            ref={'format':FORMAT,'kind':kind,'source_name':source.name,'snapshot_id':snapshot,'manifest_sha256':sha(payload/'manifest.json'),'tree_sha256':manifest['tree_sha256'],'split_assets':[{'path':x['path'],'tree_sha256':x['tree_sha256']} for x in split]}
            save(reference/'archive.json',ref);save(reference/'.complete.json',{'format':FORMAT,'status':'complete','snapshot_id':snapshot,'manifest_sha256':ref['manifest_sha256']})
            sync_dir(reference);reference.rename(destination);sync_dir(root)
            print(json.dumps({'status':'complete','archive_dir':str(destination),**ref},ensure_ascii=False))
        finally:shutil.rmtree(work)


def restore(args):
    ref=read_ref(Path(args.archive_dir)) if args.archive_dir else {'snapshot_id':args.snapshot_id,'manifest_sha256':None}
    target=Path(args.target).absolute() if args.target else None
    if target and (target.exists() or target.is_symlink()):fail('恢复目标必须不存在')
    with locked_restic() as restic:
        workroot=Path(args.work_root).resolve() if args.work_root else Path(args.archive_dir).resolve().parent if args.archive_dir else restic.lock_file.parent
        if target and (target.resolve().is_relative_to(workroot/'.asset-restore') or (workroot/'.asset-restore').is_relative_to(target.resolve())):fail('恢复目录与暂存目录重叠')
        workroot.mkdir(parents=True,exist_ok=True);work=Path(tempfile.mkdtemp(prefix='.asset-restore-',dir=workroot))
        try:
            payload=restore_payload(restic,ref['snapshot_id'],work,ref['manifest_sha256']);manifest=validate_payload(payload,ref['manifest_sha256'])
            tree=payload/'tree'
            if args.dependency_archive or args.dependency_snapshot_id:
                if manifest['kind']!='code' or len(manifest['split_assets'])!=1:fail('完整重建目前要求代码档案恰有一个拆分依赖资产')
                depref=read_ref(Path(args.dependency_archive)) if args.dependency_archive else {'snapshot_id':args.dependency_snapshot_id,'manifest_sha256':None}
                dep=restore_payload(restic,depref['snapshot_id'],work/'dep',depref['manifest_sha256']);depmanifest=validate_payload(dep,depref['manifest_sha256'])
                if depmanifest['kind']!='dependencies':fail('依赖档案类别不符')
                dep_tree=dep/'tree'
                # archive-deps既可归档node_modules本体，也可归档含node_modules的共享资产目录。
                wanted=manifest['split_assets'][0]
                candidates=[p for p in (dep_tree,dep_tree/'node_modules') if p.is_dir() and scan(p)==wanted['entries']]
                if len(candidates)!=1:fail('共享资产与原release被移出依赖的完整树指纹不符')
                dependency_target=tree/wanted['path']
                if dependency_target.exists() or dependency_target.is_symlink():fail('依赖恢复目标已存在')
                dependency_target.parent.mkdir(parents=True,exist_ok=True);copy_tree(candidates[0],dependency_target)
                expected=manifest['entries']+[dict(entry,path=wanted['path'] if entry['path']=='.' else wanted['path']+'/'+entry['path']) for entry in wanted['entries']]
                if scan(tree)!=sorted(expected,key=lambda e:e['path']) or fingerprint(scan(tree))!=manifest['full_tree_sha256']:fail('代码+依赖没有精确重建原件文件集合')
            if target:
                source=Path(manifest['source_path']).resolve()
                if target.resolve().is_relative_to(source) or source.is_relative_to(target.resolve()):fail('恢复目标不能覆盖/包含原来源目录')
                if target.resolve().is_relative_to(Path(os.environ['BILI_RESTIC_REPOSITORY']).resolve()):fail('不能恢复到备份仓库内')
                target.parent.mkdir(parents=True,exist_ok=True)
                if target.parent.stat().st_dev!=tree.stat().st_dev:fail('暂存与目标必须同盘；用--work-root指定目标盘')
                if target.exists() or target.is_symlink():fail('恢复目标被其它操作创建，拒绝覆盖')
                tree.rename(target);sync_dir(target.parent)
            print(json.dumps({'status':'verified','kind':manifest['kind'],'snapshot_id':ref['snapshot_id'],'tree_sha256':manifest['tree_sha256'],'target':str(target) if target else None,'full_reconstruction':bool(args.dependency_archive or args.dependency_snapshot_id),'split_assets':[{'path':x['path'],'tree_sha256':x['tree_sha256']} for x in manifest.get('split_assets',[])]},ensure_ascii=False))
        finally:shutil.rmtree(work)


def main():
    parser=argparse.ArgumentParser(description=__doc__);sub=parser.add_subparsers(dest='command',required=True)
    for name in ('archive-release','archive-deps'):
        p=sub.add_parser(name)
        p.add_argument('--release-dir' if name=='archive-release' else '--asset-dir',required=True)
        p.add_argument('--archive-root',required=True);p.add_argument('--name',required=True)
        if name=='archive-release':
            p.add_argument('--split-path',action='append')
            p.add_argument('--legacy-observed',action='store_true',help='仅明确历史原件没有构建证明；正式新发布不得使用')
    p=sub.add_parser('restore');g=p.add_mutually_exclusive_group(required=True);g.add_argument('--archive-dir');g.add_argument('--snapshot-id');p.add_argument('--target');p.add_argument('--work-root');g=p.add_mutually_exclusive_group();g.add_argument('--dependency-archive');g.add_argument('--dependency-snapshot-id')
    sub.add_parser('list',help='从仓库发现pinned代码/依赖及requires/provides关系，不需要本地引用')
    p=sub.add_parser('inspect');p.add_argument('--release-dir',required=True);p.add_argument('--legacy-observed',action='store_true')
    args=parser.parse_args()
    try:
        if args.command.startswith('archive-'):archive(args)
        elif args.command=='restore':restore(args)
        elif args.command=='list':
            with locked_restic() as restic:print(restic.run(['snapshots','--tag','biliup-code-assets','--json']),end='')
        else:
            path=Path(args.release_dir).absolute();entries=scan(path);dist=verify_dist(path,args.legacy_observed)
            if scan(path)!=entries:fail('检查期间目录发生变化，拒绝输出不一致清单')
            print(json.dumps({'entries':entries,'tree_sha256':fingerprint(entries),'dist':dist},ensure_ascii=False))
        return 0
    except (BackupError,BuildError,OSError,ValueError,KeyError) as error:
        print(f'代码资产操作失败：{error}',file=sys.stderr);return 1
if __name__=='__main__':sys.exit(main())
