#!/usr/bin/env python3
"""Check for and install newer Kiwix editions without retiring a working copy."""

import argparse
from dataclasses import dataclass
from datetime import date
import fcntl
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.parse import quote, unquote, urljoin, urlsplit
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

ATOM = "{http://www.w3.org/2005/Atom}"
CATALOG_PATH = "/catalog/v2/entries?count=-1"
PUBLISHER = "https://library.kiwix.org" + CATALOG_PATH
PRIMARY = "https://download.kiwix.org/zim/"
MIRROR = "https://ftpmirror.your.org/pub/kiwix/zim/"
ALIASES = {
    "fas-military-medicine_en": "irp.fas.org_en_military-medicine",
    "project-fuel_en": "project-fuel_en_all",
}
EDITION = re.compile(r"(.+)_(\d{4}-(?:0[1-9]|1[0-2])[a-z]?)\.zim")
MIN_CATALOG = 1000
GB = 10**9
SPACE_RESERVE = 100 * GB
BLOCK_SIZE = 1024 * 1024
NETWORK_ERRORS = (OSError, ValueError, HTTPException, ET.ParseError)
TED = re.compile(r"^ted(?:x)?(?:[_.-]|$)", re.IGNORECASE)


class UpdateError(Exception):
    pass


class StopRun(UpdateError):
    pass


BOOK_ERRORS = (UpdateError, subprocess.CalledProcessError) + NETWORK_ERRORS


@dataclass(frozen=True)
class Edition:
    filename: str
    directory: str
    size: int

    @property
    def source(self):
        return quote(self.directory, safe="") + "/" + quote(self.filename, safe="")


def edition_key(filename):
    match = EDITION.fullmatch(filename)
    if match and not TED.match(match[1]):
        name, version = match.groups()
        return ALIASES.get(name, name), version
    return None


def revision(filename):
    name, version = EDITION.fullmatch(filename).groups()
    return name not in ALIASES, version


def fetch_bytes(url):
    with urlopen(url, timeout=60) as response:
        return response.read()


def atom_entries(body):
    return list(ET.fromstring(body).iter(ATOM + "entry"))


def latest_editions(body):
    entries = atom_entries(body)
    if len(entries) < MIN_CATALOG:
        raise UpdateError(f"Publisher catalog contains only {len(entries)} entries")
    latest = {}
    for entry in entries:
        for link in entry.findall(ATOM + "link"):
            if link.get("type") != "application/x-zim":
                continue
            parts = urlsplit(link.get("href", "")).path.split("/")
            if len(parts) != 4 or parts[:2] != ["", "zim"]:
                continue
            directory, filename = map(unquote, parts[2:])
            if any("/" in component or "\\" in component or component in ("", ".", "..")
                   for component in (directory, filename)):
                continue
            key = edition_key(filename)
            length = link.get("length", "")
            if key and re.fullmatch(r"[0-9]+", length) and int(length) > 0:
                name, _ = key
                if name not in latest or revision(filename) > revision(latest[name].filename):
                    latest[name] = Edition(filename, directory, int(length))
    if not latest:
        raise UpdateError("Publisher catalog contains no usable ZIM links")
    return latest


def read_state(path):
    try:
        state = json.loads(path.read_text())
    except FileNotFoundError:
        state = {}
    if not isinstance(state, dict):
        raise UpdateError("Invalid update state")
    for field in ("pending", "bad"):
        if not isinstance(state.setdefault(field, {}), dict):
            raise UpdateError(f"Invalid update state field: {field}")
    for old, record in state["pending"].items():
        old_path = Path(old)
        if (old_path.is_absolute() or ".." in old_path.parts or not EDITION.fullmatch(old_path.name)
                or not isinstance(record, dict)):
            raise UpdateError("Invalid pending replacement path")
        if TED.match(old_path.name):
            continue
        filename = record.get("filename")
        size = record.get("size")
        digest = record.get("sha256")
        if (not isinstance(filename, str) or Path(filename).name != filename
                or not edition_key(filename) or "\\" in filename
                or edition_key(filename)[0] != edition_key(old_path.name)[0]
                or revision(filename) <= revision(old_path.name)
                or type(size) is not int or size <= 0
                or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)):
            raise UpdateError("Invalid pending replacement")
    return state


