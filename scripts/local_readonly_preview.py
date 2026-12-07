#!/usr/bin/env python3
"""本机只读终验：源库稳定只读副本、隔离启动、只接受读取、退出清理。无 worker。"""
from __future__ import annotations
import argparse
from contextlib import closing
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import sys
import tempfile
from contextlib import contextmanager

ROOT = Path(__file__).resolve().parents[1]
GIB = 1024 ** 3


def snapshot_database(source: Path, target: Path) -> None:
    """仅以文件只读方式复制稳定 DB/WAL；SQLite 只打开私有副本。

    mode=ro 的 SQLite 仍可能在源目录创建 -shm/-wal，所以不直接连接源库。
    DB 与 WAL 的 inode/大小/mtime/ctime 必须跨复制完全稳定，拒绝混批。
    """
    source = source.resolve(strict=True)
    if target.exists() or target.resolve() == source:
        raise RuntimeError('快照目标必须是新的隔离文件')
    def identity(path):
        if path.is_symlink(): raise RuntimeError('源数据库辅助文件不能是符号链接')
        try:
            info = path.stat()
        except FileNotFoundError:
            return None
        if not path.is_file(): raise RuntimeError('数据库必须是普通文件')
        return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    paths = [source, source.with_name(source.name+'-wal')]
    journal = source.with_name(source.name+'-journal')
    if journal.exists():
        raise RuntimeError('源库有回滚日志，请待本机写入结束后重试；未连接或修改源库')
    before = [identity(path) for path in paths]
    if before[0] is None: raise RuntimeError('源库不存在')
    with tempfile.TemporaryDirectory(prefix='.sqlite-read-copy-', dir=target.parent) as tmp:
        raw = Path(tmp)/'snapshot.db'
        for path, info, dest in zip(paths, before, [raw, raw.with_name('snapshot.db-wal')]):
            if info is None: continue
            # 限定为已核定长度，不能跟着不断增长的 WAL 无界复制。
            with path.open('rb') as src, dest.open('xb') as dst:
                remaining = info[2]
                while remaining:
                    chunk = src.read(min(1024**2, remaining))
                    if not chunk: raise RuntimeError('复制期间源库缩短，已拒绝启动')
                    dst.write(chunk); remaining -= len(chunk)
                if src.read(1): raise RuntimeError('复制期间源库增长，已拒绝启动')
        if [identity(path) for path in paths] != before or journal.exists():
            raise RuntimeError('复制期间源库/WAL变化，已拒绝混合快照，请重试')
        try:
            with closing(sqlite3.connect(raw)) as src, closing(sqlite3.connect(target)) as dst:
                src.backup(dst)
                if dst.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
                    raise RuntimeError('隔离快照完整性检查失败')
        except BaseException:
            target.unlink(missing_ok=True)
            raise
    target.chmod(0o600)


def install_readonly_guard(scratch: Path) -> None:
    """预览进程的文件/数据库写入只能落当次副本，禁止主动联网。"""
    def writable(value):
        if isinstance(value, int):  # 已打开的 stdout/stderr 等
            return
        if not Path(os.fsdecode(value)).resolve().is_relative_to(scratch):
            raise PermissionError('只读预览禁止写入隔离目录之外')
    def writable_entry(value):
        path = Path(os.fsdecode(value))
        # 删除/重命名的是链接本身，不跟随到只读资产目标。
        if not (path.parent.resolve()/path.name).is_relative_to(scratch):
            raise PermissionError('只读预览禁止改变隔离目录之外的目录项')
    def audit(event, args):
        if event == 'socket.connect':
            raise PermissionError('只读预览禁止主动联网')
        if event == 'sqlite3.connect':
            writable(args[0])
        if event == 'open':
            path, mode, flags = args
            if (mode and any(x in mode for x in 'wax+')) or flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC):
                writable(path)
        elif event in ('os.remove', 'os.rmdir'):
            # shutil.rmtree 使用 dir_fd 相对名；解析真实目录后校验。
            if len(args)>1 and args[1] != -1:
                # 在 macOS 上采用 path 版清理（下面显式禁用 fd 路径）。
                raise PermissionError('只读预览不允许未解析的相对 dir_fd 删除')
            writable_entry(args[0])
        elif event in ('os.mkdir', 'os.chmod', 'os.utime'):
            writable(args[0])
        elif event in ('os.rename', 'os.link'):
            writable(args[0]); writable(args[1])
        elif event == 'os.symlink':
            writable(args[1])
    sys.addaudithook(audit)


