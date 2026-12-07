#!/usr/bin/env python3
"""新专用SSH身份：只发送一个固定restic仓库，复制全过程持有编排共享锁。"""
import argparse
import fcntl
import os
from pathlib import Path
import shlex
import subprocess
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repository', default='/var/backups/bili-learning-hub-restic')
    parser.add_argument('--lock-file')
    parser.add_argument('--rsync-bin', default='/usr/bin/rsync')
    args = parser.parse_args()
    configured_repo = Path(args.repository)
    if configured_repo.is_symlink():
        raise ValueError("固定仓库不能是软链接")
    repo = configured_repo.resolve(strict=True)
    lock = Path(args.lock_file) if args.lock_file else repo.parent / ('.' + repo.name + '.biliup.lock')
    words = shlex.split(os.environ.get('SSH_ORIGINAL_COMMAND', ''))
    # rsync 客户端只允许只读sender的协议选项。拒绝--remove-source-files、额外路径和所有shell。
    if len(words) < 6 or words[:3] != ['rsync', '--server', '--sender'] or words[-2] != '.':
        raise ValueError('专用备份身份只允许固定仓库rsync只读下载')
    flags = words[3:-2]
    # 两组实际sender标志分别覆盖macOS openrsync与Linux rsync3。
    allowed = {'-logDtpr', '-logDtpre.iLsfxCIvu', '-logDtprze.iLsfxCIvu', '-logDtprz'}
    openrsync_flags = ['--delete-before', '-g', '-l', '-o', '-p', '-D', '-r', '-t', '--dirs']
    valid_flags = (len(flags) == 1 and flags[0] in allowed) or flags == openrsync_flags
    if not valid_flags or words[-1].rstrip('/') != str(repo):
        raise ValueError('拒绝未授权的rsync参数或路径')
    if not (repo / 'config').is_file() or repo.is_symlink():
        raise ValueError('固定仓库未初始化或不是实体目录')
    # 与backup/import/check/forget/prune同锁；锁不可随进程结束删除。
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    with os.fdopen(fd, 'a') as handle:
        fcntl.flock(handle, fcntl.LOCK_SH)
        return subprocess.call([args.rsync_bin, *words[1:]])


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, OSError) as error:
        print(f'只读仓库入口拒绝：{error}', file=sys.stderr)
        sys.exit(1)
