#!/bin/bash
# Every 5 minutes via com.waltersignal.kiwix-watchdog.
set -uo pipefail
source "$(dirname "$0")/health.sh" || exit 1
kiwix_config
STATE="$KDIR/.watchdog-fails"
mkdir -p "$KDIR/logs" || exit 1
exec >>"$KDIR/logs/watchdog.log" 2>&1
log() { echo "[$(date '+%F %T')] $*"; }

if ! kiwix_nas_mounted || ! kiwix_library_ready; then
  rm -f "$STATE"
  exit 0
fi
if kiwix_update_locked && kiwix_answers; then
  log "Updater holds the lock and server answers; skipping"
  rm -f "$STATE"
  exit 0
fi
if kiwix_healthy; then
  rm -f "$STATE"
  exit 0
fi

fails=0
[[ ! -f "$STATE" ]] || read -r fails <"$STATE"
[[ "$fails" == 1 ]] || fails=0
fails=$((fails + 1))
log "Health check failed ($fails)"
if (( fails == 2 )); then
  if kiwix_restart; then
    log "Restarted kiwix-serve"
    rm -f "$STATE"
    exit 0
  fi
  log "Server restart failed"
  exit 1
fi
echo "$fails" >"$STATE"