@contextmanager
def preview_directory(parent: Path):
    scratch = Path(tempfile.mkdtemp(prefix='.readonly-preview-', dir=parent)).resolve()
    try:
        yield str(scratch)
    finally:
        # 不跟随资产链接；使用绝对路径，便于审计钩子准确判界。
        for base, dirs, files in os.walk(scratch, topdown=False, followlinks=False):
            for name in files:
                (Path(base)/name).unlink()
            for name in dirs:
                path = Path(base)/name
                if path.is_symlink(): path.unlink()
                else: path.rmdir()
        scratch.rmdir()


def serve(port: int, data_dir: Path) -> None:
    source = data_dir.resolve() / 'app.db'
    if not source.is_file():
        raise RuntimeError('本机 app.db 不存在；没有创建空库或访问 VPS')
    if not (ROOT/'web/dist/index.html').is_file():
        raise RuntimeError('请先执行 npm --prefix web run build')
    # 按项目纪律，大副本必须同时满足内置盘底线和 SSD 预算。
    if source.stat().st_size > 200 * 1024**2 and shutil.disk_usage(Path.home()).free < 20*GIB:
        raise RuntimeError('内置盘不足 20 GiB，拒绝创建大副本')
    wal = source.with_name(source.name+'-wal')
    snapshot_bytes = source.stat().st_size + (wal.stat().st_size if wal.is_file() else 0)
    if shutil.disk_usage(ROOT).free < snapshot_bytes * 2 + 256*1024**2:
        raise RuntimeError('项目盘余量不足，拒绝创建隔离副本')
    with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as sock:
        # 先占回环端口，冲突即停；不误关其他进程、不悄悄换端口。
        sock.bind(('127.0.0.1', port)); sock.listen(128)
        actual_port = sock.getsockname()[1]
        parent = ROOT/'data/reports'
        parent.mkdir(parents=True, exist_ok=True)
        with preview_directory(parent) as tmp:
            scratch = Path(tmp).resolve()
            snapshot_database(source, scratch/'app.db')
            for name in ('library', 'motion'):
                asset = data_dir.resolve()/name
                if asset.is_dir(): (scratch/name).symlink_to(asset, target_is_directory=True)
            # 不继承管理/邮箱/服务令牌或任何生产连接配置。
            for key in list(os.environ):
                if key.startswith('BLIH_') or key in ('ADMIN_PHONE','ADMIN_PASSWORD'):
                    os.environ.pop(key)
            os.environ.update(BLIH_DATA_DIR=str(scratch), BLIH_PUBLIC_ACCOUNTS_ENABLED='false',
                              BLIH_STATIC_MOTION_DIR=str(data_dir.resolve()/'motion/static'))
            sys.dont_write_bytecode = True
            sys.path.insert(0, str(ROOT/'server'))
            install_readonly_guard(scratch)
            from app.main import create_app
            from fastapi.responses import JSONResponse
            import uvicorn
            app = create_app()
            @app.middleware('http')
            async def readonly(request, call_next):
                if request.method not in ('GET', 'HEAD', 'OPTIONS'):
                    return JSONResponse({'code':'LOCAL_PREVIEW_READ_ONLY'}, status_code=405)
                # 本地终验只展示公开业务，不能把后台数据导出当普通 GET。
                if request.url.path.startswith(('/api/admin/', '/api/config/')):
                    return JSONResponse({'code':'LOCAL_PREVIEW_READ_ONLY'}, status_code=403)
                return await call_next(request)
            print(f'只读终验：http://127.0.0.1:{actual_port}/library', flush=True)
            print(f'插件 0.1.51 下载：http://127.0.0.1:{actual_port}/api/extension/download', flush=True)
            print('插件下载供核对安装包；此预览禁止收录/登录/生成等写入，不能用来上传。', flush=True)
            print(f'隔离副本：{scratch}\n按 Ctrl+C 退出并清理本次副本；源库不改。', flush=True)
            server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=actual_port,
                                                  log_level='warning', access_log=False))
            server.run(sockets=[sock])
        print('本次只读预览已退出，隔离副本已清理。', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=18825)
    parser.add_argument('--data-dir', type=Path, default=ROOT/'data', help='只读输入；默认本仓 data')
    args = parser.parse_args()
    if not 0 <= args.port <= 65535: parser.error('端口须为 0–65535')
    try: serve(args.port, args.data_dir)
    except KeyboardInterrupt:
        print('本次只读预览已退出，隔离副本已清理。', flush=True)
    except (OSError, RuntimeError) as exc: parser.exit(2, f'未启动：{exc}\n')

if __name__ == '__main__': main()
