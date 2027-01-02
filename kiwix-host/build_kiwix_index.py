#!/usr/bin/env python3
"""Build the front page for a kiwix-serve library.

Groups books by the NAS folder they live in (medicine, survival, ...),
using library.xml for paths/sizes and the server's OPDS catalog for
titles, icons, and content links. Output is one HTML file, photos and icons
included, that refreshes its links from the live catalog. It is meant for `kiwix-serve --customIndex`.

Usage:
  python3 build_kiwix_index.py --library ~/kiwix/library-nas-native.xml \
      --server http://localhost:8090 --out ~/kiwix/index.html
"""

import argparse
import base64
import html
import json
import re
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ATOM = "{http://www.w3.org/2005/Atom}"

# Folder -> (section title, order). Unknown folders sort last under their own name.
SECTIONS = {
    "maps": ("Maps", 1),
    "survival": ("Survival", 2),
    "medicine": ("Medicine", 3),
    "wikipedia": ("Wikipedia", 4),
    "agriculture": ("Food & Farming", 5),
    "homesteading": ("Homesteading", 6),
    "diy": ("Repair & Building", 7),
    "energy": ("Energy", 8),
    "education": ("Textbooks", 9),
    "computing": ("Electronics & Computing", 10),
}

# Plainer names than the publishers use, keyed by file name without its date.
TITLES = {
    "osm-midwest-us": "Midwest Streets & Satellite",
    "osm-united-states": "United States Streets & Satellite",
    "osm-canada": "Canada Streets & Satellite",
    "osm-alaska": "Alaska Streets & Satellite",
    "osm-hawaii": "Hawaii Streets & Satellite",
    "osm-central-america-caribbean": "Caribbean Streets & Satellite",
    "maps_en_united-states-of-america": "United States Roads",
    "maps_en_all": "World Roads",
    "field-manual-vault_eng": "Military Field Manuals",
    "gutenberg_en_lcc-u": "Classic Military Books",
    "gutenberg_en_lcc-s": "Classic Farming Books",
    "irp.fas.org_en_military-medicine": "Military Medicine",
    "cd3wdproject.org_en_all": "Off-Grid How-To Library",
    "zimgit-medicine_en": "Field & Emergency Medicine",
    "nhs.uk_en_medicines": "Medicines A to Z",
    "wikipedia_en_medicine_maxi": "Medical Encyclopedia",
    "wikipedia_en_all_maxi": "Wikipedia",
    "librepathology_en_all_maxi": "Pathology",
    "based.cooking_en_all": "Based Cooking",
    "foss.cooking_en_all": "Open Cookbook",
    "cooking.stackexchange.com_en_all": "Cooking Q&A",
    "ifixit_en_all": "iFixit Repair Guides",
    "mechanics.stackexchange.com_en_all": "Car Repair Q&A",
    "solar.lowtechmagazine.com_mul_all": "Low-Tech Magazine",
    "appropedia_en_all_maxi": "Appropedia",
    "energypedia_en_all_maxi": "Energypedia",
}
EDITION = re.compile(r"_?-?\d{4}-\d{2}(-\d{2})?[a-z]?$")
PHOTOS = Path(__file__).resolve().parent / "photos"


def key(content):
    """A book's name without its edition date, so a newer edition keeps its place on the page."""
    return EDITION.sub("", content.rsplit("/", 1)[-1])


def data_uri(data, kind):
    return f"data:{kind};base64,{base64.b64encode(data).decode()}"


def photo(name):
    path = PHOTOS / name
    return data_uri(path.read_bytes(), "image/svg+xml" if name.endswith(".svg") else "image/jpeg") if path.is_file() else ""


def load_library(path):
    """Return {book_id: {folder, size_bytes}} from library.xml."""
    books = {}
    for book in ET.parse(path).getroot().iter("book"):
        rel = book.get("path", "")
        parts = Path(rel).parts
        folder = parts[-2] if len(parts) >= 2 else "other"
        books[book.get("id")] = {
            "folder": folder,
            "path": rel,
            "size": int(book.get("size", "0")) * 1024,  # library.xml stores KB
        }
    return books


