"""Run each existing scenario in a clean process with disposable local state."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

import pytest

ROOT = Path(__file__).resolve().parents[1]
PYTHON = os.environ.get("BILIUP_TEST_PYTHON", sys.executable)
SUITES = [
    ("phase1_analysis", "analysis-tests.json", "checks", 80),
    ("phase1_ledger_migration", "ledger-migration-tests.json", "checks", 194),
    ("phase1_integration", "integration-result.json", "checks", 28),
    ("phase1_motion", "motion-test-results.json", "tests", 71),
    ("account_identity_completion", "identity-unit-results.json", "passed", 10),
    ("account_security_completion", "security-unit-results.json", "passed", 31),
    ("account_identity_field_errors", "field-contract-results.json", "passed", 5),
    ("fixture_round8", "fixture-results-round8.json", "cases", 14),
    ("fixture_projection_recovery", "c-projection-recovery.json", "cases", 12),
    ("fixture_base", "fixture-results-v5.json", "cases", 45),
    ("fixture_round5", "fixture-results-round5.json", "results", 25),
    ("fixture_round6", "fixture-results-round6.json", "results", 18),
    ("fixture_round7", "fixture-results-round7.json", "results", 15),
]


@pytest.fixture
def isolated(tmp_path):
    tmp_path = tmp_path.resolve()
    return {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "TMPDIR": str(tmp_path),
        "BLIH_DATA_DIR": str(tmp_path / "data"),
        "BLIH_PHASE1_REPORT_DIR": str(tmp_path),
        "BILIUP_TEST_REPORT_DIR": str(tmp_path),
        "BILIUP_REPO": str(ROOT),
        "BLIH_PUBLIC_ACCOUNTS_ENABLED": "true",
        "PYTHONUTF8": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }


@pytest.mark.parametrize("name,report,key,minimum", SUITES, ids=[suite[0] for suite in SUITES])
def test_python_scenarios(name, report, key, minimum, tmp_path, isolated):
    folder = "sync" if name.startswith("fixture_") else "core_cases"
    args = [PYTHON, "-B", str(ROOT / "tests" / folder / (name + ".py"))]
    if name.startswith("account_"):
        args.append(str(tmp_path))
    result = subprocess.run(
        args, cwd=ROOT, env=isolated, capture_output=True, text=True, timeout=180
    )
    assert result.returncode == 0, result.stdout + result.stderr
    evidence = json.loads((tmp_path / report).read_text())
    assert len(evidence[key]) >= minimum, evidence


def test_backend_health(tmp_path, isolated):
    # A Unix socket avoids exposing the test server or needing a TCP port.
    isolated["BLIH_PUBLIC_ACCOUNTS_ENABLED"] = "false"
    curl = shutil.which("curl")
    assert curl, "健康检查需要 curl"
    with (tmp_path / "uvicorn.log").open("w+") as log:
        process = subprocess.Popen(
            [PYTHON, "-B", "-m", "uvicorn", "app.main:app",
             "--app-dir", str(ROOT / "server"), "--uds", "health.sock"],
            cwd=tmp_path, env=isolated, stdout=log, stderr=subprocess.STDOUT,
        )
        try:
            def request(method, path):
                raw = subprocess.check_output(
                    [curl, "--silent", "--show-error", "--max-time", "10",
                     "--noproxy", "*", "--unix-socket", "health.sock", "--request", method,
                     "--write-out", "\n%{http_code}", "http://localhost" + path],
                    cwd=tmp_path,
                )
                body, status = raw.rsplit(b"\n", 1)
                return int(status), json.loads(body)

            for _ in range(200):
                if process.poll() is not None or (tmp_path / "health.sock").exists():
                    break
                time.sleep(0.1)
            log.seek(0)
            assert (tmp_path / "health.sock").exists(), log.read()
            status, body = request("GET", "/api/health")
            assert status == 200 and body["status"] == "ok"
            status, body = request("GET", "/api/auth-status")
            assert status == 200 and body["public_accounts_enabled"] is False
            status, body = request("POST", "/api/videos/1/motion-request")
            assert status == 403 and body["detail"]["code"] == "PUBLIC_ACCOUNTS_CLOSED"
        finally:
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=10)


@pytest.mark.parametrize("name", [
    "admin_independent_auth", "admin_scope", "motion_deliver",
    "motion_delivery_server", "motion_reviewed_source", "release_channel",
    "m0_account_boundaries",
])
def test_discrete_contracts(name, isolated):
    args = [PYTHON, "-B", str(ROOT / "tests/unit_cases" / (name + ".py"))]
    if name == "release_channel":
        args.append("ChannelTests")
    result = subprocess.run(
        args,
        cwd=ROOT, env=isolated, capture_output=True, text=True, timeout=180,
    )
    assert result.returncode == 0, result.stdout + result.stderr
