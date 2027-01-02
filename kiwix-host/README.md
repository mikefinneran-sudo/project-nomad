# Kiwix library host on the Mac mini

Native arm64 Kiwix Tools **3.8.2** serves the NAS library at
http://192.168.68.174:8090. The SMB data lives at
`~/NAS/archives/project-nomad-data/<folder>/*.zim`. The mini keeps the binaries,
library XML, index, update state, and logs in `~/kiwix`.

Docker could list the SMB files but returned error 9 when reading them.
Native 3.8.2 opened all 55 books on the NAS. Kiwix Tools 4.0 refused the
existing library XML, so keep both binaries on 3.8.2.

| Path | Purpose |
| --- | --- |
| `~/kiwix/bin382/kiwix-serve` | Native server run by `com.waltersignal.kiwix-serve` on port 8090 |
| `~/kiwix/bin382/kiwix-manage` | Adds and removes entries in the native library |
| `~/kiwix/library-nas-native.xml` | Curated book list with absolute paths or paths relative to `~/kiwix` |
| `~/kiwix/index.html` | Front page, built from `front.html` and `photos/`; links refresh from the live catalog |
| `~/kiwix/updates.json` | Pending replacements, quarantined editions, and the last check |
| `~/kiwix/logs/` | Server, nightly, and watchdog logs |

## Install on the mini

1. Mount the Nomad SMB share under `~/NAS` and confirm that it contains
   `archives/project-nomad-data`. Keep the ZIMs in their existing NAS folders.
2. Use the existing arm64 Kiwix Tools 3.8.2 bundle, or obtain the macOS arm64
   3.8.2 release from the [Kiwix Tools release directory](https://download.kiwix.org/release/kiwix-tools/).
   Extract the release and put `kiwix-serve`, `kiwix-manage`, and any runtime
   files shipped with the binaries under `~/kiwix/bin382`. Confirm the version
   with `~/kiwix/bin382/kiwix-serve --version`.
3. On the mini, run the following from the repository root.

   ```bash
   mkdir -p ~/kiwix/bin382 ~/kiwix/logs ~/Library/LaunchAgents
   cp kiwix-host/{health,nightly,watchdog}.sh ~/kiwix/
   cp kiwix-host/{update_books,build_kiwix_index}.py kiwix-host/front.html ~/kiwix/
   cp -R kiwix-host/photos ~/kiwix/
   cp kiwix-host/com.waltersignal.kiwix-*.plist ~/Library/LaunchAgents/
   ```

4. Keep the existing `~/kiwix/library-nas-native.xml` and `~/kiwix/index.html`.
   For a fresh library, add each selected NAS book by explicit path and leave
   TED books out. The command format is
   `~/kiwix/bin382/kiwix-manage ~/kiwix/library-nas-native.xml add /absolute/path/to/book.zim`.
   Create a starter `index.html` before starting the server if there is no
   existing copy.
5. Install Python 3.9 or newer on the launch scripts' PATH. The plist paths
   use the mini's `waltersignal2` account. Adjust the absolute paths if
   installing under a different account. Load the native server and the two
   existing maintenance agents from the logged-in account. If replacing loaded
   plist definitions, boot them out first.

   ```bash
   for job in kiwix-serve kiwix-watchdog kiwix-nightly; do
     launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.waltersignal.$job.plist"
   done
   ```

The server can take up to 40 seconds to answer after launch. Health and book
checks use a 60-second timeout because initial reads over SMB are slow. Nightly
maintenance runs at 02:30. It checks the mount and server, updates editions,
rebuilds the index, restarts for an index content change, and checks book links.
The watchdog checks every five minutes and restarts after two consecutive
failures. Both scripts guard against a missing or empty library.

## Check and update editions

```bash
python3 ~/kiwix/update_books.py --check
python3 ~/kiwix/update_books.py --only BOOK_NAME
```

Use the filename prefix before the edition date as `BOOK_NAME`. Repeat
`--only` to select multiple titles. The updater uses the XML to select books and
handles one edition at a time, smallest first. It reserves 100 GB of free space
on the NAS and streams into `<file>.zim.part` in the book's folder. It resumes by
byte range, checks the publisher's byte count and SHA-256, and renames the part
in place. If the mirror lacks a file, the updater tries `download.kiwix.org`.

The updater retires the old edition after the verified replacement returns
HTTP 200. If adding or opening a replacement fails, it opens the old edition
as a control. A successful control allows quarantine as `.zim.bad`. A failed
control stops the run with both copies preserved for the next attempt.
A newer publisher edition clears the superseded quarantine.

## Maps and manuals added 2027-01

`maps/` holds the one-time jobs that added them. Live copies run from `~/kiwix/add`.

- `topo.py OUTDIR STATE [LIMIT]` builds one book per state (IN, OH, MI, IL, KY) from
  the USGS US Topo index, expected at `usgs/ustopo_current.csv` beside the script.
  `topo.html` is the page inside each book. Needs `libzim` and `pillow`.
- `home.sh` and `satellite.sh` download and add the rest; `start.py` runs them from
  launchd under the Python that may read the NAS.
- `zim_swap_page.py FILE PAGE SAVE` replaces a book's front page in place (Python
  3.14). Run `zim_checksum.py FILE` afterwards, or the book fails verification.