def write_state(path, state):
    temporary = path.with_name(path.name + ".part")
    with temporary.open("w", encoding="utf-8") as output:
        json.dump(state, output, indent=2, sort_keys=True)
        output.write("\n")
        output.flush()
        os.fsync(output.fileno())
    os.replace(temporary, path)
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def check_mount(data, mount):
    """Require a mounted filesystem at or below the configured NAS mount point."""
    mount = mount.resolve()
    if not data.is_relative_to(mount) or not data.is_dir():
        raise StopRun(f"NAS is not mounted or data is unavailable at {data}")
    for directory in (data, *data.parents):
        if not directory.is_relative_to(mount):
            break
        if directory != Path("/") and directory.is_mount():
            return
    raise StopRun(f"NAS is not mounted at or below {mount}")


class Volume:
    def __init__(self, root, mount):
        self.root = root
        self.mount = mount
        self.identity = self.check()

    def check(self):
        try:
            check_mount(self.root, self.mount)
            info = self.root.stat()
        except OSError as exc:
            raise StopRun(f"NAS is unavailable: {exc}") from exc
        identity = (info.st_dev, info.st_ino)
        if identity != getattr(self, "identity", identity):
            raise StopRun("NAS changed during the update")
        return identity


def library_entries(library):
    if not library.is_file() or library.stat().st_size == 0:
        raise UpdateError(f"Library is missing or empty: {library}")
    books = list(ET.parse(library).getroot().iter("book"))
    if not books:
        raise UpdateError(f"Library is empty: {library}")
    entries = {}
    for book in books:
        if book.get("path"):
            path = library.parent / book.attrib["path"]
            entries[path.parent.resolve() / path.name] = book.get("id")
    return entries


def installed_editions(entries, data, pending):
    unfinished = {Path(old).with_name(record["filename"]) for old, record in pending.items()}
    installed = {}
    for path in entries:
        if not path.is_relative_to(data):
            continue
        path = path.relative_to(data)
        key = edition_key(path.name)
        if key and path not in unfinished:
            group = (path.parent, key[0])
            if group not in installed or revision(path.name) > revision(installed[group].name):
                installed[group] = path
    for old in map(Path, pending):
        installed[(old.parent, edition_key(old.name)[0])] = old
    return installed


def file_size(path):
    if path.is_symlink():
        raise UpdateError(f"Refusing to use a symlink: {path}")
    try:
        return path.stat().st_size
    except FileNotFoundError:
        return 0


def hash_file(path):
    digest = hashlib.sha256()
    if path.exists():
        with path.open("rb") as source:
            for block in iter(lambda: source.read(BLOCK_SIZE), b""):
                digest.update(block)
    return digest


def verify(path, size, digest):
    if file_size(path) != size or hash_file(path).hexdigest() != digest:
        raise UpdateError(f"Size or SHA-256 mismatch: {path.name}")


def stream(url, part, size, offset, digest, volume):
    headers = {"Range": f"bytes={offset}-"} if offset else {}
    with urlopen(Request(url, headers=headers), timeout=60) as response:
        if offset and response.status == 200:
            # This source ignored Range. Start again using its full response.
            offset, digest = 0, hashlib.sha256()
        elif offset:
            expected = f"bytes {offset}-{size - 1}/{size}"
            if response.status != 206 or response.headers.get("Content-Range") != expected:
                raise UpdateError(f"Invalid Content-Range for byte {offset}")
        elif response.status != 200:
            raise UpdateError(f"Unexpected HTTP status {response.status}")

        volume.check()
        reusable = file_size(part) if offset == 0 else 0
        if shutil.disk_usage(part.parent).free + reusable < size - offset + SPACE_RESERVE:
            raise UpdateError("NAS needs 100 GB free after the download")

        if offset and file_size(part) != offset:
            raise UpdateError(f"Partial file changed before resuming at byte {offset}")
        with part.open("ab" if offset else "wb") as output:
            try:
                reader = getattr(response, "read1", response.read)
                while True:
                    try:
                        block = reader(min(BLOCK_SIZE, size - offset + 1))
                    except (OSError, HTTPException) as exc:
                        print(f"Interrupted at byte {offset}: {exc}", flush=True)
                        break
                    if not block:
                        break
                    if offset + len(block) > size:
                        output.truncate(0)
                        raise UpdateError("Download exceeds the catalog size")
                    output.write(block)
                    digest.update(block)
                    offset += len(block)
            finally:
                output.flush()
                os.fsync(output.fileno())
        return offset, digest


