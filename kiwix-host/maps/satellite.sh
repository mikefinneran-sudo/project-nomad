#!/bin/bash
# One-time Nomad additions (Mike, 2027-01-01), one at a time, home first. Slow by day so the library stays usable.
set -uo pipefail
export PATH="/opt/homebrew/bin:$HOME/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
K="$HOME/kiwix"; D="$HOME/NAS/archives/project-nomad-data"; M="$D/maps"; LIB="$K/library-nas-native.xml"
rate() { h=$((10#$(date +%H))); [ $h -ge 7 ] && [ $h -lt 23 ] && echo 5M || echo 0; }
add() { until mkdir "$K/add/.lock" 2>/dev/null; do sleep 2; done; grep -qF "$(basename "$1")" "$LIB" || { "$K/bin382/kiwix-manage" "$LIB" add "$1" && echo "$(date +%T) ADDED $(basename "$1")"; }; rmdir "$K/add/.lock"; }
dl() { # folder, file, url, checksum
  [ -f "$1/$2" ] || { aria2c -c -x 8 -s 8 -k 4M --file-allocation=none --max-tries=0 --retry-wait=20 --max-overall-download-limit="$(rate)" \
    --summary-interval=900 --console-log-level=warn --checksum="$4" -d "$1" -o "$2.part" "$3" && mv "$1/$2.part" "$1/$2" || { echo "FAILED $2"; return 1; }; }
  add "$1/$2"; }
sz() { dl "$M" "$2" "https://archive.org/download/streetzim-$1/$2" "sha-1=$3"; }
kx() { s=$(curl -fsSL --retry 5 "https://download.kiwix.org/zim/$2/$3.sha256" | cut -d' ' -f1); [ -n "$s" ] && dl "$1" "$3" "https://download.kiwix.org/zim/$2/$3" "sha-256=$s" || echo "FAILED $3"; }
topo() { F=$(ls "$M"/usgs-topo-$2_en_all_*.zim 2>/dev/null | tail -1)
  [ -n "$F" ] || { uv run --with libzim --with pillow python "$K/add/topo.py" "$M" "$1" || { echo "FAILED $2"; return 1; }; F=$(ls "$M"/usgs-topo-$2_en_all_*.zim | tail -1); }; add "$F"; }
sz midwest-us osm-midwest-us-2026-10-25b.zim f7e3e14141e5ee0f6cdc1655bdab47818e08dc2b
sz united-states osm-united-states-2026-11-05.zim 1c8b919c63ac5999fb9394e66d9c6cb5f0fe8103
sz alaska osm-alaska-2026-09-26.zim f956a83e1cbd8df7679d4af99fec0c081b8993e0
sz hawaii osm-hawaii-2026-10-26b.zim c4afced6002f53a31f1aa04c18d446508e7f8fbd
sz central-america-caribbean osm-central-america-caribbean-2026-10-27b.zim 337f6dd972cb2106cebd23a0a8462cc4209b227f
sz canada osm-canada-2026-10-24b.zim 4c9bf58295356cdf6641203fcbcc6a9a8fafa1b7
echo "ALL FINISHED"
