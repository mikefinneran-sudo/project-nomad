import contextlib
import fcntl
import hashlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
import xml.etree.ElementTree as ET

import build_kiwix_index as index
import update_books as updater


HERE = Path(__file__).resolve().parent
ATOM = "http://www.w3.org/2005/Atom"


def publisher(*books):
    return (f'<feed xmlns="{ATOM}">' + "".join(
        f'<entry><link type="application/x-zim" href="/zim/other/{name}" length="{len(data)}"/></entry>'
        for name, data in books
    ) + "</feed>").encode()


class Response(io.BytesIO):
    def __init__(self, body, status=200, headers=None, interrupt=False):
        super().__init__(body)
        self.status = status
        self.headers = headers or {}
        self.interrupt = interrupt

    def read1(self, count):
        if self.interrupt and self.tell():
            raise ConnectionResetError("connection dropped")
        return self.read(count if not self.interrupt else min(count, 3))


class UpdaterTest(unittest.TestCase):
    def setUp(self):
        self.context = contextlib.ExitStack()
        self.addCleanup(self.context.close)
        root = Path(self.context.enter_context(tempfile.TemporaryDirectory())).resolve()
        data = root / "NAS/data"
        self.folder = data / "other"
        self.folder.mkdir(parents=True)
        library = root / "kiwix/library-nas-native.xml"
        library.parent.mkdir()
        self.args = SimpleNamespace(
            data=data, mount=data.parent, library=library, state=library.with_name("updates.json"),
            server="http://unused:8090", only=[], check=False, manage=Path("fake-manage"),
        )
        self.old = self.folder / "manual_2026-01.zim"
        self.new = self.folder / "manual_2026-02.zim"
        self.payload = b"replacement"
        self.books = {self.new.name: self.payload}
        self.old.write_bytes(b"old")
        ET.ElementTree(ET.Element("library")).write(library)
        self.add_book(self.old, path="../NAS/data/other/" + self.old.name)
        self.events = []
        self.open_timeouts = []
        self.requests = []
        self.reject = set()
        self.unreadable = set()
        self.down = False
        self.context.enter_context(patch.object(updater, "MIN_CATALOG", 1))
        self.real_mount_check = updater.check_mount
        self.context.enter_context(patch.object(updater, "check_mount"))
        self.context.enter_context(patch.object(updater.shutil, "disk_usage", return_value=SimpleNamespace(free=10**12)))
        self.context.enter_context(patch.object(updater.subprocess, "run", side_effect=self.manage))
        self.context.enter_context(patch.object(updater, "urlopen", side_effect=self.request))
        self.context.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.context.enter_context(contextlib.redirect_stderr(io.StringIO()))

    def add_book(self, book, path=None, library=None):
        library = library or self.args.library
        tree = ET.parse(library)
        ET.SubElement(tree.getroot(), "book", id=book.stem, path=path or str(book))
        tree.write(library)

    def fetch(self, url):
        if url == updater.PUBLISHER:
            return publisher(*self.books.items())
        filename = url.rsplit("/", 1)[1].removesuffix(".sha256")
        return hashlib.sha256(self.books[filename]).hexdigest().encode() + b"  " + filename.encode()

    def request(self, request, timeout):
        self.assertEqual(timeout, 60)
        url = request.full_url
        self.requests.append((url, request.get_header("Range")))
        return Response(self.books[url.rsplit("/", 1)[1]])

    def manage(self, command, check):
        self.assertTrue(check)
        _, library, operation, value = command
        library = Path(library)
        self.assertEqual(library.parent, self.args.library.parent)
        backup = self.args.library.with_suffix(".xml.bak")
        self.assertEqual(backup.read_bytes(), self.args.library.read_bytes())
        self.events.append((operation, Path(value).name))
        if operation == "add":
            value = Path(value)
            if library != self.args.library:
                self.assertEqual(ET.parse(library).getroot().findall("book"), [])
            if value.name in self.reject:
                raise subprocess.CalledProcessError(1, command)
            self.add_book(value, library=library)
        else:
            self.assertTrue((self.folder / (value + ".zim")).exists())
            tree = ET.parse(library)
            for book in tree.getroot().findall("book"):
                if book.get("id") == value:
                    tree.getroot().remove(book)
            tree.write(library)

    def opens(self, server, name, timeout):
        self.events.append(("open", name))
        self.open_timeouts.append((name, timeout))
        return (not self.down and name not in self.unreadable
                and self.folder / name in updater.library_entries(self.args.library))

    def run_update(self):
        return updater.execute(self.args, fetch=self.fetch, opens=self.opens)

    def test_mirror_404_then_interrupted_primary_resumes_in_same_run(self):
        def request(request, timeout):
            url, byte_range = request.full_url, request.get_header("Range")
            self.requests.append((url, byte_range))
            if url.startswith(updater.MIRROR):
                raise HTTPError(url, 404, "missing", {}, None)
            if not byte_range:
                return Response(self.payload, interrupt=True)
            self.assertEqual(byte_range, "bytes=3-")
            size = len(self.payload)
            return Response(self.payload[3:], 206, {"Content-Range": f"bytes 3-{size - 1}/{size}"})

        with patch.object(updater, "urlopen", side_effect=request), patch.object(
            updater, "hash_file", wraps=updater.hash_file
        ) as hash_file:
            self.assertEqual(self.run_update(), 0)
            hash_file.assert_called_once_with(self.new.with_suffix(".zim.part"))
        self.assertEqual([byte_range for _, byte_range in self.requests], [None, None, "bytes=3-"])
        self.assertEqual(self.new.read_bytes(), self.payload)
        self.assertFalse(self.old.exists())
        self.assertEqual(self.events, [
            ("add", self.new.name), ("open", self.new.name), ("remove", self.old.stem),
        ])

    def test_previous_run_part_is_hashed_before_resuming(self):
        part = self.new.with_suffix(".zim.part")
        part.write_bytes(self.payload[:4])
        size = len(self.payload)

        def request(request, timeout):
            self.assertEqual(request.get_header("Range"), "bytes=4-")
            return Response(self.payload[4:], 206, {"Content-Range": f"bytes 4-{size - 1}/{size}"})

        with patch.object(updater, "urlopen", side_effect=request):
            self.assertEqual(self.run_update(), 0)
        self.assertFalse(part.exists())
        self.assertEqual(self.new.read_bytes(), self.payload)

    def test_complete_part_is_verified_without_another_download(self):
        self.new.with_suffix(".zim.part").write_bytes(self.payload)
        self.assertEqual(self.run_update(), 0)
        self.assertEqual(self.requests, [])
        self.assertEqual(self.new.read_bytes(), self.payload)

    def test_corrupt_checksum_never_registers_candidate(self):
        with patch.object(updater, "urlopen", side_effect=lambda *_args, **_kw: Response(b"x" * len(self.payload))):
            self.assertEqual(self.run_update(), 1)
        self.assertEqual(self.events, [])
        self.assertTrue(self.old.exists())
        self.assertFalse(self.new.exists())

    def test_space_reserve_excludes_remaining_download(self):
        with patch.object(updater.shutil, "disk_usage", return_value=SimpleNamespace(
            free=updater.SPACE_RESERVE + len(self.payload) - 1
        )):
            self.assertEqual(self.run_update(), 1)
        self.assertFalse(self.new.with_suffix(".zim.part").exists())
        self.assertEqual(self.events, [])

    def test_server_down_keeps_both_editions_and_stops(self):
        other_old = self.folder / "other_2026-01.zim"
        other_old.write_bytes(b"old")
        self.add_book(other_old)
        self.books["other_2026-02.zim"] = b"a larger replacement"
        original = self.args.library.read_bytes()
        self.down = True
        with self.assertRaisesRegex(updater.StopRun, "control"):
            self.run_update()
        self.assertNotEqual(self.args.library.read_bytes(), original)
        self.assertEqual(set(updater.library_entries(self.args.library)), {self.old, self.new, other_old})
        self.assertTrue(self.old.exists())
        self.assertTrue(self.new.exists())
        self.assertEqual(updater.read_state(self.args.state)["bad"], {})
        self.assertFalse(list(self.folder.glob("*.bad")))
        self.assertEqual(self.events, [
            ("add", self.new.name), ("open", self.new.name), ("open", self.old.name),
        ])
        self.assertEqual(self.open_timeouts, [(self.new.name, 300), (self.old.name, 60)])

        self.down = False
        self.assertEqual(self.run_update(), 0)
        self.assertFalse(self.old.exists())
        self.assertFalse(other_old.exists())

    def test_new_open_failure_with_healthy_control_quarantines(self):
        self.unreadable.add(self.new.name)
        self.assertEqual(self.run_update(), 1)
        self.assertEqual(self.events, [
            ("add", self.new.name), ("open", self.new.name), ("open", self.old.name),
            ("remove", self.new.stem),
        ])
        self.assertEqual(set(updater.library_entries(self.args.library)), {self.old})
        self.assertEqual(self.new.with_suffix(".zim.bad").read_bytes(), self.payload)

    def test_manage_rejection_allows_future_runs_and_superseded_bad_is_removed(self):
        self.reject.add(self.new.name)
        self.assertEqual(self.run_update(), 1)
        bad = self.new.with_suffix(".zim.bad")
        self.assertTrue(bad.exists())
        self.assertEqual(self.events, [
            ("add", self.new.name), ("add", self.old.name), ("open", self.old.name),
        ])
        self.events.clear()
        self.assertEqual(self.run_update(), 0)
        self.assertEqual(self.events, [])
        successor = self.new.with_name("manual_2026-03.zim")
        parts = [path.with_suffix(".zim.part") for path in (
            self.new, successor, self.folder / "other_2026-02.zim",
            self.folder / "manual_2026-04.zim",
        )]
        for part in parts:
            part.write_bytes(self.payload)
        self.books[successor.name] = self.payload
        self.requests.clear()
        self.assertEqual(self.run_update(), 0)
        self.assertEqual(self.requests, [])
        self.assertFalse(parts[0].exists())
        self.assertTrue(all(part.exists() for part in parts[2:]))
        self.assertFalse(bad.exists())
        self.assertFalse(self.old.exists())
        self.assertTrue(successor.exists())
        self.assertEqual(updater.read_state(self.args.state)["bad"], {})

    def test_manage_rejection_with_failed_control_keeps_candidate(self):
        self.reject.update((self.new.name, self.old.name))
        with self.assertRaisesRegex(updater.StopRun, "control"):
            self.run_update()
        self.assertTrue(self.new.exists())
        self.assertFalse(self.new.with_suffix(".zim.bad").exists())
        self.assertTrue(self.old.exists())
        self.assertEqual(self.events, [("add", self.new.name), ("add", self.old.name)])
        self.assertEqual(updater.read_state(self.args.state)["bad"], {})

    def test_manage_restores_backup_for_malformed_or_excessively_changed_library(self):
        original = self.args.library.read_bytes()
        for damaged in (b"<library>", b"<library><book/><book/><book/></library>"):
            with self.subTest(damaged=damaged):
                def corrupt(command, check):
                    Path(command[1]).write_bytes(damaged)
                    raise subprocess.CalledProcessError(1, command)

                with patch.object(updater.subprocess, "run", side_effect=corrupt):
                    with self.assertRaisesRegex(updater.StopRun, "Restored library backup"):
                        self.run_update()
                self.assertEqual(self.args.library.read_bytes(), original)
                self.assertEqual(self.args.library.with_suffix(".xml.bak").read_bytes(), original)
                self.assertTrue(self.old.exists())
                self.assertTrue(self.new.exists())

    def test_download_detects_partial_size_changes_and_keeps_old_during_nas_drop(self):
        part = self.new.with_suffix(".zim.part")
        part.write_bytes(b"xx")
        ranged = Response(self.payload[3:], 206, {"Content-Range": f"bytes 3-{len(self.payload)-1}/{len(self.payload)}"})
        volume = updater.Volume(self.args.data, self.args.mount)
        with patch.object(updater, "urlopen", return_value=ranged):
            with self.assertRaisesRegex(updater.UpdateError, "changed before resuming"):
                updater.stream(updater.PRIMARY, part, len(self.payload), 3, hashlib.sha256(b"xxx"), volume)
        self.assertEqual(part.read_bytes(), b"xx")
        part.unlink()

        class DroppedNAS(Response):
            def __exit__(response, *exc):
                part.unlink()
                updater.check_mount.side_effect = updater.StopRun("NAS disconnected")
                return super().__exit__(*exc)

        with patch.object(updater, "urlopen", return_value=DroppedNAS(self.payload)):
            with self.assertRaisesRegex(updater.StopRun, "NAS disconnected"):
                self.run_update()
        self.assertTrue(self.old.exists())
        self.assertEqual(set(updater.library_entries(self.args.library)), {self.old})
        self.assertFalse(self.new.exists())
        self.assertFalse(self.args.state.exists())

    def test_pending_verification_discards_corrupt_files_only_with_registered_old_edition(self):
        old_key = str(self.old.relative_to(self.args.data))
        pending = {old_key: {"filename": self.new.name, "size": len(self.payload),
                             "sha256": hashlib.sha256(self.payload).hexdigest()}}
        part = self.new.with_suffix(".zim.part")
        for existing in (part, self.new):
            with self.subTest(existing=existing):
                updater.write_state(self.args.state, {"pending": pending})
                part.write_bytes(b"corrupt")
                existing.write_bytes(b"corrupt")
                if existing == self.new:
                    self.add_book(self.new)
                self.assertEqual(self.run_update(), 1)
                self.assertFalse(self.new.exists())
                self.assertFalse(part.exists())
                self.assertEqual(set(updater.library_entries(self.args.library)), {self.old})
                state = updater.read_state(self.args.state)
                self.assertEqual(state["pending"], {})
                self.assertEqual(state["failed"], 1)
        updater.write_state(self.args.state, {"pending": pending})
        part.write_bytes(b"corrupt")
        self.old.unlink()
        with self.assertRaisesRegex(updater.StopRun, "registered control"):
            self.run_update()
        self.assertTrue(part.exists())
        self.assertEqual(updater.read_state(self.args.state)["pending"], pending)

    def test_missing_nas_leaves_library_untouched(self):
        before = self.args.library.read_bytes()
        with patch.object(updater, "check_mount", self.real_mount_check):
            with self.assertRaisesRegex(updater.StopRun, "NAS"):
                self.run_update()
        self.assertEqual(self.args.library.read_bytes(), before)
        self.assertEqual(self.events, [])
        self.assertFalse(self.args.state.exists())

    def test_unregistered_and_ted_books_are_not_selected(self):
        ted = self.folder / "ted_en_2026-01.zim"
        ted.write_bytes(b"old")
        self.books["ted_en_2026-02.zim"] = self.payload
        self.books["unlisted_2026-02.zim"] = self.payload
        (self.folder / "unlisted_2026-01.zim").write_bytes(b"old")
        self.assertEqual(self.run_update(), 0)
        self.assertTrue(ted.exists())
        self.assertEqual(self.events[0], ("add", self.new.name))
        self.assertEqual(len(self.events), 3)

    def test_index_hides_pending_new_edition_with_mixed_path_styles(self):
        books = [{"path": "../NAS/data/other/" + self.old.name}, {"path": str(self.new)}]
        state = {"pending": {"other/" + self.old.name: {"filename": self.new.name}}}
        self.assertEqual(index.hide_pending_duplicates(books, state, self.args.library, self.args.data), books[:1])


