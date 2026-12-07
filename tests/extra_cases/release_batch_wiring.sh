#!/usr/bin/env bash
# 批次启动链 release-aware 离线验收：不连 VPS、不调 HTTP/模型，也不写项目数据。
# 覆盖 unit 展开值、vps_batch/batch_runner/installer 默认根目录，以及 runner 实际执行的
# current 脚本路径和内容哈希。任务凭证 state 的 0600、恢复、终态清除和不泄漏由
# test_batch_driver.py 的 s11/s12 受控 HTTP stub 专门覆盖；此处同时确认其输出不含明文。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
CURRENT="/home/ubuntu/bili-learning-hub-releases/current"
LEGACY="/home/ubuntu/bili-learning-hub"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

fail() { echo "FAIL: $*" >&2; exit 1; }
pass() { echo "PASS: $*"; }

UNIT="$ROOT/deploy/systemd/bili-batch@.service"
for script in scripts/vps_batch.sh scripts/batch_runner.sh scripts/vps_batch_install.sh; do
  grep -Fq "BILI_BATCH_ROOT:-$CURRENT" "$ROOT/$script" \
    || fail "$script 默认根目录不是 current"
  ! grep -Fq "BILI_BATCH_ROOT:-$LEGACY}\"" "$ROOT/$script" \
    || fail "$script 仍保留旧 root 默认值"
done
grep -Fxq "WorkingDirectory=$CURRENT" "$UNIT" || fail "unit WorkingDirectory 未指向 current"
grep -Fxq "ExecStart=$CURRENT/scripts/batch_runner.sh %i" "$UNIT" \
  || fail "unit ExecStart 未指向 current batch_runner"
pass "unit 实例展开为 current/scripts/batch_runner.sh <name>"

# 用假 release root 执行真实 batch_runner。假 python 只记录它收到的绝对路径，
# 不执行 run_batch_new_pipeline.py，因此不会产生 HTTP 或模型调用。
FAKE_RELEASES_ROOT="$TMP_DIR/releases"
FAKE_RELEASE="$FAKE_RELEASES_ROOT/releasecheck"
FAKE_CURRENT="$FAKE_RELEASES_ROOT/current"
FAKE_SHARED="$FAKE_RELEASES_ROOT/shared"
RUN_DIR="$FAKE_CURRENT/data/batch-runs/releasecheck"
mkdir -p "$FAKE_RELEASE/scripts" "$FAKE_SHARED/.venv/bin"
ln -s "$FAKE_RELEASE" "$FAKE_CURRENT"
mkdir -p "$RUN_DIR"
[[ "$(readlink "$FAKE_CURRENT")" == "$FAKE_RELEASE" ]] || fail "临时 current 软链接未指向发布目录"
[[ ! -e "$FAKE_CURRENT/.venv" ]] || fail "临时 current 不应自带 .venv，必须覆盖生产发布结构"
cp "$ROOT/scripts/run_batch_new_pipeline.py" "$FAKE_CURRENT/scripts/run_batch_new_pipeline.py"
printf '%s\n' '--dry-run' > "$RUN_DIR/args.txt"
printf '%s\n' 'BV0000000000' > "$RUN_DIR/bvids.txt"
printf '%s\n' \
  '#!/usr/bin/env sh' \
  'echo "python=$0" > "$BATCH_WIRING_RECORD"' \
  'echo "$*" >> "$BATCH_WIRING_RECORD"' \
  'echo "token=${BLIH_SERVICE_TOKEN:+present}" >> "$BATCH_WIRING_RECORD"' \
  > "$FAKE_SHARED/.venv/bin/python"
chmod 700 "$FAKE_SHARED/.venv/bin/python"

BATCH_WIRING_RECORD="$TMP_DIR/runner.args" \
  BILI_BATCH_ROOT="$FAKE_CURRENT" BLIH_SERVICE_TOKEN="test-service-token" \
  bash "$ROOT/scripts/batch_runner.sh" releasecheck

EXPECTED_RUNNER="$FAKE_CURRENT/scripts/run_batch_new_pipeline.py"
EXPECTED_PYTHON="$FAKE_SHARED/.venv/bin/python"
grep -Fxq "python=$EXPECTED_PYTHON" "$TMP_DIR/runner.args" \
  || fail "batch_runner 没有使用 releases 同级 shared/.venv 的 Python（旧 current/.venv 路径应在本场景失败）"
grep -Fq "$EXPECTED_RUNNER" "$TMP_DIR/runner.args" \
  || fail "batch_runner 没有执行 current release 内的 runner"
[[ "$(shasum -a 256 "$ROOT/scripts/run_batch_new_pipeline.py" | awk '{print $1}')" \
   == "$(shasum -a 256 "$EXPECTED_RUNNER" | awk '{print $1}')" ]] \
  || fail "current runner 内容哈希与待发布脚本不一致"
! grep -Fq 'test-service-token' "$TMP_DIR/runner.args" || fail "runner 记录泄漏服务令牌"
grep -Fxq 'token=present' "$TMP_DIR/runner.args" || fail "runner 未接收到受控环境令牌"
pass "current 无 .venv 时实际使用 shared Python，runner 路径和 SHA-256 均来自 current release，令牌未进记录"

# 令牌恢复的结构性路径：新建运行任务 → state 0600 + job_access_tokens → 重启恢复，
# 无/错 token 仍 404，终态后清除；该测试全程使用内嵌 HTTP stub。
DRIVER_OUT="$TMP_DIR/test_batch_driver.out"
python3 "$ROOT/tests/extra_cases/batch_driver.py" > "$DRIVER_OUT" || fail "batch driver 受控场景未全通过"
grep -Fq 'PASS s16 已记账拒答不重触发，继续下一篇' "$DRIVER_OUT" \
  || fail "缺少安全拒答跳过与批次续跑场景"
grep -Fq 's12 服务job令牌崩溃恢复、隔离与终态清除' "$DRIVER_OUT" \
  || fail "缺少崩溃恢复/0600/终态清除场景"
! grep -Fq 'stub-job-token-' "$DRIVER_OUT" || fail "普通测试输出泄漏 job token"
pass "受控 state 0600、恢复隔离、终态清除和无明文输出均通过"

echo 'release batch wiring isolation PASS'
