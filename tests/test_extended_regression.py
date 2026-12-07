"""Run existing contract scenarios in isolated processes and disposable directories."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import pytest


ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "tests/extra_cases"
PYTHON = os.environ.get("BILIUP_TEST_PYTHON", sys.executable)

PYTHON_CASES = [
    "18a_typed_composer",
    "account_ledger_contract",
    "batch_baseline_guard",
    "batch_driver",
    "c1_extension_scope_check",
    "c1_mimo_gate",
    "c4_artifact_schema_compat",
    "c4_stage_meter",
    "c5_ban_core_outage",
    "c5_extension_scope_matrix",
    "c6_job_migration_regression",
    "candidate_chain_visibility",
    "content_review_golden",
    "domain_mismatch_golden",
    "ea06_ea07_jobs",
    "ea19_maintenance_gate",
    "incremental_backup",
    "j28_presentation",
    "job_publication_atomicity",
    "k5_classifier_retry_no_fit",
    "l1_immutability",
    "l3_running_publication_guard",
    "l4_official_fallback",
    "l7_credit_ledger",
    "l7_job_lifecycle",
    "llm_output_golden",
    "motion_local_delivery",
    "motion_scene_interface",
    "paragraph_summary",
    "plugin_connection_contract",
    "prompt_template_gate_golden",
    "public_account_mode",
    "release_assets",
    "release_shared_integration",
    "release_upload_claim",
    "round2_classification_guard",
    "round3_mail",
    "service_job_access_token",
    "shared_build",
    "transcript_consistency_golden",
    "type_gap_production_path",
    "type_gap_reporting",
]

SHELL_CASES = [
    "bootstrap_release",
    "c1_backup_governance",
    "ea20_backup_restore",
    "release_batch_wiring",
    "release_deploy",
    "release_rsync_filters",
]


RESTIC_CASES = {
    "bootstrap_release", "ea20_backup_restore", "incremental_backup",
    "release_assets", "release_deploy", "release_shared_integration",
}


def run_case(name, command, runtime):
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(runtime),
        "TMPDIR": str(runtime),
        "PYTHONPATH": os.pathsep.join((str(ROOT), str(ROOT / "server"))),
        "PYTHONUTF8": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "BLIH_DATA_DIR": str(runtime / "data"),
        "BLIH_PUBLIC_ACCOUNTS_ENABLED": "true",
        "BILIUP_TEST_REPORT_DIR": str(runtime),
        "BILI_BACKUP_PYTHON": PYTHON,
        "npm_config_audit": "false",
        "npm_config_fund": "false",
    }
    if name in RESTIC_CASES:
        restic = shutil.which(os.environ.get("BILI_RESTIC_BIN", "restic"))
        assert restic, "备份测试需要 restic。可用 BILI_RESTIC_BIN 指定绝对路径。"
        env["BILI_RESTIC_BIN"] = restic
    if name in {"shared_build", "release_shared_integration", "bootstrap_release"}:
        # The test runner may supply a real npm command backed by an offline cache.
        # The fixtures still call npm and validate its real output.
        if npm := os.environ.get("BILI_NPM_BIN"):
            env["BILI_NPM_BIN"] = npm
    try:
        result = subprocess.run(
            command, cwd=ROOT, env=env, capture_output=True, text=True, timeout=300,
        )
    except subprocess.TimeoutExpired as error:
        pytest.fail(f"{name} 超时\n{error.stdout or ''}\n{error.stderr or ''}")
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("name", PYTHON_CASES)
def test_extended_python(name, tmp_path):
    with tempfile.TemporaryDirectory(dir=tmp_path) as directory:
        runtime = Path(directory).resolve()
        args = [PYTHON, "-B", str(CASES / (name + ".py"))]
        if name == "account_ledger_contract":
            args += ["--runtime", str(runtime)]
        if name == "plugin_connection_contract":
            args += ["--source", str(ROOT), "--mode", "main"]
        run_case(name, args, runtime)


@pytest.mark.parametrize("name", SHELL_CASES)
def test_extended_shell(name, tmp_path):
    with tempfile.TemporaryDirectory(dir=tmp_path) as directory:
        run_case(name, ["bash", str(CASES / (name + ".sh"))], Path(directory).resolve())
