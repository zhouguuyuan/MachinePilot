#!/usr/bin/env bash
# Only sudo in a real terminal reads passwords; never repeat completed initial reclamation.
set -euo pipefail
umask 077
MODE="${1:-system-install}"
case "$MODE" in
  system-install) RESULT_BASE=system-terminal;;
  system-finish) RESULT_BASE=system-finish-terminal;;
  *) printf 'Only system-install or system-finish is allowed.\n' >&2; exit 64;;
esac
STATE="${TC_STATE:-${XDG_STATE_HOME:-$HOME/.local/state}/machinepilot/clean}"
MACH="$HOME/.local/bin/mach"
[[ -x "$MACH" ]] || { printf 'Install the unified mach entry point first.\n' >&2; exit 1; }
mkdir -p "$STATE"
finish() {
  rc=$?
  trap - EXIT
  /usr/bin/python3 -I - "$STATE/$RESULT_BASE-result.json" "$rc" <<'PY'
import json,os,sys,tempfile,time
from pathlib import Path
path=Path(sys.argv[1]); fd,name=tempfile.mkstemp(dir=path.parent,prefix='.system-terminal-')
with os.fdopen(fd,'w') as stream:
    json.dump({'at':time.time(),'returncode':int(sys.argv[2]),'status':'success' if sys.argv[2]=='0' else 'failed'},stream)
    stream.flush();os.fsync(stream.fileno())
os.replace(name,path)
PY
  printf '\nExit code: %s; result saved to %s\n' "$rc" "$STATE/$RESULT_BASE-result.json"
  exit "$rc"
}
trap finish EXIT
printf 'MachinePilot system maintenance: enter sudo passwords only in this real terminal.\n'
if [[ "$MODE" == system-finish ]]; then
  printf 'Repair status-read permissions and inventory read-only, without repeating initial reclamation.\n'
else
  printf 'Initial installation configures native log limits and runs registered one-time reclamation; existing installations must not repeat it.\n'
fi
/usr/bin/sudo -v
ARGS=()
if [[ -n "${MACH_HOME:-}" ]]; then ARGS+=(--home "$MACH_HOME"); fi
"$MACH" "${ARGS[@]}" clean "$MODE" 2>&1 | /usr/bin/tee "$STATE/$RESULT_BASE.log"
