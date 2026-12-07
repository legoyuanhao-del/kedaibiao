#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""整链入口：导出 → 传输 → 同步（hourly）/ 周备（weekly）。

两种传输：
  file : 源数据就在本机可读路径（隔离验收、同机部署）。
  ssh  : 本地向**固定受限入口**请求"导出一个新批次（编号 rid）"，远端真实执行
         导出脚本产出该批次，本地再按同一 rid 拉清单与变化件。远端不再复用
         上一次的静态导出，因此源库变化一定进入新批次。

顺序（第四/五轮复核 P1）：
  1) 先校验：写入根挂载身份、**独立写入根**（root/cache/export/源）互不包含、
     输出可写；root/mirror、root/weekly 是 root 内的固定派生目录，不算冲突；
  2) 再建目录、再拿整链互斥锁（小时与周备不能同时动同一份导出/缓存）；
  3) 导出在本批暂存目录完成并自校，通过后才切换为正式导出目录；
  4) 传输在 cache 同级整批暂存、校验通过后整目录切换（失败保持上一批）；
  5) 镜像/周备失败时保留上一份合格导出与上一代镜像，不留半成品。

失败语义：任何一步非零退出即中断，不发布新代次、不生成恢复点，
并把失败写入对应 scope 的状态账本。
"""
from __future__ import annotations

import argparse
import json
import re
import shlex
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import export_bundle
import mirrorlib as ml
import mirror_sync
import transfer
import weekly_backup
from statelib import iso_week_key

DEFAULT_REMOTE_ENTRY = "/opt/bili/scripts/sync/remote_entry.sh"
# remote_entry.sh 是 **shell 脚本**：脚本模式下必须用 shell 起，不能拼 python3。
DEFAULT_REMOTE_INTERPRETER = "sh"
REMOTE_MANIFEST_FILES = ("bundle.json", "authority.json")
# 批次编号是发给远端的唯一参数：只允许安全字符，避免拼出额外命令
RID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
WEEK_RE = re.compile(r"^[0-9]{4}-W[0-9]{2}$")
REMOTE_DIR_RE = re.compile(r"^[hw]-[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def _run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    """唯一的命令执行口。

    原来这里固定 `check=True`，调用方却按需传 `check=False` → 启动子进程前就
    `TypeError: got multiple values for keyword argument 'check'`，整条 ssh 链路
    根本跑不起来。默认值改为"调用方可覆盖"。
    """
    kw.setdefault("check", True)
    kw.setdefault("capture_output", True)
    kw.setdefault("text", True)
    return subprocess.run(cmd, **kw)


def preflight(*, root: Path, cache: Path, export_dir: Path, allowed_roots,
              allowed_mounts, allow_unverified: bool = False,
              data: Path | None = None) -> dict:
    """写之前把能拒的都拒掉；不做任何 mkdir / 删除 / 复制。

    互不包含只针对**四个独立写入根**：镜像根 root、源视图 cache、导出目录 export、
    以及（file 模式的）源数据根 data。`root/mirror`、`root/weekly` 是镜像根内部的
    固定派生目录，本来就该在 root 里——把它们当第二个根去比包含关系，会让任何一次
    正常调用都失败。
    """
    if not allowed_roots:
        raise RuntimeError("必须显式登记写入根 --allowed-root/--allowed-mount，拒绝任意路径写入")
    root_info = ml.require_mount_for_target(root, allowed_roots,
                                            allowed_mounts=allowed_mounts,
                                            allow_unverified=allow_unverified)
    export_info = ml.require_mount_for_target(export_dir, allowed_roots,
                                              allowed_mounts=allowed_mounts,
                                              allow_unverified=allow_unverified)
    cache_info = ml.require_mount_for_target(cache, allowed_roots,
                                             allowed_mounts=allowed_mounts,
                                             allow_unverified=allow_unverified)
    ml.assert_disjoint(root=root, cache=cache, export=export_dir)
    if data is not None:
        ml.assert_disjoint(data=data, root=root, cache=cache, export=export_dir)
    ok, avail = ml.free_space_ok(export_info["mountPoint"], 0, 2 * 1024 ** 3)
    if not ok:
        raise RuntimeError(f"导出盘可用空间不足（{avail}B），保留 2GiB 不写入")
    return {"root": root_info, "export": export_info, "cache": cache_info,
            "availableBytes": avail}


def export_file(data: Path, export_dir: Path, *, allow_partial: bool,
                repo_root=None, allowed_roots=None, allowed_mounts=None,
                allow_unverified_mount: bool = False) -> dict:
    return export_bundle.build(Path(data), Path(export_dir), repo_root=repo_root,
                               allow_partial_schema=allow_partial,
                               allowed_roots=allowed_roots,
                               allowed_mounts=allowed_mounts,
                               allow_unverified_mount=allow_unverified_mount)


# ---------------------------------------------------------------------------
# ssh：请求远端生成本次批次 → 拉同一批 → 本地成批
# ---------------------------------------------------------------------------
def new_request_id(prefix: str = "") -> str:
    rid = f"{prefix}{time.strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:8]}"
    if not RID_RE.match(rid):
        raise RuntimeError(f"非法批次编号: {rid!r}")
    return rid


def _remote_command(entry: str, interpreter: str, forced: bool,
                    action: str, arg: str) -> str:
    """固定的两种入口形态；都不接受路径参数，路径由远端入口自己登记。

    forced=True：authorized_keys 的 command= 已固定入口，客户端只发 "动作 参数"，
                 sshd 把真实参数放进 $SSH_ORIGINAL_COMMAND；
    forced=False：普通账号，客户端显式 `sh /path/remote_entry.sh 动作 参数`。
                 解释器默认 sh —— remote_entry.sh 是 shell 脚本，拿 python3 起会
                 直接 SyntaxError（第五轮复核实测 exit 1）。
    """
    if forced:
        return f"{action} {shlex.quote(arg)}"
    return " ".join(shlex.quote(x) for x in (interpreter, entry, action, arg))


def _remote_json_call(host: str, ssh_opts: list[str], command: str, *,
                      runner, allow_codes=(0,)) -> dict:
    res = runner(["ssh", *ssh_opts, host, command], check=False)
    if res.returncode not in allow_codes:
        raise RuntimeError(f"远端导出失败（exit={res.returncode}）: "
                           f"{(res.stderr or res.stdout or '').strip()[:400]}")
    for line in reversed((res.stdout or "").strip().splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                return json.loads(line)
            except ValueError:
                continue
    raise RuntimeError(f"远端没有返回批次回执: {(res.stdout or '').strip()[:400]}")


def _run_checked(runner, cmd: list[str], what: str) -> subprocess.CompletedProcess:
    """跑一条必须成功的本地命令（rsync），把 CalledProcessError 换成可读错误。"""
    try:
        return runner(cmd, check=True)
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(f"{what} 失败（exit={exc.returncode}）: "
                           f"{(exc.stderr or exc.stdout or '').strip()[:300]}") from None


def _check_transfer_identity(host: str, ssh_opts: list[str],
                             rsync_host: str | None,
                             rsync_ssh_opts: list[str],
                             allow_shared_identity: bool) -> None:
    """导出一把钥匙、只读传输另一把；同一身份绝不能兼任。

    强制导出入口只接受 export/weekly/prune*/，rsync 发的是 `--server` 命令，
    两者物理上无法共用一条 authorized_keys。这里把"必须分开"变成启动前的硬错误，
    而不是让 VPS 用配置去兜底。
    """
    if not rsync_host:
        raise RuntimeError("ssh 模式必须提供只读传输身份 --rsync-host"
                           "（导出强制入口与 rrsync 是两套钥匙，不能共用）")
    if rsync_host == host and list(rsync_ssh_opts) == list(ssh_opts) \
            and not allow_shared_identity:
        raise RuntimeError(
            "导出强制入口与只读传输使用了同一身份与同一 ssh 选项；"
            "请为 rsync 单独配置 rrsync 强制入口的 key（--rsync-host/--rsync-ssh-opt），"
            "或用 --allow-shared-identity 明确声明这是隔离测试")


def export_ssh(host: str, remote_export: str, local_export: Path, *,
               cache: Path, force_db: bool,
               ssh_opts: list[str] | None = None,
               entry: str = DEFAULT_REMOTE_ENTRY,
               interpreter: str = DEFAULT_REMOTE_INTERPRETER,
               rsync_host: str | None = None,
               rsync_ssh_opts: list[str] | None = None,
               forced: bool = True, action: str = "export",
               rid: str | None = None, require_complete: bool = False,
               allow_shared_identity: bool = False,
               runner=None) -> dict:
    """受限出口协议（v3）：远端**生成**本次批次，本地只拉同一编号的变化件。

    1) `ssh <导出身份> "export|weekly <参数>"` → 远端入口产出 `h-*`（小时批次）
       或 `w-<week>`（周恢复点，写好即冻结），回一条 JSON 回执（含 batch/contentId/
       snapshotId/complete/expiresAt）；
    2) 只按 `batch` 拉 `bundle.json` + `authority.json` 做轻量探测；
    3) 按该批清单算出变化件，用**只读身份** `rsync --files-from` 从同一 batch 拉取；
    4) 回执、探测、拉回三处 contentId/snapshotId 一致 → 才切换本地导出目录。

    远端失败、回执缺失、批次名非法、或清单与回执不一致，都直接失败，不复用旧导出。
    清理（prune）**不在这里做**：必须等本地镜像/周点已经验证完成再清，否则一次
    失败就会把远端唯一可恢复的批次清掉。
    """
    local_export = Path(local_export)
    runner = runner or _run
    ssh_opts = list(ssh_opts or [])
    rsync_ssh_opts = list(rsync_ssh_opts or [])
    if action not in ("export", "weekly"):
        raise RuntimeError(f"未知远端动作: {action}")
    rid = rid or new_request_id()
    pattern = WEEK_RE if action == "weekly" else RID_RE
    if not pattern.match(rid):
        raise RuntimeError(f"非法{'周编号' if action == 'weekly' else '批次编号'}: {rid!r}")
    _check_transfer_identity(host, ssh_opts, rsync_host, rsync_ssh_opts,
                             allow_shared_identity)

    receipt = _remote_json_call(
        host, ssh_opts,
        _remote_command(entry, interpreter, forced, action, rid),
        runner=runner, allow_codes=(0, 3))   # 3 = 批次可用但源端有引用缺口
    if not isinstance(receipt, dict):
        raise RuntimeError(f"远端回执不完整: {receipt!r}")
    batch = receipt.get("batch")
    if not isinstance(batch, str) or not REMOTE_DIR_RE.match(batch):
        raise RuntimeError(f"远端回执缺合法批次目录名（只接受 h-*/w-*）: {receipt!r}")
    if not receipt.get("contentId") or not receipt.get("snapshotId"):
        raise RuntimeError(f"远端回执缺 contentId/snapshotId: {receipt!r}")
    if require_complete and not receipt.get("complete"):
        gaps = receipt.get("refGaps") or []
        raise RuntimeError("源端恢复集合不完整，拒绝用于完整恢复点: "
                           + "; ".join(str(g) for g in gaps[:10])
                           + (" ..." if len(gaps) > 10 else ""))

    local_export.parent.mkdir(parents=True, exist_ok=True)
    probe_dir = Path(tempfile.mkdtemp(prefix=".probe-export-", dir=str(local_export.parent)))
    rs = ["rsync", "-a", *(["-e", "ssh " + " ".join(rsync_ssh_opts)]
                           if rsync_ssh_opts else [])]
    try:
        # 只读身份 + rrsync -ro <批次根>：远端路径相对批次根，不出现绝对路径
        for name in REMOTE_MANIFEST_FILES:
            _run_checked(runner, [*rs, f"{rsync_host}:{batch}/{name}",
                                  str(probe_dir / name)], f"拉取 {name}")
        probe_bytes = sum((probe_dir / n).stat().st_size for n in REMOTE_MANIFEST_FILES
                          if (probe_dir / n).is_file())
        bundle = transfer.load_bundle(probe_dir)
        if bundle["contentId"] != receipt["contentId"]:
            raise RuntimeError("远端回执与批次清单不是同一批（contentId 不一致）"
                               f": 回执={str(receipt['contentId'])[:16]} "
                               f"清单={str(bundle['contentId'])[:16]}")
        if bundle.get("snapshotId") != receipt["snapshotId"]:
            raise RuntimeError("远端回执与批次清单不是同一批（snapshotId 不一致）")
        plan = transfer.plan(bundle, Path(cache), force_db=force_db)
        files = transfer.ssh_file_list(bundle, plan)
        staged = Path(tempfile.mkdtemp(prefix=".ssh-batch-", dir=str(probe_dir)))
        listfile = staged / ".files-from"
        listfile.write_text("\n".join(files) + "\n", encoding="utf-8")
        _run_checked(runner, [*rs, "--files-from", str(listfile),
                              f"{rsync_host}:{batch}/", f"{staged}/"], "拉取批次文件")
        # 同批锁定：拉回来的清单必须还是探测到的那一批
        got = json.loads((staged / "bundle.json").read_text(encoding="utf-8"))
        if got.get("contentId") != bundle["contentId"]:
            raise RuntimeError("拉取期间远端批次发生变化，拒绝混批")
        listfile.unlink(missing_ok=True)
        export_bundle.swap_into_place(staged, local_export)
        out = dict(bundle)
        out.update({"probeBytes": probe_bytes, "filesFromRemote": len(files),
                    "requestId": rid, "remoteBatch": batch,
                    "remoteDir": f"{str(remote_export).rstrip('/')}/{batch}",
                    "frozen": bool(receipt.get("frozen")),
                    "reusedStart": bool(receipt.get("reused")),
                    "remoteComplete": bool(receipt.get("complete", bundle.get("complete"))),
                    "ruleFingerprint": (receipt.get("ruleFingerprint")
                                        or bundle.get("ruleFingerprint")),
                    "remoteAssetBytes": receipt.get("assetBytes"),
                    "authorityExpiresAt": receipt.get("expiresAt")})
        return out
    finally:
        import shutil
        shutil.rmtree(probe_dir, ignore_errors=True)


def remote_prune(host: str, *, ssh_opts: list[str] | None = None,
                 entry: str = DEFAULT_REMOTE_ENTRY,
                 interpreter: str = DEFAULT_REMOTE_INTERPRETER,
                 forced: bool = True, scope: str = "hourly", keep: int = 2,
                 runner=None) -> dict:
    """本地验收完成之后才清理远端批次。

    scope=hourly → `prune <keep>`：**只动 h-* 小时批次**，周恢复点一个都不碰；
    scope=weekly → `prune-weekly <keep>`：只动 w-*，且永远保留最新完整点。
    """
    if scope not in ("hourly", "weekly"):
        raise RuntimeError(f"未知清理范围: {scope}")
    if int(keep) < 1:
        raise RuntimeError("远端保留份数至少为 1")
    runner = runner or _run
    action = "prune" if scope == "hourly" else "prune-weekly"
    return _remote_json_call(
        host, list(ssh_opts or []),
        _remote_command(entry, interpreter, forced, action, str(int(keep))),
        runner=runner, allow_codes=(0,))


def _locked_run(action: callable, *, root: Path) -> dict:
    """建目录之后、动手之前拿整链锁；hourly 与 weekly 不得同时操作同一导出/缓存。"""
    with ml.exclusive_lock(root, "chain"):
        return action()


def hourly(*, mode: str, root: Path, cache: Path, export_dir: Path,
           allowed_roots, allowed_mounts=None, data: Path | None = None,
           host: str | None = None, remote_export: str | None = None,
           remote_data: str | None = None,
           remote_entry: str = DEFAULT_REMOTE_ENTRY,
           remote_interpreter: str = DEFAULT_REMOTE_INTERPRETER,
           remote_forced: bool = True, remote_keep: int = 2,
           allow_partial: bool = False, repo_root=None,
           ssh_opts: list[str] | None = None,
           rsync_host: str | None = None,
           rsync_ssh_opts: list[str] | None = None,
           allow_shared_identity: bool = False,
           allow_unverified_mount: bool = False) -> dict:
    t0 = time.time()
    if mode == "ssh" and not (host and remote_export):
        raise RuntimeError("ssh 模式必须提供 --host 与 --remote-export（远端批次根）")
    if mode == "ssh":
        _check_transfer_identity(host, list(ssh_opts or []), rsync_host,
                                 list(rsync_ssh_opts or []), allow_shared_identity)
    pf = preflight(root=root, cache=cache, export_dir=export_dir,
                   allowed_roots=allowed_roots, allowed_mounts=allowed_mounts,
                   allow_unverified=allow_unverified_mount, data=data if mode == "file" else None)
    ml.create_target(root, pf["root"])
    ml.create_target(export_dir, pf["export"])
    ml.create_target(cache, pf["cache"])

    def action():
        if mode == "file":
            ex = export_file(data, export_dir, allow_partial=allow_partial,
                             repo_root=repo_root, allowed_roots=allowed_roots,
                             allowed_mounts=allowed_mounts or None,
                             allow_unverified_mount=allow_unverified_mount)
        else:
            ex = export_ssh(host, remote_export, export_dir,
                            ssh_opts=ssh_opts or [], cache=cache, force_db=False,
                            entry=remote_entry, interpreter=remote_interpreter,
                            rsync_host=rsync_host, rsync_ssh_opts=rsync_ssh_opts,
                            forced=remote_forced, action="export",
                            allow_shared_identity=allow_shared_identity)
        tr = transfer.run(export_dir, cache, root=root, repo_root=repo_root)
        mr = mirror_sync.run(cache, root, allowed_roots=allowed_roots,
                             allowed_mounts=allowed_mounts,
                             allow_unverified_mount=allow_unverified_mount,
                             repo_root=repo_root,
                             bundle_path=cache / "bundle.json",
                             authority_path=cache / "authority.json")
        out = {"mode": mode,
               "export": {k: ex.get(k) for k in
                          ("contentId", "files", "assetBytes", "refGaps", "complete",
                           "selected", "sourceNotReady", "excludedMissingResources",
                           "ruleFingerprint", "probeBytes", "filesFromRemote",
                           "requestId", "remoteBatch", "remoteComplete", "frozen")},
               "transfer": tr, "mirror": mr, "seconds": round(time.time() - t0, 1)}
        # 清理放在镜像**发布完成之后**：失败时远端上一批必须还在
        if mode == "ssh":
            try:
                out["remotePrune"] = remote_prune(
                    host, ssh_opts=ssh_opts or [], entry=remote_entry,
                    interpreter=remote_interpreter, forced=remote_forced,
                    scope="hourly", keep=remote_keep)
            except Exception as exc:      # 清理失败不回滚已完成的同步
                out["pruneWarning"] = f"{type(exc).__name__}: {exc}"[:200]
        return out

    return _locked_run(action, root=root)


def weekly(*, mode: str, root: Path, cache: Path, export_dir: Path,
           allowed_roots, allowed_mounts=None, week: str | None = None, keep: int = 5,
           data: Path | None = None, host: str | None = None,
           remote_export: str | None = None, remote_data: str | None = None,
           remote_entry: str = DEFAULT_REMOTE_ENTRY,
           remote_interpreter: str = DEFAULT_REMOTE_INTERPRETER,
           remote_forced: bool = True, remote_keep: int = 1,
           allow_partial: bool = False, repo_root=None,
           ssh_opts: list[str] | None = None,
           rsync_host: str | None = None,
           rsync_ssh_opts: list[str] | None = None,
           allow_shared_identity: bool = False,
           allow_unverified_mount: bool = False) -> dict:
    t0 = time.time()
    week = week or iso_week_key()
    if mode == "ssh" and not (host and remote_export):
        raise RuntimeError("ssh 模式必须提供 --host 与 --remote-export（远端批次根）")
    if mode == "ssh":
        _check_transfer_identity(host, list(ssh_opts or []), rsync_host,
                                 list(rsync_ssh_opts or []), allow_shared_identity)
        if not WEEK_RE.match(week):
            raise RuntimeError(f"非法周编号: {week!r}（应为 YYYY-Www）")
    pf = preflight(root=root, cache=cache, export_dir=export_dir,
                   allowed_roots=allowed_roots, allowed_mounts=allowed_mounts,
                   allow_unverified=allow_unverified_mount, data=data if mode == "file" else None)
    ml.create_target(root, pf["root"])
    ml.create_target(export_dir, pf["export"])
    ml.create_target(cache, pf["cache"])

    def action():
        if mode == "file":
            ex = export_file(data, export_dir, allow_partial=allow_partial,
                             repo_root=repo_root, allowed_roots=allowed_roots,
                             allowed_mounts=allowed_mounts or None,
                             allow_unverified_mount=allow_unverified_mount)
        else:
            # 周恢复点：动作 weekly，编号就是周（w-YYYY-Www）。
            # 远端若已有该周合格点，入口直接回它的冻结指纹，不再重写 —— 同编号
            # 只能对应一份内容；require_complete 保证缺资源的源端不许当恢复点。
            ex = export_ssh(host, remote_export, export_dir,
                            ssh_opts=ssh_opts or [], cache=cache, force_db=True,
                            entry=remote_entry, interpreter=remote_interpreter,
                            rsync_host=rsync_host, rsync_ssh_opts=rsync_ssh_opts,
                            forced=remote_forced, action="weekly", rid=week,
                            require_complete=True,
                            allow_shared_identity=allow_shared_identity)
        # 周备取全量库；清单过期只影响"能否发布新内容"，不影响冻结点的复用
        tr = transfer.run(export_dir, cache, force_db=True,
                          allow_expired_manifests=True, root=root,
                          repo_root=repo_root)
        wr = weekly_backup.run(cache, root, week=week, keep=keep,
                               allowed_roots=allowed_roots, allowed_mounts=allowed_mounts,
                               allow_unverified_mount=allow_unverified_mount,
                               repo_root=repo_root,
                               bundle_path=cache / "bundle.json",
                               authority_path=cache / "authority.json")
        out = {"mode": mode, "export": {"contentId": ex.get("contentId"),
                                        "complete": ex.get("complete"),
                                        "requestId": ex.get("requestId"),
                                        "remoteBatch": ex.get("remoteBatch"),
                                        "frozen": ex.get("frozen"),
                                        "remoteComplete": ex.get("remoteComplete")},
               "transfer": tr, "weekly": wr, "seconds": round(time.time() - t0, 1)}
        # 新周点本地验收通过后才清理远端旧周点（保留最新完整点）
        if mode == "ssh":
            try:
                out["remotePrune"] = remote_prune(
                    host, ssh_opts=ssh_opts or [], entry=remote_entry,
                    interpreter=remote_interpreter, forced=remote_forced,
                    scope="weekly", keep=remote_keep)
            except Exception as exc:
                out["pruneWarning"] = f"{type(exc).__name__}: {exc}"[:200]
        return out

    return _locked_run(action, root=root)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["hourly", "weekly"])
    ap.add_argument("--mode", choices=["file", "ssh"], default="file")
    ap.add_argument("--root", required=True, help="镜像/周备根（须在登记挂载点内）")
    ap.add_argument("--allowed-root", action="append", default=[],
                    help="允许写入的根（可多个）；测试模式必填")
    ap.add_argument("--allowed-mount", action="append", default=[],
                    help="生产必填，例如 /mnt/backup（真实挂载点）")
    ap.add_argument("--allow-unverified-mount", action="store_true",
                    help="仅隔离测试：显式跳过挂载校验（必须同时给 --allowed-root）")
    ap.add_argument("--cache", default=None,
                    help="源视图缓存目录（默认 <root>-cache，与 root 同级）")
    ap.add_argument("--export-dir", default=None,
                    help="导出目录（默认 <root>-export，与 root 同级）")
    ap.add_argument("--data", default=None, help="file 模式：源数据根")
    ap.add_argument("--repo", default=None, help="业务基线仓库根")
    ap.add_argument("--host", default=None, help="ssh 模式：数据主机")
    ap.add_argument("--remote-export", default=None,
                    help="ssh 模式：远端批次根（远端入口里登记的同一目录）")
    ap.add_argument("--remote-data", default=None,
                    help="ssh 模式：远端数据根（仅记录/核对，入口自己校验）")
    ap.add_argument("--remote-entry", default=DEFAULT_REMOTE_ENTRY,
                    help="远端固定入口脚本（authorized_keys 里强制的那一个）")
    ap.add_argument("--remote-interpreter", default=DEFAULT_REMOTE_INTERPRETER,
                    help="脚本模式下执行远端入口的解释器（remote_entry.sh 用 sh）")
    ap.add_argument("--rsync-host", default=None,
                    help="只读传输身份（rrsync 强制入口的 key）；不能与导出身份共用")
    ap.add_argument("--rsync-ssh-opt", action="append", default=[],
                    help="只读传输的 ssh 选项，如 -i /path/rsync_key")
    ap.add_argument("--allow-shared-identity", action="store_true",
                    help="仅隔离测试：允许导出与 rsync 用同一身份")
    ap.add_argument("--remote-script-mode", action="store_true",
                    help="远端未强制 command= 时，显式拼接 python + 入口脚本")
    ap.add_argument("--remote-keep", type=int, default=None,
                    help="远端保留批次数（hourly 默认 2，weekly 默认 1）")
    ap.add_argument("--ssh-opt", action="append", default=[])
    ap.add_argument("--week", default=None)
    ap.add_argument("--keep", type=int, default=5)
    ap.add_argument("--allow-partial-schema", action="store_true",
                    help="仅隔离小样本；生产全量库必须关闭")
    args = ap.parse_args()

    root = Path(args.root).expanduser().absolute()
    cache = (Path(args.cache).expanduser().absolute() if args.cache
             else root.parent / f"{root.name}-cache")
    export_dir = (Path(args.export_dir).expanduser().absolute() if args.export_dir
                  else root.parent / f"{root.name}-export")

    # 挂载登记：生产必须给真实挂载点；测试必须**显式**降级，不给参数不放行
    if args.allowed_mount:
        allowed_roots = args.allowed_root or args.allowed_mount
        allow_unverified = False
    else:
        if not args.allow_unverified_mount:
            ap.error("生产写入必须提供 --allowed-mount（真实挂载点）；"
                     "隔离测试请显式加 --allow-unverified-mount")
        if not args.allowed_root:
            ap.error("测试模式必须显式提供 --allowed-root（写到哪里）")
        allowed_roots = args.allowed_root
        allow_unverified = True

    remote_keep = args.remote_keep if args.remote_keep is not None else (
        2 if args.action == "hourly" else 1)
    kv = dict(mode=args.mode, root=root, cache=cache, export_dir=export_dir,
              allowed_roots=allowed_roots, allowed_mounts=args.allowed_mount,
              data=Path(args.data) if args.data else None, repo_root=args.repo,
              host=args.host, remote_export=args.remote_export,
              remote_data=args.remote_data, remote_entry=args.remote_entry,
              remote_interpreter=args.remote_interpreter,
              rsync_host=args.rsync_host, rsync_ssh_opts=args.rsync_ssh_opt,
              allow_shared_identity=args.allow_shared_identity,
              remote_forced=not args.remote_script_mode,
              remote_keep=remote_keep,
              allow_partial=args.allow_partial_schema,
              ssh_opts=args.ssh_opt,
              allow_unverified_mount=allow_unverified)
    if args.action == "hourly":
        out = hourly(**kv)
    else:
        out = weekly(week=args.week, keep=args.keep, **kv)
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
