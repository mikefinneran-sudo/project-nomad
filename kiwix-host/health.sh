#!/bin/bash
# Shared checks for the native Kiwix LaunchAgent.
export PATH="/opt/homebrew/bin:$PATH:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

kiwix_config() {
  KDIR="$HOME/kiwix"
  NAS_MOUNT="$HOME/NAS"
  DATA="$NAS_MOUNT/archives/project-nomad-data"
  LIBRARY="$KDIR/library-nas-native.xml"
  URL="http://localhost:8090"
}

kiwix_nas_mounted() {
  PYTHONPATH="$KDIR" python3 -B - "$DATA" "$NAS_MOUNT" <<'PY'
from pathlib import Path
import sys
from update_books import StopRun, check_mount

try:
    data, mount = map(Path, sys.argv[1:])
    check_mount(data.resolve(), mount)
except (OSError, StopRun) as exc:
    sys.exit(str(exc))
PY
}

kiwix_library_ready() {
  if [[ ! -s "$LIBRARY" ]]; then
    echo "Library is missing or empty: $LIBRARY"
    return 1
  fi
  PYTHONPATH="$KDIR" python3 -B - "$LIBRARY" <<'PY'
from pathlib import Path
import sys
from xml.etree.ElementTree import ParseError
from update_books import UpdateError, library_entries

try:
    if not library_entries(Path(sys.argv[1])):
        sys.exit(f"Library has no book paths: {sys.argv[1]}")
except (OSError, ParseError, UpdateError) as exc:
    sys.exit(str(exc))
PY
}

kiwix_update_locked() {
  [[ -f "$KDIR/.update-books.lock" ]] || return 1
  python3 -B - "$KDIR/.update-books.lock" <<'PY'
import fcntl
import sys

try:
    with open(sys.argv[1]) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    sys.exit(0)
sys.exit(1)
PY
}

kiwix_restart() {
  kiwix_nas_mounted && kiwix_library_ready &&
    launchctl kickstart -k "gui/$UID/com.waltersignal.kiwix-serve"
}

kiwix_answers() {
  curl -fsS -o /dev/null --max-time 60 "$URL/"
}

kiwix_healthy() {
  python3 - "$LIBRARY" "$URL" <<'PY'
import sys
from http.client import HTTPException
from urllib.parse import urljoin, urlsplit
from urllib.request import urlopen
import xml.etree.ElementTree as ET

library, server = sys.argv[1:]
atom = "{http://www.w3.org/2005/Atom}"
errors = (OSError, ValueError, HTTPException, ET.ParseError)
try:
    expected = sum(1 for _ in ET.parse(library).getroot().iter("book"))
    with urlopen(server + "/", timeout=60):
        pass
    with urlopen(server + "/catalog/v2/entries?count=-1", timeout=60) as response:
        entries = list(ET.fromstring(response.read()).iter(atom + "entry"))
except errors as exc:
    sys.exit(f"Health check failed: {exc}")

if not expected or 2 * len(entries) < expected:
    sys.exit(f"Health check failed: server lists {len(entries)} of {expected} books")

content = []
for entry in entries:
    for link in entry.findall(atom + "link"):
        if link.get("type") != "text/html":
            continue
        try:
            url = urljoin(server + "/", link.get("href", ""))
            parts = urlsplit(url)
            if parts.netloc == urlsplit(server).netloc and parts.path.startswith("/content/"):
                content.append(url)
        except ValueError:
            continue

if content:
    for index in dict.fromkeys((0, len(content) // 2, len(content) - 1)):
        try:
            with urlopen(content[index], timeout=60) as response:
                if response.status == 200:
                    sys.exit(0)
        except errors:
            continue
sys.exit("Health check failed: no sampled book opened with HTTP 200")
PY
}