def download(edition, part, checksum, volume):
    volume.check()
    offset = file_size(part)
    if offset > edition.size:
        part.unlink()
        offset = 0
    digest = hash_file(part)
    for base in (MIRROR, PRIMARY):
        for _ in range(2):
            volume.check()
            try:
                if offset < edition.size:
                    offset, digest = stream(base + edition.source, part, edition.size, offset, digest, volume)
                    if file_size(part) != offset:
                        raise UpdateError(f"Partial file size disagrees with downloaded offset {offset}")
                elif part.exists():
                    with part.open("rb") as completed:
                        os.fsync(completed.fileno())
                if offset != edition.size:
                    raise UpdateError(f"Download ended at byte {offset} of {edition.size}")
                if digest.hexdigest() != checksum:
                    part.unlink()
                    raise UpdateError("Downloaded SHA-256 does not match the publisher")
                return
            except HTTPError as exc:
                print(f"{edition.filename}: {base} {exc}", flush=True)
                break
            except StopRun:
                raise
            except (UpdateError, OSError, HTTPException) as exc:
                print(f"{edition.filename}: {base} {exc}", flush=True)
                actual = file_size(part)
                if actual != offset or not actual:
                    offset, digest = actual, hash_file(part)
    raise UpdateError(f"No verified download for {edition.filename}")


def wait_for_book(server, filename, timeout=300):
    stem = Path(filename).stem
    deadline = time.monotonic() + timeout
    server = server.rstrip("/")
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            with urlopen(server + CATALOG_PATH, timeout=remaining) as response:
                entries = atom_entries(response.read())
            for entry in entries:
                for link in entry.findall(ATOM + "link"):
                    url = urljoin(server + "/", link.get("href", ""))
                    path = unquote(urlsplit(url).path).split("/")
                    if (link.get("type") == "text/html" and path[1:3] == ["content", stem]
                            and urlsplit(url).netloc == urlsplit(server).netloc):
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            return False
                        with urlopen(url, timeout=remaining) as response:
                            if response.status == 200 and time.monotonic() < deadline:
                                return True
        except NETWORK_ERRORS:
            pass
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(2, remaining))
    return False


def copy_library(source, destination):
    with tempfile.TemporaryDirectory(dir=destination.parent) as folder:
        temporary = Path(folder) / destination.name
        shutil.copy2(source, temporary)
        os.replace(temporary, destination)


def manage(args, operation, value, library=None):
    library = args.library if library is None else library
    backup = args.library.with_name(args.library.name + ".bak")
    try:
        copy_library(args.library, backup)
        count = len(ET.parse(library).getroot().findall(".//book"))
    except (OSError, ET.ParseError, LookupError) as exc:
        raise StopRun(f"Cannot prepare library backup before kiwix-manage {operation}: {exc}") from exc
    try:
        subprocess.run([str(args.manage), str(library), operation, str(value)], check=True)
    finally:
        try:
            after = len(ET.parse(library).getroot().findall(".//book"))
            if abs(after - count) > 1:
                raise UpdateError(f"Library entry count changed from {count} to {after}")
        except (OSError, ET.ParseError, LookupError, UpdateError) as exc:
            try:
                copy_library(backup, args.library)
            except OSError as restore_error:
                raise StopRun(f"Cannot restore library backup after kiwix-manage {operation}: {restore_error}") from restore_error
            raise StopRun(f"Restored library backup after kiwix-manage {operation}: {exc}") from exc


def check_manage_add(args, previous):
    library = None
    try:
        with tempfile.NamedTemporaryFile(dir=args.library.parent, suffix=".xml", delete=False) as control:
            library = Path(control.name)
        shutil.copyfile(args.library, library)
        root = ET.parse(library).getroot()
        # Preserve the library format while requiring a fresh registration.
        ET.ElementTree(ET.Element(root.tag, root.attrib)).write(library)
        manage(args, "add", previous, library=library)
        if previous not in library_entries(library):
            raise UpdateError("kiwix-manage did not register the control")
    except StopRun:
        raise
    except BOOK_ERRORS as exc:
        raise StopRun(f"kiwix-manage failed the control add for {previous.name}; keeping both editions") from exc
    finally:
        if library is not None:
            library.unlink(missing_ok=True)


