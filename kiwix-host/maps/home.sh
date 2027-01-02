#!/bin/bash
# One-time Nomad additions (Mike, 2027-01-01), one at a time, home first. Slow by day so the library stays usable.
set -uo pipefail
export PATH="/opt/homebrew/bin:$HOME/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
K="$HOME/kiwix"; D="$HOME/NAS/archives/project-nomad-data"; M="$D/maps"; LIB="$K/library-nas-native.xml"
rate() { h=$((10#$(date +%H))); [ $h -ge 7 ] && [ $h -lt 23 ] && echo 5M || echo 0; }
add() { until mkdir "$K/add/.lock" 2>/dev/null; do sleep 2; done; grep -qF "$(basename "$1")" "$LIB" || { "$K/bin382/kiwix-manage" "$LIB" add "$1" && echo "$(date +%T) ADDED $(basename "$1")"; }; rmdir "$K/add/.lock"; }
dl() { # folder, file, url, checksum
  [ -f "$1/$2" ] || { aria2c -c -x 8 -s 8 -k 4M --file-allocation=none --max-tries=0 --retry-wait=20 --max-overall-download-limit="$(rate)" \
    --summary-interval=900 --console-log-level=warn --checksum="$4" -d "$1" -o "$2.part" $3 && mv "$1/$2.part" "$1/$2" || { echo "FAILED $2"; return 1; }; }
  add "$1/$2"; }
sz() { dl "$M" "$2" "https://archive.org/download/streetzim-$1/$2" "sha-1=$3"; }
kx() { # aria2 asked the main site directly gets an index file, so hand it the mirror addresses
  local b="https://download.kiwix.org/zim/$2/$3" s u
  s=$(curl -fsSL --retry 5 "$b.sha256" | cut -d' ' -f1); u=$(curl -fsSL --retry 5 "$b.meta4" | sed -n 's/.*<url [^>]*>\(https[^<]*\)<.*/\1/p' | head -4)
  [ -n "$s" ] && [ -n "$u" ] && dl "$1" "$3" "$u" "sha-256=$s" || echo "FAILED $3"; }
topo() { F=$(ls "$M"/usgs-topo-$2_en_all_*.zim 2>/dev/null | tail -1)
  [ -n "$F" ] || { uv run --with libzim --with pillow python "$K/add/topo.py" "$M" "$1" || { echo "FAILED $2"; return 1; }; F=$(ls "$M"/usgs-topo-$2_en_all_*.zim | tail -1); }; add "$F"; }
topo IN indiana
rm -f "$M/maps_en_united-states-of-america_2026-06.zim.1.part"
kx "$M" maps maps_en_united-states-of-america_2026-06.zim
V=field-manual-vault_eng_2026-11.zim; T="$D/survival/T.Rex Arms Field Manual Vault ZIM"
[ -f "$D/survival/$V" ] || { aria2c --seed-time=0 --file-allocation=none --max-overall-download-limit="$(rate)" --summary-interval=900 --console-log-level=warn -d "$D/survival" "$K/add/vault.torrent" \
  && [ "$(shasum -a 256 "$T/$V" | cut -d' ' -f1)" = ee57efcfdbe2bc9c6527d2ba4a5e8110a23d3cbb71825d096364dcaa7d518397 ] && mv "$T/$V" "$D/survival/$V" && rmdir "$T"; }
[ -f "$D/survival/$V" ] && add "$D/survival/$V" || echo "FAILED $V"
topo OH ohio; topo MI michigan
topo IL illinois; topo KY kentucky
kx "$M" maps maps_en_all_2026-06.zim
echo "ALL FINISHED"