def load_catalog(server):
    url = server.rstrip("/") + "/catalog/v2/entries?count=-1"
    with urllib.request.urlopen(url, timeout=60) as r:
        root = ET.fromstring(r.read())
    entries = []
    for e in root.iter(ATOM + "entry"):
        content = icon = ""
        for link in e.iter(ATOM + "link"):
            if link.get("type") == "text/html":
                content = link.get("href", "")
            elif link.get("rel", "").endswith("thumbnail"):
                icon = link.get("href", "")
        entries.append({
            "id": e.findtext(ATOM + "id", "").removeprefix("urn:uuid:"),
            "title": e.findtext(ATOM + "title", "").strip(),
            "summary": e.findtext(ATOM + "summary", "").strip(),
            "articles": int(e.findtext(ATOM + "articleCount", "0") or 0),
            "updated": e.findtext(ATOM + "updated", "")[:7],
            "content": content,
            "icon": icon,
        })
    return entries


def esc(s):
    return html.escape(s, quote=True)


def book_row(b):
    k = key(b["content"])
    icon = f'<img src="{b["icon_data"]}" alt="" width="36" height="36">' if b.get("icon_data") else '<i></i>'
    return (f'<li data-k="{esc(k)}" data-id="{esc(b["id"])}"><a href="{esc(b["content"])}">{icon}'
            f'<span>{esc(TITLES.get(k, b["title"]))}</span></a></li>')


def render(books):
    groups = {}
    for b in books:
        groups.setdefault(b["folder"], []).append(b)
    order = [f for f in sorted(set(groups) | {"maps"}, key=lambda f: (SECTIONS.get(f, (f, 99))[1], f))]
    shelves, nav = [], []
    for f in order:
        name = SECTIONS.get(f, (f.title(), 99))[0]
        items = sorted(groups.get(f, []), key=lambda b: TITLES.get(key(b["content"]), b["title"]).lower())
        hidden = "" if items else " hidden"
        picture = photo(f + ".jpg")
        style = f' style="background-image:url({picture})"' if picture else ""
        nav.append(f'<a href="#{esc(f)}"{hidden}>{esc(name)}</a>')
        shelves.append(f'<section id="{esc(f)}"{hidden}><div class="p"{style}><h2>{esc(name)}</h2></div>'
                       f'<ul>{"".join(book_row(b) for b in items)}</ul></section>')
    page = (Path(__file__).resolve().parent / "front.html").read_text(encoding="utf-8")
    for mark, value in {"HEADER": photo("header.jpg"), "LOGO": photo("nomad.svg"), "NAV": "".join(nav), 
                        "SHELVES": "".join(shelves), "TITLES": json.dumps(TITLES)}.items():
        page = page.replace("{{%s}}" % mark, value)
    return page


def load_updates(path):
    if path is not None:
        try:
            state = json.loads(path.expanduser().read_text(encoding="utf-8"))
            if isinstance(state, dict):
                return state
        except (OSError, ValueError):
            pass
    return {}


def hide_pending_duplicates(books, state, library, data):
    pending = state.get("pending")
    if not isinstance(pending, dict):
        return books

    def absolute(path):
        path = library.parent / path
        return path.parent.resolve() / path.name

    listed = {absolute(book["path"]) for book in books}
    duplicates = set()
    for old, record in pending.items():
        old = data / old
        if old in listed and isinstance(record, dict) and record.get("filename"):
            filename = record["filename"]
            if isinstance(filename, str) and Path(filename).name == filename:
                duplicates.add(old.with_name(filename))
    return [book for book in books if absolute(book["path"]) not in duplicates]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--library", required=True, type=Path)
    ap.add_argument("--data", type=Path, default=Path.home() / "NAS/archives/project-nomad-data")
    ap.add_argument("--server", default="http://localhost:8090")
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--updates", type=Path)
    args = ap.parse_args()

    library = args.library.expanduser()
    lib = load_library(library)
    catalog = load_catalog(args.server)
    if not catalog and lib:
        raise SystemExit("Server catalog is empty while library.xml contains books; keeping existing index")
    books = []
    for e in catalog:
        if e["id"] in lib:
            books.append({**e, **lib[e["id"]]})
    if len({book["id"] for book in books}) != len(lib):
        raise SystemExit("Server catalog has not caught up with the native library; keeping existing index")
    updates = load_updates(args.updates)
    books = hide_pending_duplicates(books, updates, library, args.data.expanduser().resolve())
    for b in books:  # built in, so a busy NAS cannot leave blank icons
        if b["icon"]:
            try:
                with urllib.request.urlopen(args.server.rstrip("/") + b["icon"], timeout=60) as r:
                    b["icon_data"] = data_uri(r.read(), "image/png")
            except OSError as e:
                print(f"no icon for {b['title']}: {e}")
    args.out.expanduser().write_text(render(books), encoding="utf-8")
    print(f"wrote {args.out} with {len(books)} books")


if __name__ == "__main__":
    main()