class ServerChecksTest(unittest.TestCase):
    def test_catalog_link_must_open_and_match_the_candidate(self):
        good = f'<feed xmlns="{ATOM}"><entry><link type="text/html" href="/content/book_2026-02/home"/></entry></feed>'
        server = "http://unused:8090"
        with patch.object(updater, "urlopen", side_effect=[Response(good.encode()), Response(b"", 500)]):
            with patch.object(updater.time, "monotonic", side_effect=[0, 0, 0, 1, 1]):
                self.assertFalse(updater.wait_for_book(server, "book_2026-02.zim", timeout=1))
        with patch.object(updater, "urlopen", side_effect=[Response(good.encode()), Response(b"page")]) as request:
            self.assertTrue(updater.wait_for_book(server, "book_2026-02.zim"))
            self.assertEqual(request.call_args.args[0], server + "/content/book_2026-02/home")


class ShellTest(unittest.TestCase):
    def setUp(self):
        self.context = contextlib.ExitStack()
        self.addCleanup(self.context.close)
        self.home = Path(self.context.enter_context(tempfile.TemporaryDirectory()))
        self.kiwix = self.home / "kiwix"
        self.kiwix.mkdir()
        self.library = self.kiwix / "library-nas-native.xml"
        self.library.write_text('<library><book id="1" path="/data/a.zim"/></library>')
        self.index = self.kiwix / "index.html"
        self.restart_pending = self.kiwix / ".index-restart-pending"
        self.trace = self.home / "trace"
        self.bin = self.home / "bin"
        self.bin.mkdir()
        bash_env = self.home / "bash-env"
        bash_env.write_text("""python3() { "$HOME/bin/python3" "$@"; }
curl() { "$HOME/bin/curl" "$@"; }
launchctl() { "$HOME/bin/launchctl" "$@"; }
""")
        self.env = {**os.environ, "HOME": str(self.home), "PATH": str(self.bin) + ":" + os.environ["PATH"],
                    "BASH_ENV": str(bash_env), "TRACE": str(self.trace), "BUILD_DATE": "2026-12-31",
                    "CHECKED_DATE": "2026-12-30"}
        self.stub("python3", fr"""#!{sys.executable}
import os, sys
from pathlib import Path
args = sys.argv[1:]
script = Path(args[1] if args[0] == '-u' else args[0]).name
body = sys.stdin.read() if '-' in args else ''
if 'check_mount' in body:
    task = 'nas'
elif 'library_entries' in body:
    task = 'library'
elif 'flock' in body:
    task = 'lock'
elif 'kiwix_healthy' in body or '/catalog/v2/entries' in body:
    task = 'health'
elif script == 'update_books.py':
    task = 'update'
elif script == 'build_kiwix_index.py':
    task = 'index'
    day = os.environ['BUILD_DATE']
    checked = os.environ['CHECKED_DATE']
    Path(args[args.index('--out') + 1]).write_text(
        f'<p> · built {{day}} · <a href="#appendix">INDEX</a> · All editions current, checked {{checked}}</p>\n'
        '<a href="/content/book">BOOK</a>\n'
    )
else:
    sys.exit('unexpected Python call')
with open(os.environ['TRACE'], 'a') as trace:
    print(task, file=trace)
sys.exit(int(os.environ.get(task.upper() + '_EXIT', '0')))
""")
        self.stub("launchctl", """#!/bin/bash
[[ "$*" == "kickstart -k gui/$UID/com.waltersignal.kiwix-serve" ]] || exit 9
echo restart >>"$TRACE"
exit "${RESTART_EXIT:-0}"
""")
        self.stub("curl", """#!/bin/bash
[[ "$*" == *"--max-time 60"* ]] || exit 9
case "${@: -1}" in
  */content/book) echo link >>"$TRACE"; echo "${LINK_CODE:-200}" ;;
  */) [[ -z "${EXPECT_PENDING:-}" || -f "$HOME/kiwix/.index-restart-pending" ]] || exit 9
      echo answers >>"$TRACE"; exit "${ANSWERS_EXIT:-0}" ;;
  *) exit 9 ;;
esac
""")

    def stub(self, name, script):
        path = self.bin / name
        path.write_text(script)
        path.chmod(0o755)

    def script(self, filename, status=0, **env):
        self.trace.write_text("")
        result = subprocess.run(
            ["/bin/bash", str(HERE / filename)], env={**self.env, **env},
            capture_output=True, text=True, timeout=10,
        )
        trace = self.trace.read_text().splitlines()
        self.assertEqual(result.returncode, status, (result.stderr, trace))
        return trace

    def test_nightly_ignores_both_dates_and_retries_a_pending_index_restart(self):
        self.assertEqual(self.script("nightly.sh", 1, RESTART_EXIT="1"), [
            "nas", "library", "health", "update", "library", "index",
            "nas", "library", "restart",
        ])
        self.assertTrue(self.restart_pending.exists())
        self.assertEqual(self.script("nightly.sh", BUILD_DATE="2027-01-01", CHECKED_DATE="2026-12-31",
                                     EXPECT_PENDING="1"), [
            "nas", "library", "health", "update", "library", "index",
            "nas", "library", "restart", "answers", "link",
        ])
        self.assertFalse(self.restart_pending.exists())
        self.assertEqual(self.script("nightly.sh", BUILD_DATE="2027-01-02", CHECKED_DATE="2027-01-01"), [
            "nas", "library", "health", "update", "library", "index", "link",
        ])
        self.assertIn("built 2026-12-31", self.index.read_text())
        self.assertIn("checked 2026-12-30", self.index.read_text())

    def test_nightly_exits_for_unhealthy_server_and_link_failure(self):
        self.assertEqual(self.script("nightly.sh", 1, HEALTH_EXIT="1"), ["nas", "library", "health"])
        self.script("nightly.sh")
        self.assertEqual(self.script("nightly.sh", 1, LINK_CODE="500")[-1], "link")
        self.assertNotIn("restart", self.trace.read_text())

    def test_scripts_skip_restart_when_nas_missing_or_library_empty(self):
        before = self.library.read_bytes()
        self.assertEqual(self.script("nightly.sh", 1, NAS_EXIT="1"), ["nas"])
        self.assertEqual(self.script("watchdog.sh", NAS_EXIT="1"), ["nas"])
        self.assertEqual(self.library.read_bytes(), before)
        for missing in (False, True):
            if missing:
                self.library.unlink()
            else:
                self.library.write_bytes(b"")
            self.assertEqual(self.script("nightly.sh", 1), ["nas"])
            self.assertEqual(self.script("watchdog.sh"), ["nas"])
        self.assertIn("Library is missing or empty", (self.kiwix / "logs/nightly.log").read_text())

    def test_watchdog_restarts_on_second_failure_and_skips_live_update(self):
        self.assertEqual(self.script("watchdog.sh", HEALTH_EXIT="1"), ["nas", "library", "health"])
        self.assertEqual(self.script("watchdog.sh", HEALTH_EXIT="1"), [
            "nas", "library", "health", "nas", "library", "restart",
        ])
        self.assertFalse((self.kiwix / ".watchdog-fails").exists())
        (self.kiwix / ".update-books.lock").touch()
        self.assertEqual(self.script("watchdog.sh"), ["nas", "library", "lock", "answers"])
        self.assertEqual(self.script("watchdog.sh", ANSWERS_EXIT="1", HEALTH_EXIT="1"), [
            "nas", "library", "lock", "answers", "health",
        ])

    def test_watchdog_lock_probe_uses_the_updater_flock(self):
        command = ["/bin/bash", "-c", 'source "$1"; kiwix_config; kiwix_update_locked',
                   "lock-test", str(HERE / "health.sh")]
        env = {**self.env, "PATH": os.environ["PATH"]}
        del env["BASH_ENV"]
        with (self.kiwix / ".update-books.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(subprocess.run(command, env=env, timeout=10).returncode, 0)
        self.assertEqual(subprocess.run(command, env=env, timeout=10).returncode, 1)

    def test_health_fails_when_catalog_lists_books_but_pages_fail(self):
        self.stub("python3", fr"""#!{sys.executable}
import io, sys, urllib.error, urllib.request
def fake_open(url, timeout):
    assert timeout == 60
    if '/content/' in url:
        raise urllib.error.HTTPError(url, 500, 'unreadable book', None, None)
    response = io.BytesIO(b'<feed xmlns="{ATOM}"><entry><link type="text/html" href="/content/book/main"/></entry></feed>')
    response.status = 200
    return response
urllib.request.urlopen = fake_open
sys.argv.pop(1)
exec(sys.stdin.read())
""")
        result = subprocess.run(
            ["/bin/bash", "-c", 'source "$1"; kiwix_config; kiwix_healthy', "health-test",
             str(HERE / "health.sh")],
            env=self.env, capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("no sampled book opened with HTTP 200", result.stderr)
