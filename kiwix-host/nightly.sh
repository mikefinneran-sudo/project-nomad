#!/bin/bash
# Nightly maintenance via com.waltersignal.kiwix-nightly.
set -uo pipefail
source "$(dirname "$0")/health.sh" || exit 1
kiwix_config
mkdir -p "$KDIR/logs" || exit 1
exec >>"$KDIR/logs/nightly.log" 2>&1
log() { echo "[$(date '+%F %T')] $*"; }

restart_pending="$KDIR/.index-restart-pending"
restart_index() {
  log "Loading the rebuilt index"
  kiwix_restart || { log "Server restart failed"; exit 1; }
  local deadline=$((SECONDS + 60))
  until kiwix_answers; do
    if (( SECONDS >= deadline )); then
      log "Server did not answer after index restart"
      exit 1
    fi
    sleep 2
  done
  rm -f "$restart_pending" || exit 1
}

log "=== nightly start"
kiwix_nas_mounted || { log "NAS unavailable; skipping"; exit 1; }
kiwix_library_ready || exit 1
if ! kiwix_healthy; then
  [[ -f "$restart_pending" ]] && restart_index && kiwix_healthy ||
    { log "Server unhealthy; skipping update"; exit 1; }
fi

status=0
if ! python3 -u "$KDIR/update_books.py" --library "$LIBRARY" --data "$DATA" --server "$URL"; then
  log "Edition update failed"
  status=1
fi
kiwix_library_ready || exit 1

index_tmp=$(mktemp "$KDIR/.index.XXXXXX") || exit 1
trap 'rm -f "$index_tmp"' EXIT
if ! python3 "$KDIR/build_kiwix_index.py" --library "$LIBRARY" --server "$URL" \
    --out "$index_tmp" --updates "$KDIR/updates.json"; then
  log "Index rebuild failed"
  exit 1
fi

without_build_date() {
  sed -E -e 's/( · built )[0-9]{4}-[0-9]{2}-[0-9]{2}( · <a href="#appendix">)/\1\2/' \
    -e 's/(, checked )[0-9]{4}-[0-9]{2}-[0-9]{2}(<\/p>)/\1\2/' "$1"
}

if [[ ! -f "$KDIR/index.html" ]] ||
    ! cmp -s <(without_build_date "$index_tmp") <(without_build_date "$KDIR/index.html"); then
  chmod 644 "$index_tmp" && touch "$restart_pending" && mv -f "$index_tmp" "$KDIR/index.html" ||
    { log "Could not publish the rebuilt index"; exit 1; }
fi
if [[ -f "$restart_pending" ]]; then
  restart_index
fi

ok=0
bad=0
while IFS= read -r path; do
  if code=$(curl -sS -o /dev/null -L --max-time 60 -w '%{http_code}' "$URL$path") &&
      [[ "$code" == 200 ]]; then
    ok=$((ok + 1))
  else
    bad=$((bad + 1))
    log "LINK $code $path"
  fi
done < <(grep -oE 'href="/content/[^"]+"' "$KDIR/index.html" | sed 's/href="//; s/"$//' | sort -u)
log "LINKS ok=$ok bad=$bad"
if (( bad > 0 || ok == 0 )); then status=1; fi
log "=== nightly done"
exit "$status"
