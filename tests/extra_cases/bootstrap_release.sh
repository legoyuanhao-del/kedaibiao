#!/usr/bin/env bash
# EA-19 首发纯隔离演练：临时 systemd/curl，绝不接触本机服务或 /etc。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"; T="$(mkdir -p "$BILIUP_TEST_REPORT_DIR"; mktemp -d "$BILIUP_TEST_REPORT_DIR/bootstrap.XXXXXX")"; trap 'rm -rf "$T"' EXIT

printf "isolated-test-password\n" >"${TMP:-$T}/restic-password"
chmod 600 "${TMP:-$T}/restic-password"
export RESTIC_PASSWORD_FILE="${TMP:-$T}/restic-password" BILI_RESTIC_REPOSITORY="${TMP:-$T}/restic-repository"
"${BILI_RESTIC_BIN:-restic}" -r "$BILI_RESTIC_REPOSITORY" init >/dev/null
OLD="$T/legacy"; RR="$T/releases"; NEW="$RR/releases/first"; SYSD="$T/systemd"; BIN="$T/bin"; BAK="$T/backups"
mkdir -p "$OLD/.venv/bin" "$OLD/data" "$OLD/config" "$NEW/web" "$NEW/server/app" "$NEW/scripts" "$NEW/deploy/systemd" "$SYSD/bili-learning-hub.service.d" "$BIN" "$BAK"
ln -s "$(command -v python3)" "$OLD/.venv/bin/python"
"$OLD/.venv/bin/python" - "$OLD/data/app.db" "$OLD/data/llm_calls.db" <<'PY'
import sqlite3,sys
for p in sys.argv[1:]:
 with sqlite3.connect(p) as db: db.execute('create table jobs (status text)')
