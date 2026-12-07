#!/usr/bin/env python3
"""依赖资产保全与隔离 Vite 构建。不会删除原依赖、执行 GC 或覆盖成功资产。"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import ctypes
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile

FORMAT = "biliup-dependency-asset-v1"
FLAGS = ["--include=dev", "--no-audit", "--no-fund"]
ID_RE = re.compile(r"[0-9a-f]{64}\Z")
EXCLUDE = {"node_modules", "dist", ".npmrc", ".staging", ".cache", ".workbuddy", "data", "reports"}
INSTALL_HOOKS = {"preinstall", "install", "postinstall", "prepublish", "preprepare", "prepare", "postprepare"}
LOCK_FDS = []


class BuildError(Exception):
    pass


def fail(message):
    raise BuildError(message)


def now():
    return datetime.now(timezone.utc).isoformat()


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def sha(value):
    return hashlib.sha256(value).hexdigest()


def file_sha(path):
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def regular(path):
    if not stat.S_ISREG(path.lstat().st_mode):
        fail(f"必须是普通文件，拒绝软链或特殊文件：{path}")


def directory(path):
    if not stat.S_ISDIR(path.lstat().st_mode):
        fail(f"必须是普通目录，拒绝目录软链：{path}")


def absolute(value):
    path = Path(value).expanduser()
    if not path.is_absolute():
        fail("路径必须为绝对路径")
    return path


def within(path, root):
    return path == root or root in path.parents


def tree_entries(root, internal_links=False, ignored=None):
    """完整记录根目录、空目录、权限、软链原目标及普通文件内容。"""
    directory(root)
    entries = []
    def walk(path):
        mode = path.lstat().st_mode
        rel = path.relative_to(root).as_posix()
        entry = {"path": rel, "mode": stat.S_IMODE(mode)}
        if stat.S_ISDIR(mode):
            entry["type"] = "dir"
            entries.append(entry)
            excluded = set(ignored(str(path), [child.name for child in path.iterdir()])) if ignored else set()
            for child in sorted(path.iterdir()):
                if child.name not in excluded:
                    walk(child)
        elif stat.S_ISREG(mode):
            entry.update(type="file", bytes=path.stat().st_size, sha256=file_sha(path))
            entries.append(entry)
        elif stat.S_ISLNK(mode):
            target = os.readlink(path)
            if internal_links and (os.path.isabs(target) or not within((path.parent / target).resolve(), root.resolve())):
                fail(f"依赖/构建源码存在外部软链，不能作为独立构建资产：{rel}")
            entry.update(type="symlink", target=target, sha256=sha(os.fsencode(target)))
            entries.append(entry)
        else:
            fail(f"拒绝特殊文件：{path}")
    walk(root)
    return entries


def tree_sha(entries):
    return sha(canonical(entries))


def fsync_dir(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_json(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, sort_keys=True, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


def read_json(path):
    regular(path)
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        fail(f"JSON 必须为对象：{path}")
    return value


@contextmanager
def locked(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "a+") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            fail("锁必须是普通文件")
        fcntl.flock(stream, fcntl.LOCK_EX)
        LOCK_FDS.append(stream.fileno())
        try:
            yield
        finally:
            LOCK_FDS.remove(stream.fileno())


def resolve_binary(name, env_name):
    candidate = os.environ.get(env_name) or shutil.which(name)
    if not candidate:
        fail(f"找不到 {name}")
    path = Path(candidate).expanduser().resolve(strict=True)
    regular(path)
    if not os.access(path, os.X_OK):
        fail(f"工具不可执行：{path}")
    return path


def command(args, cwd, environment, quiet=False):
    # 不把 npm 原始配置写日志；构建/安装输出可能含私服认证信息，因此仅显式输出脱敏摘要。
    process = subprocess.Popen([str(item) for item in args], cwd=cwd, env=environment,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                               errors="replace", start_new_session=True, pass_fds=tuple(LOCK_FDS))
    try:
        stdout, stderr = process.communicate()
    except BaseException:
        # TERM 时等子进程结束再清理；KILL 时子进程仍持有同一 flock，重试不会抢写半截安装。
        try:
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=5)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
        # npm 组长可能先退出，组内孙进程仍忽略 TERM；不只等待组长。
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        raise
    # 安装/构建命令已结束；同组残留后台任务没有继续改写暂存目录的理由。
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    if process.returncode:
        fail(f"外部命令 {Path(str(args[0])).name} {str(args[1]) if len(args)>1 else ''} 失败（状态 {process.returncode}）；未发布输出")
    if not quiet and stdout.strip():
        print(f"[shared-build] {Path(str(args[0])).name} 完成", file=sys.stderr, flush=True)
    return stdout


def toolchain():
    node = resolve_binary("node", "BILI_NODE_BIN")
    npm = resolve_binary("npm", "BILI_NPM_BIN")
    # npm shebang 与子进程必须选择同一个 node；不假定自定义别名能覆盖 env node。
    node_alias = node.parent / "node"
    if not node_alias.exists() or node_alias.resolve() != node:
        fail("BILI_NODE_BIN 必须对应所在目录可作为 node 调用的真实可执行文件")
    base = {"PATH": os.pathsep.join(dict.fromkeys([str(node.parent), str(npm.parent), "/usr/bin", "/bin", "/usr/sbin", "/sbin"])),
            "HOME": str(Path.home()), "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "NODE_ENV": "development"}
    # 只给安装器明确的环境；未知宿主变量不偷偷影响可复用结果。
    allowed = {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "all_proxy", "no_proxy",
               "NPM_TOKEN", "NODE_AUTH_TOKEN", "ESBUILD_BINARY_PATH", "PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD", "PUPPETEER_SKIP_DOWNLOAD"}
    for key, value in os.environ.items():
        if key.lower().startswith("npm_config_") or key in allowed:
            base[key] = value
    for key in list(base):
        if key.lower() in ("npm_config_node_options", "npm_config_node_gyp", "npm_config_prefix"):
            fail(f"不支持影响外部工具/配置范围的输入：{key}")
    facts = json.loads(command([node, "-p", "JSON.stringify({node_version:process.version,platform:process.platform,arch:process.arch,abi:process.versions.modules,napi:process.versions.napi})"], ROOT, base, True))
    npm_version = command([npm, "--version"], ROOT, base, True).strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]+)?", npm_version):
        fail("npm 未返回精确版本")
    process_umask = os.umask(0)
    os.umask(process_umask)
    facts.update(node_path=str(node), node_sha256=file_sha(node), npm_path=str(npm), npm_sha256=file_sha(npm),
                 npm_version=npm_version, libc=list(platform.libc_ver()), uid=os.getuid(), gid=os.getgid(), umask=process_umask)
    return node, npm, base, facts


def package_inputs(web):
    paths = {name: web / name for name in ("package.json", "package-lock.json")}
    for path in paths.values():
        regular(path)
    package = read_json(paths["package.json"])
    lock = read_json(paths["package-lock.json"])
    if package.get("workspaces") or INSTALL_HOOKS.intersection(package.get("scripts", {})):
        fail("工作区或项目安装生命周期依赖源码，当前不能安全共享这个安装请求")
    for name in ("dependencies", "devDependencies", "optionalDependencies"):
        for value in package.get(name, {}).values():
            if not isinstance(value, str) or value.startswith(("file:", "link:", "workspace:", "/", "..", "./")):
                fail("本地/工作区依赖不能用仅 package/lock 的请求身份共享")
    for entry in lock.get("packages", {}).values():
        if entry.get("link") or str(entry.get("resolved", "")).startswith(("file:", "link:", "workspace:")):
            fail("lock 含外部本地链接依赖")
    return {name: {"bytes": path.stat().st_size, "sha256": file_sha(path)} for name, path in paths.items()}


def config_inputs(web, npm, environment):
    configuration = json.loads(command([npm, "config", "list", "--json"] + FLAGS, web, environment, True))
    if not isinstance(configuration, dict):
        fail("无法确定 effective npm 配置，拒绝共享")
    if configuration.get("node-options") or configuration.get("global") or configuration.get("workspace") or configuration.get("workspaces"):
        fail("无法隔离外部 Node 选项/global/workspace 配置")
    if configuration.get("dry-run") or configuration.get("package-lock-only") or configuration.get("ignore-scripts"):
        fail("当前只支持实际完整安装并运行依赖安装脚本")
    if configuration.get("script-shell"):
        fail("自定义 script-shell 不在当前可证明环境边界")
    paths = {"project": web / ".npmrc", "builtin": npm.parent.parent / "npmrc"}
    for role in ("user", "global"):
        value = configuration.get(role + "config")
        if not isinstance(value, str) or not value:
            fail(f"无法确定 npm {role} 配置路径")
        paths[role] = Path(value).expanduser()
    config_files = {}
    interpolations = {}
    for role, path in paths.items():
        if path.exists() or path.is_symlink():
            regular(path)
            content = path.read_bytes()
            config_files[role] = {"bytes": len(content), "sha256": sha(content)}
            for name in re.findall(rb"\$\{([A-Za-z_][A-Za-z_0-9]*)\}", content):
                key = name.decode("ascii")
                if key not in os.environ:
                    fail(f"npmrc 引用了未提供的环境变量：{key}")
                interpolations[key] = os.environ[key]
        else:
            config_files[role] = None
    for key, value in interpolations.items():
        if environment.get(key) != value:
            # 先由调用者增补变量，再重读 effective config，不能拿不完整配置凑 key。
            environment[key] = value
    for key in ("cafile",):
        if configuration.get(key):
            path = Path(configuration[key]).expanduser()
            regular(path)
            config_files[key] = {"bytes": path.stat().st_size, "sha256": file_sha(path)}
    return {"effective_config_sha256": sha(canonical(configuration)), "config_files": config_files,
            "environment_sha256": sha(canonical(environment))}


def request_for(web, npm, environment, facts):
    packages = package_inputs(web)
    # npm 配置含 ${VAR} 时最多一次补齐再读取；最终结果必须稳定。
    config_inputs(web, npm, environment)
    effective = config_inputs(web, npm, environment)
    return {"format": "biliup-install-request-v1", "packages": packages,
            "toolchain": facts, "install_flags": FLAGS, "installation_inputs": effective}


def runtime_inputs(web, root):
    node, npm, environment, facts = toolchain()
    environment["npm_config_cache"] = str(root / ".npm-cache")
    environment["npm_config_update_notifier"] = "false"
    environment["TMPDIR"] = str(root / ".tmp")
    return node, npm, environment, facts, request_for(web, npm, environment, facts)


def init_root(root):
    root.mkdir(parents=True, exist_ok=True)
    directory(root)
    for name in ("assets", "requests", "locks", ".staging", ".npm-cache", ".tmp"):
        path = root / name
        if path.exists() or path.is_symlink():
            directory(path)
        else:
            path.mkdir(mode=0o700, exist_ok=True)
            directory(path)


def validate_asset(path, request_key=None):
    directory(path)
    manifest = read_json(path / "dependency-manifest.json")
    marker = read_json(path / ".complete.json")
    if manifest.get("format") != FORMAT or manifest.get("asset_id") != path.name or marker.get("status") != "complete":
        fail("依赖资产格式或完成状态不合法")
    if marker.get("manifest_sha256") != file_sha(path / "dependency-manifest.json"):
        fail("依赖资产 manifest 哈希不符")
    if {entry.name for entry in path.iterdir()} != {"node_modules", "package.json", "package-lock.json", "dependency-manifest.json", ".complete.json"}:
        fail("成功资产含未登记的额外内容")
    if request_key is not None and (manifest.get("provenance", {}).get("kind") != "managed-npm-ci" or manifest.get("request_key") != request_key):
        fail("依赖资产与当前安装请求不兼容；legacy 观察信息不作为安装环境证明")
    entries = tree_entries(path / "node_modules", internal_links=manifest.get("provenance", {}).get("kind") == "managed-npm-ci")
    if entries != manifest.get("entries") or tree_sha(entries) != manifest.get("tree_sha"):
        fail("成功依赖资产已变化，拒绝覆盖或复用")
    if set(manifest.get("packages", {})) != {"package.json", "package-lock.json"}:
        fail("资产 package 清单不合法")
    for name, expected in manifest["packages"].items():
        regular(path / name)
        if file_sha(path / name) != expected["sha256"] or (path / name).stat().st_size != expected["bytes"]:
            fail("依赖资产 package/lock 已变化")
    expected_id = sha(canonical(manifest["identity"]))
    if path.name != expected_id or marker.get("asset_id") != expected_id:
        fail("依赖资产身份不符")
    if manifest["identity"].get("tree_sha") != manifest["tree_sha"]:
        fail("内容树与固定资产身份不一致")
    if manifest.get("provenance", {}).get("kind") == "managed-npm-ci":
        if sha(canonical(manifest.get("request"))) != manifest.get("request_key") or manifest["identity"].get("request_key") != manifest.get("request_key"):
            fail("安装请求与固定资产身份不一致")
        if manifest["packages"] != manifest["request"].get("packages"):
            fail("安装请求与 package 内容不一致")
    elif manifest["identity"].get("packages") != manifest["packages"]:
        fail("旧资产的 package 与身份不一致")
    return manifest


def publish_asset(root, stage, manifest):
    asset_id = sha(canonical(manifest["identity"]))
    manifest.update(format=FORMAT, asset_id=asset_id, created_at=now())
    write_json(stage / "dependency-manifest.json", manifest)
    write_json(stage / ".complete.json", {"status": "complete", "asset_id": asset_id,
               "manifest_sha256": file_sha(stage / "dependency-manifest.json")})
    fsync_dir(stage)
    target = root / "assets" / asset_id
    # 不同 request/legacy 的相同 content asset 也用最终身份锁避免竞争发布。
    with locked(root / "locks" / ("asset-" + asset_id + ".lock")):
        if target.exists() or target.is_symlink():
            validate_asset(target)
        else:
            stage.rename(target)
            fsync_dir(target.parent)
        return target, validate_asset(target)


def save_request(root, key, path):
    target = root / "requests" / (key + ".json")
    if target.exists() or target.is_symlink():
        known = read_json(target)
        if known.get("asset_id") != path.name:
            fail("固定 request 已指向不同成功资产，拒绝浮动覆盖")
        return
    temp = target.with_name("." + key + "." + str(os.getpid()) + ".json")
    write_json(temp, {"request_key": key, "asset_id": path.name})
    temp.rename(target)
    fsync_dir(target.parent)


def obtain_asset(web, root, node, npm, environment, request):
    key = sha(canonical(request))
    with locked(root / "locks" / ("request-" + key + ".lock")):
        pointer = root / "requests" / (key + ".json")
        if pointer.exists() or pointer.is_symlink():
            known = read_json(pointer)
            asset_id = known.get("asset_id", "")
            if known.get("request_key") != key or not ID_RE.fullmatch(asset_id):
                fail("安装请求引用不合法")
            path = root / "assets" / asset_id
            return path, validate_asset(path, key), True
        # 已完成资产发布后被中断、尚未来得及写 request 指针：校验后接续，不重复安装。
        candidates = []
        for path in (root / "assets").iterdir():
            if not ID_RE.fullmatch(path.name):
                continue
            meta = read_json(path / "dependency-manifest.json")
            if meta.get("request_key") == key:
                candidates.append((path, validate_asset(path, key)))
        if len(candidates) > 1:
            fail("同一请求存在多个不同内容资产，拒绝擅自选择")
        if candidates:
            path, manifest = candidates[0]
            save_request(root, key, path)
            return path, manifest, True
        # 唯一尝试目录：即使旧后台孙进程不持有锁，也不会写入新重试目录。
        stage = Path(tempfile.mkdtemp(prefix="install-" + key + "-", dir=root / ".staging"))
        candidate = None
        try:
            for name in ("package.json", "package-lock.json"):
                shutil.copy2(web / name, stage / name)
            if (web / ".npmrc").exists():
                shutil.copy2(web / ".npmrc", stage / ".npmrc")
            # 对比原始和隔离安装目录实际 effective 输入，未知差异直接拒绝。
            staged_request = request_for(stage, npm, environment, request["toolchain"])
            if staged_request != request:
                fail("隔离 npm 安装的 effective 输入不同，拒绝用原 key 安装")
            print(f"[shared-build] npm ci request={key}", file=sys.stderr, flush=True)
            command([npm, "ci"] + FLAGS, stage, environment)
            if runtime_inputs(web, root)[-1] != request:
                fail("npm 安装期间来源 package/lock/config/environment 变化")
            if not (stage / "node_modules").exists():
                (stage / "node_modules").mkdir()
            entries = tree_entries(stage / "node_modules", internal_links=True)
            # 不发布安装进程曾经持有的目录 inode：深复制后，残留后台进程只能写旧尝试目录。
            candidate = Path(tempfile.mkdtemp(prefix="candidate-" + key + "-", dir=root / ".staging"))
            shutil.copytree(stage / "node_modules", candidate / "node_modules", symlinks=True)
            for name in ("package.json", "package-lock.json"):
                shutil.copy2(stage / name, candidate / name)
                if file_sha(candidate / name) != request["packages"][name]["sha256"]:
                    fail("安装期间 package/lock 副本被修改")
            if tree_entries(candidate / "node_modules", internal_links=True) != entries or tree_entries(stage / "node_modules", internal_links=True) != entries:
                fail("隔离安装树在发布副本捕获期间变化，拒绝发布")
            identity = {"kind": "managed-npm-ci", "request_key": key, "tree_sha": tree_sha(entries)}
            manifest = {"identity": identity, "request_key": key, "request": request, "packages": request["packages"],
                        "tree_sha": tree_sha(entries), "entries": entries, "provenance": {"kind": "managed-npm-ci"}}
            path, manifest = publish_asset(root, candidate, manifest)
            save_request(root, key, path)
            return path, manifest, False
        finally:
            if stage.exists():
                shutil.rmtree(stage)
            if candidate and candidate.exists():
                shutil.rmtree(candidate)


def source_ignore(root):
    def ignored(directory_name, names):
        at_root = Path(directory_name) == root
        return [name for name in names if name in (".git", ".DS_Store") or
                (at_root and (name in EXCLUDE or name.startswith(".shared-build-")))]
    return ignored


def ignore_source(directory_name, names):
    # 兼容测试夹具复制入口；生产复制必须显式绑定 source_ignore(root)。
    return source_ignore(Path(directory_name))(directory_name, names)


def source_entries(web):
    entries = tree_entries(web, internal_links=True, ignored=source_ignore(web))
    for entry in entries:
        rel = entry["path"]
        if rel.startswith(("public/component-motion/articles/", "public/component-motion/presentations/", "public/component-motion/standard-258/", "public/component-motion/pilot/")) or rel in ("public/component-motion/bindings.json", "public/component-motion/manifest.json", "public/component-motion/manifest-j28.json"):
            fail(f"动画成品须先迁移到独立数据目录：{rel}")
        name = PurePosixPath(rel).name
        if name.startswith(".env") or name in ("id_rsa", "id_ed25519", ".npmrc") or name.lower().endswith((".pem", ".key", ".p12")):
            fail(f"发现实际环境/密钥型构建输入，不能静默忽略或发布：{entry['path']}")
    return entries


def dist_entries(dist):
    def ignored(directory_name, names):
        return ["release-build.json"] if Path(directory_name) == dist and "release-build.json" in names else []
    return tree_entries(dist, internal_links=True, ignored=ignored)


def build_environment_for(environment):
    result = environment.copy()
    result["NODE_ENV"] = "production"
    for name, value in os.environ.items():
        if name.startswith("VITE_") or name == "API_TARGET":
            result[name] = value
    return result


def exchange(left, right):
    """单次系统调用交换两个完整目录；不支持时绝不挪动原 dist。"""
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "linux" and hasattr(libc, "renameat2"):
        result = libc.renameat2(-100, os.fsencode(left), -100, os.fsencode(right), 2)
    elif sys.platform == "darwin" and hasattr(libc, "renamex_np"):
        result = libc.renamex_np(os.fsencode(left), os.fsencode(right), 2)
    else:
        fail("平台不支持目录原子交换；原 dist 保持不变")
    if result:
        fail(f"目录原子交换失败（errno={ctypes.get_errno()}）；原 dist 保持不变")


def publish_dist(web, dist, manifest):
    # 身份清单与 dist 一起交换，保证永远来自同一次构建。
    write_json(dist / "release-build.json", manifest)
    candidate = web / (".shared-build-dist-" + str(os.getpid()))
    if candidate.exists() or candidate.is_symlink():
        directory(candidate)
        shutil.rmtree(candidate)
    try:
        shutil.copytree(dist, candidate, symlinks=True)
        if tree_entries(candidate, internal_links=True) != tree_entries(dist, internal_links=True):
            fail("发布前 dist 副本校验失败")
        target = web / "dist"
        if target.exists() or target.is_symlink():
            directory(target)
            exchange(candidate, target)
        else:
            candidate.rename(target)
        fsync_dir(web)
    finally:
        if candidate.exists() and not candidate.is_symlink():
            shutil.rmtree(candidate)


def build(args):
    release = absolute(args.release_dir).resolve(strict=True)
    root = absolute(args.assets_root).resolve()
    web = release / "web"
    directory(web)
    if within(root, release) or within(release, root):
        fail("资产根目录与 release 必须分开，不能互相包含")
    if (web / "node_modules").exists() or (web / "node_modules").is_symlink():
        fail("release 已有 node_modules；请先按保全流程处理，构建器不会删除它")
    node, npm, environment, facts, request = runtime_inputs(web, root)
    init_root(root)
    # 同一 release 的 dist 发布互斥；不同 release 可并行构建同一成功资产的独立副本。
    release_key = sha(os.fsencode(release))
    with locked(root / "locks" / ("release-" + release_key + ".lock")):
        # 该 release 的前次 KILL 只能遗留隔离目录；拿到锁意味着其 npm 子进程也已退出。
        for stale in (root / ".staging").glob("build-" + release_key[:12] + "-*"):
            directory(stale)
            shutil.rmtree(stale)
        for stale in web.glob(".shared-build-dist-*"):
            if re.fullmatch(r"\.shared-build-dist-\d+", stale.name):
                directory(stale)
                shutil.rmtree(stale)
        original_source = source_entries(web)
        initial_environment = build_environment_for(environment)
        asset, dependency, reused = obtain_asset(web, root, node, npm, environment, request)
        key = sha(canonical(request))
        work = Path(tempfile.mkdtemp(prefix="build-" + release_key[:12] + "-", dir=root / ".staging"))
        try:
            source = work / "web"
            shutil.copytree(web, source, symlinks=True, ignore=source_ignore(web))
            if source_entries(source) != original_source or source_entries(web) != original_source:
                fail("构建源码复制期间发生变化；原 dist 保持不变")
            # copy2/copytree 是独立文件副本，不使用硬链接或链接整个共享目录。
            shutil.copytree(asset / "node_modules", source / "node_modules", symlinks=True)
            if tree_entries(source / "node_modules", internal_links=True) != dependency["entries"]:
                fail("构建依赖副本与成功资产不一致")
            if package_inputs(source) != request["packages"]:
                fail("复制构建源码期间 package/lock 变化")
            if (web / ".npmrc").exists():
                shutil.copy2(web / ".npmrc", source / ".npmrc")
            if build_environment_for(environment) != initial_environment:
                fail("构建环境在捕获后变化；原 dist 保持不变")
            command([npm, "run", "build"], source, initial_environment)
            dist = source / "dist"
            tree_entries(dist, internal_links=True)
            if not (dist / "index.html").is_file():
                fail("构建没有生成 dist/index.html")
            validate_asset(asset, key)
            fresh_node, fresh_npm, fresh_environment, fresh_facts, fresh_request = runtime_inputs(web, root)
            if fresh_request != request:
                fail("构建期间安装请求输入变化；原 dist 保持不变")
            if build_environment_for(fresh_environment) != initial_environment:
                fail("构建环境在构建期间变化；原 dist 保持不变")
            if source_entries(web) != original_source or source_entries(source) != original_source:
                fail("构建期间源码/配置/public/目录/权限/软链变化；原 dist 保持不变")
            if (web / "node_modules").exists() or (web / "node_modules").is_symlink():
                fail("构建期间 release 出现 node_modules；拒绝发布")
            manifest = {"format": "biliup-release-build-v1", "asset_id": asset.name,
                        "request_key": key, "tree_sha": dependency["tree_sha"],
                        "packages": request["packages"], "toolchain": facts,
                        "installation_inputs": request["installation_inputs"],
                        "source_tree_sha256": tree_sha(original_source),
                        "dist_tree_sha256": tree_sha(dist_entries(dist)),
                        "build_environment_sha256": sha(canonical(initial_environment)),
                        "source_exclude_policy": {"root_names": sorted(EXCLUDE), "root_prefixes": [".shared-build-"],
                                                  "metadata_names_at_any_depth": [".git", ".DS_Store"],
                                                  "rejected_prefixes": [".env"], "rejected_secret_names": ["id_rsa", "id_ed25519"],
                                                  "rejected_secret_suffixes": [".pem", ".key", ".p12"]},
                        "dependency_manifest": "assets/" + asset.name + "/dependency-manifest.json",
                        "created_at": now()}
            publish_dist(web, dist, manifest)
            return {"status": "complete", "asset_id": asset.name, "asset_path": str(asset),
                    "request_key": key, "reused": reused,
                    "dependency_manifest": str(asset / "dependency-manifest.json"),
                    "release_build_manifest": "web/dist/release-build.json"}
        finally:
            shutil.rmtree(work)


def import_deps(args):
    modules = absolute(args.node_modules)
    package = absolute(args.package_json)
    lock = absolute(args.package_lock)
    root = absolute(args.assets_root).resolve()
    directory(modules)
    for path in (package, lock):
        regular(path)
    if within(root, modules.resolve()) or within(modules.resolve(), root):
        fail("导入来源与资产根目录不能重叠")
    # 仅保全观察信息，绝不把当前机器/声明文件伪称为原安装环境证明。
    declaration = None
    if args.environment_file:
        path = absolute(args.environment_file)
        read_json(path)
        declaration = file_sha(path)
    packages = {"package.json": {"bytes": package.stat().st_size, "sha256": file_sha(package)},
                "package-lock.json": {"bytes": lock.stat().st_size, "sha256": file_sha(lock)}}
    entries = tree_entries(modules)
    identity = {"kind": "legacy", "packages": packages, "tree_sha": tree_sha(entries),
                "environment_declaration_sha256": declaration, "origin": "unknown-origin/observed"}
    asset_id = sha(canonical(identity))
    init_root(root)
    with locked(root / "locks" / ("legacy-" + asset_id + ".lock")):
        target = root / "assets" / asset_id
        if target.exists() or target.is_symlink():
            manifest = validate_asset(target)
            reused = True
        else:
            stage = root / ".staging" / ("legacy-" + asset_id)
            if stage.exists() or stage.is_symlink():
                directory(stage)
                shutil.rmtree(stage)
            stage.mkdir(mode=0o700)
            try:
                shutil.copytree(modules, stage / "node_modules", symlinks=True)
                shutil.copy2(package, stage / "package.json")
                shutil.copy2(lock, stage / "package-lock.json")
                if tree_entries(stage / "node_modules") != entries or tree_entries(modules) != entries:
                    fail("旧依赖导入前后内容/类型/权限/软链变化，停止而不删除原件")
                for name, path in (("package.json", package), ("package-lock.json", lock)):
                    if file_sha(stage / name) != packages[name]["sha256"] or file_sha(path) != packages[name]["sha256"]:
                        fail("导入期间 package/lock 变化")
                manifest = {"identity": identity, "request_key": None, "packages": packages,
                            "tree_sha": tree_sha(entries), "entries": entries,
                            "provenance": {"kind": "legacy", "origin": "unknown-origin/observed",
                                           "environment_declaration_sha256": declaration,
                                           "build_compatible": False}}
                target, manifest = publish_asset(root, stage, manifest)
                reused = False
            finally:
                if stage.exists():
                    shutil.rmtree(stage)
        return {"status": "complete", "asset_id": asset_id, "asset_path": str(target), "request_key": None,
                "reused": reused, "tree_sha": manifest["tree_sha"],
                "dependency_manifest": str(target / "dependency-manifest.json")}


ROOT = Path(__file__).resolve().parents[1]


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    sub = result.add_subparsers(dest="command", required=True)
    build_parser = sub.add_parser("build", help="共享固定依赖资产，在独立副本中构建并原子发布 dist")
    build_parser.add_argument("--release-dir", required=True)
    build_parser.add_argument("--assets-root", required=True)
    legacy = sub.add_parser("import-deps", help="保全旧依赖，未知来源不作为可复用构建环境证明")
    legacy.add_argument("--node-modules", required=True)
    legacy.add_argument("--package-json", required=True)
    legacy.add_argument("--package-lock", required=True)
    legacy.add_argument("--assets-root", required=True)
    legacy.add_argument("--environment-file")
    return result


def main():
    args = parser().parse_args()
    # SIGTERM 中断也清理构建副本；SIGKILL 剩余物仅在隔离 .staging，不是成功资产。
    def terminate(signum, frame):
        raise BuildError(f"收到信号 {signum}，未完成操作已停止")
    signal.signal(signal.SIGTERM, terminate)
    try:
        result = build(args) if args.command == "build" else import_deps(args)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    except (BuildError, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