def remove_entry(args, path):
    books = library_entries(args.library)
    if path not in books:
        return
    book_id = books[path]
    if not book_id or list(books.values()).count(book_id) != 1:
        raise StopRun(f"Cannot safely remove library entry for {path.name}")
    manage(args, "remove", book_id)
    if path in library_entries(args.library):
        raise StopRun(f"kiwix-manage did not remove {path.name}")


def finish(args, old, record, volume, state, save, opens):
    previous = volume.root / old
    target = previous.with_name(record["filename"])
    bad = target.with_suffix(".zim.bad")
    target_key = str(target.relative_to(volume.root))
    volume.check()
    if not target.exists() and bad.exists():
        # A prior run already removed the new entry and renamed the file.
        state["bad"][target_key] = "Edition quarantined"
        del state["pending"][str(old)]
        save()
        return False

    failure = None
    if target not in library_entries(args.library):
        try:
            manage(args, "add", target)
        except (OSError, subprocess.CalledProcessError):
            failure = "kiwix-manage rejected edition"
        else:
            if target not in library_entries(args.library):
                failure = "kiwix-manage did not register edition"
        if failure:
            volume.check()
            check_manage_add(args, previous)
    if failure is None and not opens(args.server, target.name, timeout=300):
        failure = "Server did not open edition"

    if failure:
        if not opens(args.server, previous.name, timeout=60):
            raise StopRun(f"Server failed the control open for {previous.name}; keeping both editions")
        volume.check()
        remove_entry(args, target)
        volume.check()
        os.replace(target, bad)
        state["bad"][target_key] = failure
        print(f"QUARANTINED {target.name}: {failure}", flush=True)
    else:
        volume.check()
        remove_entry(args, previous)
        volume.check()
        previous.unlink(missing_ok=True)
        print(f"UPDATED {target.name}", flush=True)
    del state["pending"][str(old)]
    save()
    return failure is None


def clear_superseded_bad(folder, edition, volume, state):
    name = edition_key(edition.filename)[0]
    for suffix in (".bad", ".part"):
        for marker in folder.glob(f"*.zim{suffix}"):
            filename = marker.name.removesuffix(suffix)
            key = edition_key(filename)
            if key and key[0] == name and revision(filename) < revision(edition.filename):
                volume.check()
                marker.unlink()
    for relative in list(state["bad"]):
        path = Path(relative)
        key = edition_key(path.name)
        if (volume.root / path.parent == folder and key and key[0] == name
                and revision(path.name) < revision(edition.filename)):
            del state["bad"][relative]


