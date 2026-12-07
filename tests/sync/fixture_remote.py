#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""测试用的"网络边界替身"：**只替换 ssh/rsync 的传输，不替换执行器与入口**。

区别于上一版的 FakeRemote：
- `ssh` 一行不再由替身自己实现导出逻辑，而是**在本机真实执行 remote_entry.sh**
  （强制入口语义：把客户端命令放进 $SSH_ORIGINAL_COMMAND，入口自己解析参数）；
- `rsync` 只做本机文件拷贝，模拟 rrsync -ro 的相对路径语义；
- 调用签名与 `subprocess.run` 一致：`check=True` 且非零退出时抛 CalledProcessError，
  这样客户端 `_run` 的真实参数传递（含 check 冲突问题）不会被替身掩盖。
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SYNC = ROOT / "scripts" / "sync"
ENTRY = SYNC / "remote_entry.sh"
EXPORT_SCRIPT = SYNC / "export_bundle.py"


def mount_point_of(path: Path) -> str:
    p = Path(path).resolve()
    dev = os.stat(p).st_dev
    cur = p
    while cur.parent != cur:
        if os.stat(cur.parent).st_dev != dev:
            break
        cur = cur.parent
    return str(cur)


class LocalRemote:
    """在本机模拟一台只开了两个受限入口的 VPS。"""

    def __init__(self, source: Path, base: Path, *, repo_root: str | None = None,
                 export_script: Path | None = None,
                 broken_data: Path | None = None, drift: bool = False,
                 allow_partial: bool = True):
        self.source = Path(source)
        self.base = Path(base)
        self.base.mkdir(parents=True, exist_ok=True)
        self.broken_data = Path(broken_data) if broken_data else None
        self.drift = drift
        self.calls: list[list[str]] = []
        self.export_script = Path(export_script or EXPORT_SCRIPT)
        self.repo_root = repo_root or os.environ.get("BILIUP_REPO") or str(ROOT)
        self.allow_partial = allow_partial

    # -- 观测 ---------------------------------------------------------------
    def actions(self) -> list[str]:
        out = []
        for c in self.calls:
            if c[0] == "ssh":
                out.append(c[-1].split()[0])
            else:
                out.append("rsync")
        return out

    def env(self) -> dict:
        data = self.broken_data or self.source
        e = dict(os.environ)
        e.update({
            "BILI_SYNC_DATA_ROOT": str(data),
            "BILI_SYNC_EXPORT_BASE": str(self.base),
            "BILI_SYNC_EXPORT_SCRIPT": str(self.export_script),
            "BILI_SYNC_REPO": self.repo_root,
            "BILI_SYNC_MOUNT": mount_point_of(self.base),
            "BILI_SYNC_ALLOW_PARTIAL": "1" if self.allow_partial else "0",
            "PYTHONPATH": str(SYNC) + os.pathsep + e.get("PYTHONPATH", ""),
        })
        return e

    # -- subprocess.run 语义 -------------------------------------------------
    def __call__(self, cmd, check=True, **kw):
        res = self._dispatch(list(cmd), **kw)
        if check and res.returncode != 0:
            raise subprocess.CalledProcessError(res.returncode, cmd,
                                                res.stdout, res.stderr)
        return res

    def _dispatch(self, cmd: list[str], **kw) -> subprocess.CompletedProcess:
        self.calls.append(cmd)
        if cmd[0] == "ssh":
            return self._ssh(cmd)
        if cmd[0] == "rsync":
            return self._rsync(cmd)
        # 其它命令（例如测试里直接用 _run 跑本机无害命令）原样执行
        return subprocess.run(cmd, check=False, capture_output=True, text=True)

    def _ssh(self, cmd: list[str]) -> subprocess.CompletedProcess:
        command = cmd[-1]
        parts = shlex.split(command)
        env = self.env()
        if parts and ("/" in parts[0] or parts[0] in ("sh", "bash")):
            # 脚本模式：客户端拼的是 `<解释器> <入口> 动作 参数`
            res = subprocess.run(parts, env=env, capture_output=True, text=True,
                                 check=False)
        else:
            # 强制入口：sshd 执行固定 command=，客户端字符串进 $SSH_ORIGINAL_COMMAND
            env["SSH_ORIGINAL_COMMAND"] = command
            res = subprocess.run(["sh", str(ENTRY)], env=env, capture_output=True,
                                 text=True, check=False)
        return subprocess.CompletedProcess(cmd, res.returncode, res.stdout, res.stderr)

    def _remote_path(self, arg: str) -> Path:
        if ":" not in arg:
            return Path(arg)
        _host, _, rel = arg.partition(":")
        return self.base / rel.lstrip("/")

    def _rsync(self, cmd: list[str]) -> subprocess.CompletedProcess:
        if "--files-from" in cmd:
            idx = cmd.index("--files-from")
            listfile = cmd[idx + 1]
            src, dst = cmd[-2], cmd[-1]
            base = self._remote_path(src)
            for rel in [x for x in Path(listfile).read_text(encoding="utf-8").splitlines() if x]:
                s, d = base / rel, Path(dst) / rel
                if not s.is_file():
                    return subprocess.CompletedProcess(cmd, 23, "", f"missing {rel}")
                d.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(s, d)
            if self.drift:
                b = json.loads((Path(dst) / "bundle.json").read_text(encoding="utf-8"))
                b["contentId"] = "0" * 64
                (Path(dst) / "bundle.json").write_text(json.dumps(b), encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0, "", "")
        src, dst = self._remote_path(cmd[-2]), Path(cmd[-1])
        if not src.is_file():
            return subprocess.CompletedProcess(cmd, 23, "", f"missing {src}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        return subprocess.CompletedProcess(cmd, 0, "", "")


def ssh_kwargs(env, remote: LocalRemote, **extra) -> dict:
    """一组能跑通的 ssh 模式参数：导出与只读传输是**两个不同身份**。"""
    kw = dict(mode="ssh", root=env.root, cache=env.cache, export_dir=env.export,
              allowed_roots=[str(env.base)],
              allowed_mounts=[mount_point_of(env.base)],
              host="vps-export", remote_export=str(remote.base),
              remote_entry=str(ENTRY),
              rsync_host="vps-rsync",
              rsync_ssh_opts=["-i", "/nonexistent/rsync_key"],
              allow_partial=True, repo_root=str(remote.repo_root))
    kw.update(extra)
    return kw


if __name__ == "__main__":
    print(json.dumps({"entry": str(ENTRY), "exportScript": str(EXPORT_SCRIPT)},
                     ensure_ascii=False))
    sys.exit(0)
