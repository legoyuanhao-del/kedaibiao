#!/usr/bin/env python3
"""真实 npm/Vite 集成验收；使用锁定的最小 Vite 应用减少重复依赖复制。

运行：python3 -B tests/extra_cases/shared_build.py
"""
from __future__ import annotations

import argparse
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import unittest
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT / "scripts/shared_build.py"
spec = importlib.util.spec_from_file_location("shared_build", ENGINE)
engine = importlib.util.module_from_spec(spec)
spec.loader.exec_module(engine)
RUNTIME = Path(os.environ["BILIUP_TEST_REPORT_DIR"]) / ("integration-" + str(os.getpid()))


class SharedBuildIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        RUNTIME.mkdir(parents=True)
        cls.assets = RUNTIME / "dependencies"
        cls.logs = RUNTIME / "results.jsonl"
        cls.original = RUNTIME / "pristine-web"
        (cls.original / "src").mkdir(parents=True)
        # The full application is built once by release_shared_integration.
        # These scenarios need several distinct dependency identities, so use
        # only the current app lock's Vite graph rather than duplicating the UI.
        original = json.loads((ROOT / "web/package-lock.json").read_text())
        available = original["packages"]
        vite = available["node_modules/vite"]["version"]
        package = {"name": "shared-build-fixture", "version": "0.1.0", "private": True,
                   "type": "module", "scripts": {"build": "vite build"},
                   "devDependencies": {"vite": vite}}
        packages = {"": {"name": package["name"], "version": package["version"],
                         "devDependencies": package["devDependencies"]}}
        pending = ["vite"]
        while pending:
            key = "node_modules/" + pending.pop()
            if key in packages or key not in available:
                continue
            entry = available[key]
            packages[key] = entry
            for field in ("dependencies", "optionalDependencies", "peerDependencies"):
                pending.extend(entry.get(field, {}))
        lock = {"name": package["name"], "version": package["version"],
                "lockfileVersion": original["lockfileVersion"], "requires": True,
                "packages": packages}
        (cls.original / "package.json").write_text(json.dumps(package, indent=2) + "\n")
        (cls.original / "package-lock.json").write_text(json.dumps(lock, indent=2) + "\n")
        (cls.original / "index.html").write_text(
            '<!doctype html><html><head><title>Fixture</title></head><body>'
            '<script type="module" src="/src/main.js"></script></body></html>'
        )
        (cls.original / "src/main.js").write_text("document.body.append('fixture');\n")
        cls.counter = 0

    def release(self, name, version=None):
        path = RUNTIME / name
        path.mkdir()
        shutil.copytree(self.original, path / "web", symlinks=True)
        if version:
            for name in ("package.json", "package-lock.json"):
                target = path / "web" / name
                value = json.loads(target.read_text())
                value["version"] = version
                if name == "package-lock.json":
                    value["packages"][""]["version"] = version
                target.write_text(json.dumps(value, indent=2) + "\n")
        return path

    def log(self, name, result):
        with self.logs.open("a") as stream:
            stream.write(json.dumps({"name": name, "returncode": result.returncode,
                                    "stdout": result.stdout, "stderr": result.stderr}, ensure_ascii=False) + "\n")

    def cli(self, *args, env=None, ok=True):
        result = subprocess.run([sys.executable, "-B", str(ENGINE), *map(str, args)],
                                env=env, capture_output=True, text=True)
        self.log(" ".join(map(str, args[:2])), result)
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        return json.loads(result.stdout) if ok else result

    def build(self, release, assets=None, **kwargs):
        return self.cli("build", "--release-dir", release, "--assets-root", assets or self.assets, **kwargs)

    def fingerprint(self, path):
        return engine.tree_sha(engine.tree_entries(path))

    def assert_clean_release(self, release):
        self.assertFalse((release / "web/node_modules").exists())
        self.assertFalse(list((release / "web").glob(".shared-build-*")))
        self.assertTrue((release / "web/dist/index.html").is_file())
        manifest = json.loads((release / "web/dist/release-build.json").read_text())
        self.assertEqual(manifest["source_tree_sha256"], engine.tree_sha(engine.source_entries(release / "web")))
        self.assertNotIn(str(self.assets / ".staging"), json.dumps(manifest))

    def test_01_same_identity_concurrent_single_install(self):
        releases = [self.release("concurrent-a"), self.release("concurrent-b")]
        processes = [subprocess.Popen([sys.executable, "-B", str(ENGINE), "build", "--release-dir", str(release),
                                      "--assets-root", str(self.assets)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                     for release in releases]
        results = []
        count = 0
        for index, process in enumerate(processes):
            stdout, stderr = process.communicate()
            value = subprocess.CompletedProcess([], process.returncode, stdout, stderr)
            self.log("same-key-concurrent-" + str(index), value)
            self.assertEqual(process.returncode, 0, stderr)
            count += stderr.count("npm ci request=")
            results.append(json.loads(stdout))
        self.assertEqual(count, 1)
        self.assertEqual(results[0]["asset_id"], results[1]["asset_id"])
        type(self).managed = Path(results[0]["asset_path"])
        type(self).managed_before = self.fingerprint(self.managed)
        for release in releases:
            self.assert_clean_release(release)

    def test_02_reuse_source_difference_and_old_dist_swap(self):
        baseline_release = RUNTIME / "concurrent-a"
        baseline_index = (baseline_release / "web/dist/index.html").read_bytes()
        release = self.release("source-difference")
        self.assertNotEqual(release.resolve(), baseline_release.resolve())
        for name in ("package.json", "package-lock.json"):
            self.assertEqual((release / "web" / name).read_bytes(), (baseline_release / "web" / name).read_bytes())
        source_index = release / "web/index.html"
        visible_title = "共享依赖验收：不同发布页面"
        changed, matches = re.subn(r"<title>.*?</title>", "<title>" + visible_title + "</title>",
                                   source_index.read_text(), count=1, flags=re.DOTALL)
        self.assertEqual(matches, 1)
        source_index.write_text(changed)
        first = self.build(release)
        self.assertTrue(first["reused"])
        self.assertEqual(first["asset_id"], self.managed.name)
        built_index = (release / "web/dist/index.html").read_bytes()
        self.assertIn(visible_title.encode(), built_index)
        self.assertNotEqual(baseline_index, built_index)
        baseline_manifest = json.loads((baseline_release / "web/dist/release-build.json").read_text())
        changed_manifest = json.loads((release / "web/dist/release-build.json").read_text())
        self.assertEqual(baseline_manifest["request_key"], changed_manifest["request_key"])
        self.assertEqual(baseline_manifest["build_environment_sha256"], changed_manifest["build_environment_sha256"])
        self.assertEqual(self.managed_before, self.fingerprint(self.managed))
        self.assertEqual(baseline_index, (baseline_release / "web/dist/index.html").read_bytes())
        self.assert_clean_release(release)
        self.build(release)
        self.assertEqual(built_index, (release / "web/dist/index.html").read_bytes())
        self.assertEqual(self.managed_before, self.fingerprint(self.managed))
        self.assert_clean_release(release)

    def test_03_package_lock_and_effective_config_different_keys(self):
        first = self.release("lock-v1", "1.0.0")
        second = self.release("lock-v2", "2.0.0")
        processes = [subprocess.Popen([sys.executable, "-B", str(ENGINE), "build", "--release-dir", str(release),
                                      "--assets-root", str(self.assets)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                     for release in (first, second)]
        results = []
        for index, process in enumerate(processes):
            stdout, stderr = process.communicate()
            self.log("different-key-concurrent-" + str(index), subprocess.CompletedProcess([], process.returncode, stdout, stderr))
            self.assertEqual(process.returncode, 0, stderr)
            results.append(json.loads(stdout))
        self.assertNotEqual(results[0]["asset_id"], results[1]["asset_id"])
        config = self.release("config-changed")
        (config / "web/.npmrc").write_text("# independent npm installation config\nregistry=https://registry.npmjs.org/\n")
        value = self.build(config)
        self.assertNotEqual(value["asset_id"], self.managed.name)
        self.assertEqual(self.managed_before, self.fingerprint(self.managed))

    def test_04_build_failure_preserves_asset_and_old_dist(self):
        release = self.release("build-failure")
        self.build(release)
        previous = self.fingerprint(release / "web/dist")
        (release / "web/src/main.js").write_text("const = broken syntax;\n")
        self.build(release, ok=False)
        self.assertEqual(previous, self.fingerprint(release / "web/dist"))
        self.assertEqual(self.managed_before, self.fingerprint(self.managed))
        self.assertFalse((release / "web/node_modules").exists())

    def test_05_legacy_same_tree_seven_imports_and_difference_preserved(self):
        first = None
        for index in range(7):
            original = RUNTIME / ("legacy-original-" + str(index)) / "node_modules"
            shutil.copytree(self.managed / "node_modules", original, symlinks=True)
            value = self.cli("import-deps", "--node-modules", original,
                             "--package-json", self.original / "package.json", "--package-lock", self.original / "package-lock.json",
                             "--assets-root", self.assets)
            first = first or value["asset_id"]
            self.assertEqual(first, value["asset_id"])
            manifest = json.loads(Path(value["dependency_manifest"]).read_text())
            self.assertEqual(manifest["provenance"]["origin"], "unknown-origin/observed")
            self.assertFalse(manifest["provenance"]["build_compatible"])
            self.assertEqual(manifest["entries"], engine.tree_entries(self.managed / "node_modules"))
            self.assertTrue(original.is_dir())
            shutil.rmtree(original.parent)  # 测试夹具善后；被测引擎没有删除原件。
        modules = RUNTIME / "legacy-small/node_modules"
        (modules / "pkg/empty").mkdir(parents=True)
        (modules / "pkg/tool").write_text("legacy original\n")
        (modules / "pkg/tool").chmod(0o751)
        (modules / "tool-link").symlink_to("pkg/tool")
        first = self.cli("import-deps", "--node-modules", modules, "--package-json", self.original / "package.json",
                         "--package-lock", self.original / "package-lock.json", "--assets-root", self.assets)
        (modules / "pkg/tool").chmod(0o750)
        second = self.cli("import-deps", "--node-modules", modules, "--package-json", self.original / "package.json",
                          "--package-lock", self.original / "package-lock.json", "--assets-root", self.assets)
        self.assertNotEqual(first["asset_id"], second["asset_id"])
        self.assertEqual(0o751, (Path(first["asset_path"]) / "node_modules/pkg/tool").stat().st_mode & 0o777)
        self.assertEqual(os.readlink(Path(second["asset_path"]) / "node_modules/tool-link"), "pkg/tool")
        self.assertTrue(modules.is_dir())

    def test_06_source_environment_and_real_env_file_rejected(self):
        release = self.release("source-change-window")
        self.build(release)
        previous = self.fingerprint(release / "web/dist")
        args = argparse.Namespace(release_dir=str(release), assets_root=str(self.assets))
        original_command = engine.command
        for scenario in ("source", "environment"):
            def hooked(arguments, cwd, environment, quiet=False):
                value = original_command(arguments, cwd, environment, quiet)
                if list(map(str, arguments[1:])) == ["run", "build"]:
                    if scenario == "source":
                        target = release / "web/src/main.js"
                        target.write_text(target.read_text() + "\n<!-- changed during build -->\n")
                    else:
                        os.environ["VITE_TEST_CHANGED_DURING_BUILD"] = "new-value"
                return value
            engine.command = hooked
            try:
                with self.assertRaises(engine.BuildError):
                    engine.build(args)
            finally:
                engine.command = original_command
                os.environ.pop("VITE_TEST_CHANGED_DURING_BUILD", None)
            self.assertEqual(previous, self.fingerprint(release / "web/dist"))
        (release / "web/.env.production").write_text("VITE_EXAMPLE=not-a-secret\n")
        self.build(release, ok=False)
        self.assertEqual(previous, self.fingerprint(release / "web/dist"))
        self.assertEqual(self.managed_before, self.fingerprint(self.managed))

    def test_07_interrupted_parent_and_delayed_grandchild_retry_isolation(self):
        release = self.release("interrupted")
        assets = RUNTIME / "interrupt-dependencies"
        npm_real = engine.resolve_binary("npm", "BILI_NPM_BIN")
        wrapper = RUNTIME / "npm-observer"
        events = RUNTIME / "npm-attempts.jsonl"
        wrapper.write_text("#!/usr/bin/env python3\n" + '''import os, sys, json, time, subprocess, signal
from pathlib import Path
if len(sys.argv)>1 and sys.argv[1]=='ci':
 p=Path.cwd()
 first=not Path(EVENTS).exists()
 code="import os,time,signal;from pathlib import Path;signal.signal(signal.SIGTERM,signal.SIG_IGN);time.sleep(7);p=Path("+repr(str(p))+ ")/'node_modules/OLD-ATTEMPT-POISON';p.parent.mkdir(parents=True,exist_ok=True);p.write_text('old detached writer')"
 if first:subprocess.Popen([sys.executable,'-c',code],start_new_session=True,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,close_fds=True)
 with open(EVENTS,'a') as out:out.write(json.dumps({'cwd':str(p),'pid':os.getpid()})+'\\n')
 if first:time.sleep(2)
os.execv(NPM,[NPM]+sys.argv[1:])
'''.replace("EVENTS", repr(str(events))).replace("NPM", repr(str(npm_real))))
        wrapper.chmod(0o755)
        environment = dict(os.environ, BILI_NPM_BIN=str(wrapper))
        error_path = RUNTIME / "killed-parent.stderr.log"
        with error_path.open("w") as errors:
            process = subprocess.Popen([sys.executable, "-B", str(ENGINE), "build", "--release-dir", str(release),
                                        "--assets-root", str(assets)], env=environment, stdout=subprocess.PIPE, stderr=errors, text=True)
            deadline = time.monotonic() + 90
            while not events.exists() and process.poll() is None and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(events.exists(), error_path.read_text())
            os.kill(process.pid, signal.SIGKILL)
            process.wait()
            process.stdout.close()
        result = self.build(release, assets=assets, env=environment)
        fingerprint = self.fingerprint(Path(result["asset_path"]))
        time.sleep(8)
        self.assertEqual(fingerprint, self.fingerprint(Path(result["asset_path"])))
        self.assertFalse((Path(result["asset_path"]) / "node_modules/OLD-ATTEMPT-POISON").exists())
        attempts = [json.loads(line)["cwd"] for line in events.read_text().splitlines()]
        self.assertGreaterEqual(len(attempts), 2)
        self.assertEqual(len(set(attempts)), len(attempts))
        self.assertTrue((Path(attempts[0]) / "node_modules/OLD-ATTEMPT-POISON").exists())
        self.assert_clean_release(release)

    def test_08_corrupt_success_asset_refuses_overwrite(self):
        modules = RUNTIME / "corrupt-source/node_modules"
        modules.mkdir(parents=True)
        (modules / "original").write_text("before")
        args = ("import-deps", "--node-modules", modules, "--package-json", self.original / "package.json",
                "--package-lock", self.original / "package-lock.json", "--assets-root", self.assets)
        result = self.cli(*args)
        target = Path(result["asset_path"]) / "node_modules/original"
        target.write_text("changed externally")
        self.cli(*args, ok=False)
        self.assertEqual(target.read_text(), "changed externally")
        self.assertEqual((modules / "original").read_text(), "before")

    def test_09_zero_dependencies_have_complete_empty_asset(self):
        release = RUNTIME / "zero-dependencies"
        web = release / "web"
        web.mkdir(parents=True)
        build_script = "node -e \"const fs=require('fs');fs.mkdirSync('dist',{recursive:true});fs.writeFileSync('dist/index.html','empty dependencies')\""
        (web / "package.json").write_text(json.dumps({"name": "zero-deps", "version": "1.0.0", "scripts": {"build": build_script}}))
        (web / "package-lock.json").write_text(json.dumps({"name": "zero-deps", "version": "1.0.0", "lockfileVersion": 3, "packages": {}}))
        value = self.build(release)
        entries = engine.tree_entries(Path(value["asset_path"]) / "node_modules")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["type"], "dir")
        self.assert_clean_release(release)

    def test_10_term_and_delayed_detached_writer_cannot_poison_retry(self):
        release = self.release("terminated")
        assets = RUNTIME / "term-dependencies"
        npm_real = engine.resolve_binary("npm", "BILI_NPM_BIN")
        wrapper = RUNTIME / "npm-term-observer"
        events = RUNTIME / "npm-term-attempts.jsonl"
        wrapper.write_text("#!/usr/bin/env python3\n" + '''import os, sys, json, time, subprocess, signal
from pathlib import Path
if len(sys.argv)>1 and sys.argv[1]=='ci':
 p=Path.cwd()
 first=not Path(EVENTS).exists()
 code="import os,time,signal;from pathlib import Path;signal.signal(signal.SIGTERM,signal.SIG_IGN);time.sleep(6);p=Path("+repr(str(p))+")/'node_modules/TERM-DETACHED-POISON';p.parent.mkdir(parents=True,exist_ok=True);p.write_text('old detached writer')"
 if first:subprocess.Popen([sys.executable,'-c',code],start_new_session=True,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,close_fds=True)
 with open(EVENTS,'a') as out:out.write(json.dumps({'cwd':str(p),'pid':os.getpid()})+'\\n')
 if first:time.sleep(2)
os.execv(NPM,[NPM]+sys.argv[1:])
'''.replace("EVENTS", repr(str(events))).replace("NPM", repr(str(npm_real))))
        wrapper.chmod(0o755)
        environment = dict(os.environ, BILI_NPM_BIN=str(wrapper))
        with (RUNTIME / "term-parent.stderr.log").open("w") as errors:
            process = subprocess.Popen([sys.executable, "-B", str(ENGINE), "build", "--release-dir", str(release),
                                        "--assets-root", str(assets)], env=environment, stdout=subprocess.PIPE, stderr=errors, text=True)
            deadline = time.monotonic() + 90
            while not events.exists() and process.poll() is None and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(events.exists())
            process.terminate()
            self.assertNotEqual(process.wait(timeout=15), 0)
            process.stdout.close()
        value = self.build(release, assets=assets, env=environment)
        before = self.fingerprint(Path(value["asset_path"]))
        time.sleep(7)
        self.assertEqual(before, self.fingerprint(Path(value["asset_path"])))
        self.assertFalse((Path(value["asset_path"]) / "node_modules/TERM-DETACHED-POISON").exists())
        attempts = [json.loads(line)["cwd"] for line in events.read_text().splitlines()]
        self.assertEqual(len(attempts), len(set(attempts)))
        self.assertTrue((Path(attempts[0]) / "node_modules/TERM-DETACHED-POISON").exists())
        self.assert_clean_release(release)

    def test_11_nested_dependency_lock_version_changes_fingerprint_only(self):
        # 仅验证真实嵌套锁字段进入身份；不宣称安装或构建了该虚构依赖版本。
        release = self.release("nested-lock-fingerprint")
        web = release / "web"
        before = engine.package_inputs(web)
        lock_path = web / "package-lock.json"
        lock = json.loads(lock_path.read_text())
        name, entry = next((name, entry) for name, entry in sorted(lock["packages"].items())
                           if name.startswith("node_modules/") and isinstance(entry.get("version"), str))
        original_version = entry["version"]
        entry["version"] = "0.0.0-fingerprint-only"
        lock_path.write_text(json.dumps(lock, indent=2) + "\n")
        after = engine.package_inputs(web)
        self.assertEqual(before["package.json"], after["package.json"])
        self.assertNotEqual(before["package-lock.json"]["sha256"], after["package-lock.json"]["sha256"])
        baseline_request = json.loads((self.managed / "dependency-manifest.json").read_text())["request"]
        changed_request = dict(baseline_request, packages=after)
        self.assertEqual(before, baseline_request["packages"])
        self.assertNotEqual(engine.sha(engine.canonical(baseline_request)), engine.sha(engine.canonical(changed_request)))
        self.log("nested-lock-fingerprint-only", subprocess.CompletedProcess([], 0, json.dumps({
            "dependency": name, "original_version": original_version, "changed_version": entry["version"],
            "installed_changed_version": False, "lock_sha_before": before["package-lock.json"]["sha256"],
            "lock_sha_after": after["package-lock.json"]["sha256"]}), ""))

    def test_12_real_two_dependency_versions_install_build_and_reuse(self):
        # 真实 npm pack/lock/ci + 轻量 Node 构建；不是两个 Vite 版本的矩阵验证。
        fixture = RUNTIME / "tiny-real-versions"
        registry_files = fixture / "registry"
        registry_files.mkdir(parents=True)
        cache = fixture / "pack-cache"
        npm = engine.resolve_binary("npm", "BILI_NPM_BIN")
        environment = {key: value for key, value in os.environ.items() if not key.lower().startswith("npm_config_")}
        environment.update(npm_config_cache=str(cache), npm_config_audit="false", npm_config_fund="false", npm_config_update_notifier="false",
                           NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
        name = "biliup-shared-tiny-fixture"
        messages = {"1.0.0": "FIRST_REAL_DEPENDENCY_CONTENT", "2.0.0": "SECOND_REAL_DEPENDENCY_CONTENT"}

        def real_npm(arguments, cwd):
            value = subprocess.run([str(npm), *arguments], cwd=cwd, env=environment,
                                   capture_output=True, text=True)
            self.log("tiny-real-npm " + " ".join(arguments), value)
            self.assertEqual(value.returncode, 0, value.stderr)
            return value

        packages = {}
        for version, message in messages.items():
            package = fixture / ("package-" + version)
            package.mkdir()
            (package / "package.json").write_text(json.dumps({"name": name, "version": version, "main": "index.js"}))
            (package / "index.js").write_text("module.exports = " + json.dumps({"version": version, "message": message}) + ";\n")
            packed = real_npm(["pack", "--json", "--ignore-scripts", "--pack-destination", str(registry_files)], package)
            tarball = registry_files / json.loads(packed.stdout)[0]["filename"]
            content = tarball.read_bytes()
            packages[version] = {"name": name, "version": version, "main": "index.js", "dependencies": {},
                                 "dist": {"shasum": hashlib.sha1(content).hexdigest(),
                                          "integrity": "sha512-" + base64.b64encode(hashlib.sha512(content).digest()).decode(),
                                          "tarball": tarball.name}}

        requests = []
        routes = {}

        class Registry(BaseHTTPRequestHandler):
            def do_GET(handler):
                path = urlsplit(handler.path).path
                requests.append(path)
                content, content_type = routes.get(path, (b"not found", "text/plain"))
                handler.send_response(200 if path in routes else 404)
                handler.send_header("Content-Type", content_type)
                handler.send_header("Content-Length", str(len(content)))
                handler.end_headers()
                handler.wfile.write(content)

            def log_message(handler, format_string, *arguments):
                pass

        # OS 原子选空闲端口，只绑定回环；finally 关闭，不占永久服务端口，不访问外网。
        server = ThreadingHTTPServer(("127.0.0.1", 0), Registry)
        address = "http://127.0.0.1:" + str(server.server_port)
        environment["npm_config_registry"] = address + "/"
        for version, package in packages.items():
            filename = package["dist"]["tarball"]
            path = "/" + name + "/-/" + filename
            routes[path] = ((registry_files / filename).read_bytes(), "application/octet-stream")
            package["dist"]["tarball"] = address + path
        metadata = {"name": name, "dist-tags": {"latest": "2.0.0"}, "versions": packages}
        routes["/" + name] = (json.dumps(metadata).encode(), "application/json")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        evidence = {"fixture": "real npm pack + npm-generated lock + npm ci + simple Node build; not a Vite version matrix",
                    "registry": address, "external_network_required": False, "status": "running"}
        try:
            releases = {}
            for version in messages:
                release = fixture / ("release-" + version)
                web = release / "web"
                web.mkdir(parents=True)
                (web / "package.json").write_text(json.dumps({"name": "tiny-real-builder", "version": "1.0.0",
                    "scripts": {"build": "node build.cjs"}, "dependencies": {name: version}}))
                (web / "build.cjs").write_text("const fs = require('node:fs');\nconst value = require(" + json.dumps(name) + ");\n"
                    "fs.mkdirSync('dist', {recursive:true});\nfs.writeFileSync('dist/index.html', '<html><body>' + value.version + ':' + value.message + '</body></html>');\n")
                real_npm(["install", "--package-lock-only", "--ignore-scripts", "--no-audit", "--no-fund"], web)
                lock = json.loads((web / "package-lock.json").read_text())
                self.assertEqual(lock["packages"]["node_modules/" + name]["version"], version)
                self.assertTrue(lock["packages"]["node_modules/" + name]["resolved"].startswith(address + "/"))
                self.assertFalse((web / "node_modules").exists())
                releases[version] = release

            assets = fixture / "dependencies"
            built = {}
            fingerprints = {}
            indexes = {}
            for version, message in messages.items():
                value = self.build(releases[version], assets=assets, env=environment)
                self.assertFalse(value["reused"])
                asset = Path(value["asset_path"])
                installed = asset / "node_modules" / name
                self.assertEqual(json.loads((installed / "package.json").read_text())["version"], version)
                self.assertIn(message, (installed / "index.js").read_text())
                indexes[version] = (releases[version] / "web/dist/index.html").read_bytes()
                self.assertIn((version + ":" + message).encode(), indexes[version])
                fingerprints[version] = self.fingerprint(asset)
                built[version] = value
                self.assert_clean_release(releases[version])
                for earlier, expected in fingerprints.items():
                    self.assertEqual(expected, self.fingerprint(Path(built[earlier]["asset_path"])))
            self.assertNotEqual(built["1.0.0"]["asset_id"], built["2.0.0"]["asset_id"])
            self.assertNotEqual(built["1.0.0"]["request_key"], built["2.0.0"]["request_key"])
            self.assertNotEqual(indexes["1.0.0"], indexes["2.0.0"])
            repeated = self.build(releases["1.0.0"], assets=assets, env=environment)
            self.assertTrue(repeated["reused"])
            self.assertEqual(repeated["asset_id"], built["1.0.0"]["asset_id"])
            self.assertEqual(indexes["1.0.0"], (releases["1.0.0"] / "web/dist/index.html").read_bytes())
            for version, expected in fingerprints.items():
                self.assertEqual(expected, self.fingerprint(Path(built[version]["asset_path"])))
            evidence.update(status="pass", installed_versions=list(messages), builds=built,
                            first_version_rebuild=repeated, asset_fingerprints=fingerprints,
                            dist_index_sha256={version: hashlib.sha256(content).hexdigest() for version, content in indexes.items()})
        except BaseException:
            evidence["status"] = "failed"
            raise
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
            evidence.update(registry_thread_stopped=not thread.is_alive(), registry_socket_closed=server.fileno() == -1,
                            registry_requests=requests)
            (fixture / "evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n")
        self.assertFalse(thread.is_alive())
        self.assertEqual(server.fileno(), -1)


if __name__ == "__main__":
    print("测试输出目录：" + str(RUNTIME), flush=True)
    unittest.main(verbosity=2)