def execute(args, fetch=fetch_bytes, opens=wait_for_book):
    volume = Volume(args.data, args.mount)
    entries = library_entries(args.library)
    state = read_state(args.state)
    state["pending"] = {old: record for old, record in state["pending"].items()
                        if edition_key(Path(old).name)}
    installed = installed_editions(entries, args.data, state["pending"])
    latest = latest_editions(fetch(PUBLISHER))
    selected = {ALIASES.get(name, name) for name in args.only}

    def candidates():
        for group, old in installed.items():
            edition = latest.get(group[1])
            if edition and revision(edition.filename) > revision(old.name):
                yield old, edition

    work = dict(candidates())
    if args.check:
        for old, edition in sorted(work.items(), key=lambda item: item[1].size):
            if not selected or edition_key(old.name)[0] in selected:
                print(f"{old.name} -> {edition.filename} ({edition.size} bytes)")
        return 0

    def save():
        write_state(args.state, state)

    pending = state["pending"]
    work.update({Path(old): work.get(Path(old)) for old in pending})
    failed = 0
    for old, edition in sorted(work.items(), key=lambda item: (
        pending[str(item[0])]["size"] if str(item[0]) in pending else item[1].size
    )):
        name = edition_key(old.name)[0]
        if selected and name not in selected:
            continue
        previous = args.data / old
        try:
            volume.check()
            if previous.parent.resolve(strict=True) != previous.parent or previous.is_symlink():
                raise UpdateError(f"Book path uses a symlink: {previous}")
            record = pending.get(str(old))
            if record:
                target = previous.with_name(record["filename"])
                part = target.with_suffix(".zim.part")
                candidate = target if target.exists() or target.is_symlink() else part
                if candidate.exists() or candidate.is_symlink():
                    try:
                        verify(candidate, record["size"], record["sha256"])
                    except (OSError, UpdateError) as exc:
                        volume.check()
                        if not previous.is_file() or previous not in library_entries(args.library):
                            raise StopRun(f"Cannot discard replacement without registered control: {previous.name}") from exc
                        remove_entry(args, target)
                        volume.check()
                        target.unlink(missing_ok=True)
                        part.unlink(missing_ok=True)
                        del pending[str(old)]
                        save()
                        failed += 1
                        print(f"FAILED {old.name}: {exc}", file=sys.stderr, flush=True)
                        continue
                    if candidate == part:
                        volume.check()
                        os.replace(part, target)
                elif not target.with_suffix(".zim.bad").exists():
                    # Earlier versions could journal a replacement before it reached the NAS.
                    if not previous.is_file() or previous not in library_entries(args.library):
                        raise StopRun(f"Missing both registered replacement and control for {old.name}")
                    del pending[str(old)]
                    save()
                    record = None
                if record:
                    if finish(args, old, record, volume, state, save, opens):
                        installed[(old.parent, name)] = target.relative_to(args.data)
                    else:
                        failed += 1
                    # A pending edition always gets resolved before any newer one.
                    continue
            if edition is None:
                continue
            if not previous.is_file():
                raise UpdateError(f"Previous edition is missing: {previous}")
            clear_superseded_bad(previous.parent, edition, volume, state)
            target = previous.with_name(edition.filename)
            part = target.with_suffix(".zim.part")
            if str(target.relative_to(args.data)) in state["bad"] or target.with_suffix(".zim.bad").exists():
                print(f"SKIP {edition.filename}: edition quarantined", flush=True)
                continue
            checksum = fetch(PRIMARY + edition.source + ".sha256").split(maxsplit=1)
            if not checksum or not re.fullmatch(rb"[0-9a-fA-F]{64}", checksum[0]):
                raise UpdateError("Missing or invalid published SHA-256")
            digest = checksum[0].decode("ascii").lower()
            if target.exists() or target.is_symlink():
                verify(target, edition.size, digest)
            else:
                download(edition, part, digest, volume)
            volume.check()
            record = {"filename": edition.filename, "size": edition.size, "sha256": digest}
            pending[str(old)] = record
            save()
            if not target.exists():
                volume.check()
                os.replace(part, target)
            if finish(args, old, record, volume, state, save, opens):
                installed[(old.parent, name)] = target.relative_to(args.data)
            else:
                failed += 1
        except StopRun:
            raise
        except BOOK_ERRORS as exc:
            volume.check()
            failed += 1
            print(f"FAILED {old.name}: {exc}", file=sys.stderr, flush=True)

    waiting = sum(1 for _ in candidates())
    state.update(checked=date.today().isoformat(), outdated=waiting, failed=failed)
    save()
    print(f"CHECKED {waiting} outdated books, {failed} failed", flush=True)
    return int(failed > 0)


def main(argv=None):
    home = Path.home()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path, default=home / "kiwix/library-nas-native.xml")
    parser.add_argument("--data", type=Path, default=home / "NAS/archives/project-nomad-data")
    parser.add_argument("--mount", type=Path, default=home / "NAS")
    parser.add_argument("--manage", type=Path, help="Defaults to bin382/kiwix-manage beside the library")
    parser.add_argument("--server", default="http://localhost:8090")
    parser.add_argument("--check", action="store_true", help="List outdated editions without changing files")
    parser.add_argument("--only", action="append", default=[], metavar="NAME")
    parser.add_argument("--state", type=Path, help="Defaults to updates.json beside the library")
    args = parser.parse_args(argv)
    args.library = args.library.expanduser().absolute()
    args.data = args.data.expanduser().resolve()
    args.mount = args.mount.expanduser()
    args.manage = args.manage.expanduser() if args.manage else args.library.parent / "bin382/kiwix-manage"
    args.state = args.state.expanduser() if args.state else args.library.with_name("updates.json")
    try:
        if args.check:
            return execute(args)
        with (args.library.parent / ".update-books.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print("SKIP another update is running")
                return 0
            return execute(args)
    except BOOK_ERRORS as exc:
        print(f"Update failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