PY
python3 - "$NEW/web/package.json" <<'PYFIX'
import json,sys
from pathlib import Path
Path(sys.argv[1]).write_text(json.dumps({'name':'bootstrap-fixture','version':'1.0.0','scripts':{'build':"node -e \"require('fs').mkdirSync('dist',{recursive:true});require('fs').writeFileSync('dist/index.html','bootstrap fixture')\""}}))
PYFIX
printf '{"name":"bootstrap-fixture","lockfileVersion":3,"requires":true,"packages":{}}\n' >"$NEW/web/package-lock.json"
cp "$ROOT/scripts/backup_db.sh" "$ROOT/scripts/verify_backup_restore.sh" "$ROOT/scripts/restic_backup.py" "$ROOT/scripts/shared_build.py" "$ROOT/scripts/release_assets.py" "$ROOT/scripts/manage_release_assets.sh" "$NEW/scripts/"; chmod +x "$NEW/scripts/"*.sh
cp "$ROOT/deploy/systemd/bili-worker.service" "$NEW/deploy/systemd/"
printf '[Service]\nWorkingDirectory=/legacy/server\n' >"$SYSD/bili-learning-hub.service"; printf '[Service]\nWorkingDirectory=/legacy/server\n' >"$SYSD/bili-worker.service"
# 真实线上已有同类后置覆盖；zz- 命名必须保证发布配置排在它后面。
printf '[Service]\nExecStart=\nExecStart=/legacy/.venv/bin/uvicorn old\n' >"$SYSD/bili-learning-hub.service.d/workers.conf"
printf 'BILI_MAINTENANCE_TOKEN=test-secret\n' >"$T/release.env"; chmod 600 "$T/release.env"
test -r "$T/release.env" || { echo '❌ 发布用户必须能读 0600 secret'; exit 1; }
printf '#!/bin/sh\nprintf "%%s\\n" "$*" >>"%s/systemctl.log"\nif [ "$1" = show ]; then case "$*" in *ExecStart*) printf "%s/shared/.venv/bin/uvicorn app.main:app --port 18765\\n";; *) printf "%s/current/server\\n";; esac; fi\nexit 0\n' "$T" "$RR" "$RR" >"$BIN/systemctl"; chmod +x "$BIN/systemctl"
printf '#!/bin/sh\nexit 0\n' >"$BIN/curl"; chmod +x "$BIN/curl"
WEB_CMD="$OLD/.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 18765 --workers 2"
EXPECTED_CMD="$RR/shared/.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 18765 --workers 2"
common=(env BILI_BOOTSTRAP_LOCAL=1 BILI_SYSTEMCTL_BIN="$BIN/systemctl" BILI_SYSTEMD_DIR="$SYSD" BILI_RELEASE_ROOT="$RR" BILI_LEGACY_DIR="$OLD" BILI_BACKUP_ROOT="$BAK" BILI_CODE_ARCHIVE_ROOT="$T/code-archives" BILI_RELEASE_ENV_FILE="$T/release.env" BILI_BOOTSTRAP_WEB_EXECSTART="$WEB_CMD" BILI_CURL_BIN="$BIN/curl")
echo '[1/4] 成功：shared 软链、完整恢复集、unit/drop-in、current 和 health/token 都完成'
"${common[@]}" bash "$ROOT/scripts/bootstrap_release.sh" --release-dir "$NEW" >/dev/null
[[ "$(readlink "$RR/current")" == "$NEW" && "$(readlink "$RR/shared/data")" == "$OLD/data" && "$(readlink "$NEW/data")" == "$RR/shared/data" ]]
[[ -f "$SYSD/bili-learning-hub.service.d/zz-release-path.conf" && -f "$BAK"/*/.complete.json ]]
python3 - "$BAK" "$BILI_RESTIC_REPOSITORY" "${BILI_RESTIC_BIN:-restic}" <<'PYPIN'
import json,subprocess,sys
from pathlib import Path
refs=[json.loads(p.read_text()) for p in Path(sys.argv[1]).glob('*/snapshot.json')]
assert len(refs)==1 and refs[0]['kind']=='release' and refs[0]['pinned'] is True,refs
snapshots=json.loads(subprocess.check_output([sys.argv[3],'-r',sys.argv[2],'snapshots','--json'],text=True))
match=[s for s in snapshots if s['id']==refs[0]['snapshot_id']]
assert len(match)==1 and {'release','pinned'}<=set(match[0]['tags']),match
assert any({'biliup-code-assets','code','pinned'}<=set(s.get('tags',[])) for s in snapshots),snapshots
print('bootstrap恢复快照：release+pinned，不能被daily滚动淘汰')
PYPIN
grep -q 'EnvironmentFile=' "$SYSD/bili-learning-hub.service.d/zz-release-path.conf"
grep -Fx "ExecStart=$EXPECTED_CMD" "$SYSD/bili-learning-hub.service.d/zz-release-path.conf"
test -f "$RR/bootstrap-unit-backup/bili-learning-hub.service.d/workers.conf"
# 与生产探测值同构的绝对命令，防止将来又以 /bin/true 假夹具掩盖路径替换错误。
REAL_OLD='/home/ubuntu/bili-learning-hub/.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 18765 --workers 2'
REAL_NEW='/home/ubuntu/bili-learning-hub-releases/shared/.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 18765 --workers 2'
[[ "${REAL_NEW}" == '/home/ubuntu/bili-learning-hub-releases/shared/.venv/bin/uvicorn'"${REAL_OLD#'/home/ubuntu/bili-learning-hub/.venv/bin/uvicorn'}" ]]
echo '[2/4] 构建失败：不应停服务或切换'
BAD="$RR/releases/bad"; cp -a "$NEW" "$BAD"; rm -f "$BAD/data" "$BAD/config" "$BAD/.venv"; printf '{"scripts":{"build":"false"}}\n' >"$BAD/web/package.json"
set +e; "${common[@]}" bash "$ROOT/scripts/bootstrap_release.sh" --release-dir "$BAD" >/dev/null 2>&1; rc=$?; set -e
[[ $rc -ne 0 && "$(readlink "$RR/current")" == "$NEW" ]] || exit 1
echo '[3/4] 停机后备份失败：恢复 legacy current 与原 unit'
FAIL="$RR/releases/fail"; cp -a "$NEW" "$FAIL"; rm -f "$FAIL/data" "$FAIL/config" "$FAIL/.venv"; printf '#!/bin/sh\necho invoked >"%s"\nexit 1\n' "$T/failed-backup-invoked" >"$FAIL/scripts/backup_db.sh"; chmod +x "$FAIL/scripts/backup_db.sh"
set +e; "${common[@]}" bash "$ROOT/scripts/bootstrap_release.sh" --release-dir "$FAIL" >/dev/null 2>&1; rc=$?; set -e
[[ $rc -ne 0 && "$(readlink "$RR/current")" == "$NEW" ]] || exit 1
[[ -f "$T/failed-backup-invoked" ]] || { echo '失败备份未实际执行，不能冒充停机后验证'; exit 1; }
echo '[4/4] secret 非0600：停机前 fail-closed'
chmod 644 "$T/release.env"; set +e; "${common[@]}" bash "$ROOT/scripts/bootstrap_release.sh" --release-dir "$FAIL" >/dev/null 2>&1; rc=$?; set -e
[[ $rc -ne 0 ]] || exit 1
echo 'EA-19 bootstrap isolation PASS'
