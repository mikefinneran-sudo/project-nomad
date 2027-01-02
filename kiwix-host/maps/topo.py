"""Build one library file per state from the current USGS US Topo maps. Usage: topo.py OUTDIR STATE [LIMIT]"""
import csv, html, io, json, math, os, re, sys, time, urllib.request
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from libzim.writer import Creator, Item, StringProvider, Hint
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
OUT, ST = sys.argv[1], sys.argv[2]
WORKERS = 2
LIMIT = int(sys.argv[3]) if len(sys.argv) > 3 else None
NAMES = {"IN": "Indiana", "OH": "Ohio", "MI": "Michigan", "IL": "Illinois", "KY": "Kentucky"}
STATE = NAMES[ST]


class Blob(Item):
    def __init__(self, path, title, mime, data, front=False):
        super().__init__()
        self.a = (path, title, mime, data, front)
    def get_path(self): return self.a[0]
    def get_title(self): return self.a[1]
    def get_mimetype(self): return self.a[2]
    def get_contentprovider(self): return StringProvider(self.a[3])
    def get_hints(self): return {Hint.FRONT_ARTICLE: self.a[4], Hint.COMPRESS: self.a[2] == "text/html"}


def fetch(url):
    for n in range(60):
        try:
            with urllib.request.urlopen(url, timeout=90) as r:
                d = r.read()
                want = int(r.headers["Content-Length"])  # the index file is a byte off for some maps
            if len(d) == want:
                return d
            err = f"{len(d)} bytes, expected {want}"
        except OSError as e:
            err = repr(e)
        time.sleep(min(60, 3 * (n + 1)))
    raise SystemExit(f"FAILED {url}: {err}")


def thumb(row):
    im = Image.open(io.BytesIO(fetch(row["thumbnail_url"]))).convert("RGB")
    w, h = im.size  # keep the map itself, drop the printed margin
    im = im.crop((int(w * .14), int(h * .083), int(w * .865), int(h * .875))).resize((200, 264))
    b = io.BytesIO(); im.save(b, "JPEG", quality=72); return b.getvalue()


def pair(row):
    t, size = time.time(), int(row["product_filesize"])
    got = row, fetch(row["product_url"]), thumb(row)
    if 7 <= time.localtime().tm_hour < 23:  # leave room on the NAS link while people are up
        time.sleep(max(0, size * WORKERS / 5e6 - (time.time() - t)))
    return got


rows = [r for r in csv.DictReader(open(HERE + "/usgs/ustopo_current.csv", encoding="utf-8-sig"))
        if r["product_filename"].startswith(ST + "_")]
rows.sort(key=lambda r: r["map_name"])
if LIMIT:
    rows = sorted(rows, key=lambda r: abs(float(r["westbc"]) + 85.125) + abs(float(r["southbc"]) - 41))[:LIMIT]
W = min(float(r["westbc"]) for r in rows); N = max(float(r["northbc"]) for r in rows)
S = min(float(r["southbc"]) for r in rows); E = max(float(r["eastbc"]) for r in rows)
TW = 96; TH = round(TW / math.cos(math.radians((N + S) / 2)))
cells = [{"n": r["map_name"], "c": ", ".join(r["county_list"].split(",")), "y": r["date_on_map"],
          "f": r["product_filename"][:-4], "x": round((float(r["westbc"]) - W) / .125 * TW),
          "t": round((N - float(r["northbc"])) / .125 * TH)} for r in rows]
def pack(cells,TW,TH,ST):
    f=lambda c:ST+'_'+re.sub(r'[^A-Za-z0-9-]+','_',c['n'])
    cs=sorted({c['c'] for c in cells}); ys=max({c['y'] for c in cells},key=[c['y'] for c in cells].count)
    d=[[c['n'] for c in cells],cs,[cs.index(c['c']) for c in cells],[round(c['x']/TW,3) if c['x']%TW else c['x']//TW for c in cells],[round(c['t']/TH,3) if c['t']%TH else c['t']//TH for c in cells],
       {i:c['f'] for i,c in enumerate(cells) if c['f']!=f(c)},ys,{i:c['y'] for i,c in enumerate(cells) if c['y']!=ys},ST+'_']
    return json.dumps(d,separators=(',',':')).replace('</','<\\/')


page = open(HERE + "/topo.html", encoding="utf-8").read()
for k, v in {"STATE": html.escape(STATE), "COUNT": f"{len(rows):,}", "TW": TW, "TH": TH, "GW": round((E - W) / .125 * TW),
             "GH": round((N - S) / .125 * TH), "CELLS": pack(cells, TW, TH, ST)}.items():
    page = page.replace("{{%s}}" % k, str(v))

name = f"usgs-topo-{STATE.lower()}_en_all_{date.today():%Y-%m}.zim"
# libzim keeps its search index beside the output, and that index cannot sit on SMB.
# So the output name is a link on the mini that points at the file on the NAS.
real = os.path.join(OUT, name + ".part")
os.makedirs(HERE + "/tmp", exist_ok=True)
part = os.path.join(HERE, "tmp", name + ".part")
for p in (real, part, part + ".tmp"):
    if os.path.lexists(p): os.remove(p)
os.symlink(real, part + ".tmp")
done = 0; t0 = time.time(); small = []  # previews go in together so the page fills in fast
with Creator(part).config_indexing(True, "eng") as z:
    z.set_mainpath("index")
    z.add_item(Blob("index", f"{STATE} Topographic Maps", "text/html", page.encode(), True))
    with ThreadPoolExecutor(WORKERS) as ex:
        todo = iter(rows); q = deque()
        for r in todo:
            q.append(ex.submit(pair, r))
            if len(q) < 4: continue
            row, pdf, jpg = q.popleft().result()
            z.add_item(Blob("maps/" + row["product_filename"], f"{row['map_name']}, {STATE}", "application/pdf", pdf, True))
            small.append((row["product_filename"][:-4], jpg)); done += 1
            if done % 40 == 0: print(f"{STATE} {done}/{len(rows)} {time.time()-t0:.0f}s", flush=True)
        while q:
            row, pdf, jpg = q.popleft().result()
            z.add_item(Blob("maps/" + row["product_filename"], f"{row['map_name']}, {STATE}", "application/pdf", pdf, True))
            small.append((row["product_filename"][:-4], jpg)); done += 1
    for n, jpg in small: z.add_item(Blob("t/" + n + ".jpg", "", "image/jpeg", jpg))
    ic = Image.open(io.BytesIO(thumb(rows[0]))).crop((0, 32, 200, 232)).resize((48, 48)); b = io.BytesIO(); ic.save(b, "PNG")
    z.add_illustration(b.getvalue(), 48)
    for k, v in {"Name": f"usgs-topo-{STATE.lower()}_en_all", "Title": f"{STATE} Topographic Maps", "Language": "eng", "Creator": "U.S. Geological Survey",
                 "Publisher": "WalterSignal", "Date": f"{date.today():%Y-%m-%d}", "Description": f"{len(rows)} printable USGS 1:24,000 maps with contours"}.items():
        z.add_metadata(k, v)
assert done == len(rows)
from libzim.reader import Archive
a = Archive(part); assert a.check() and all(a.has_entry_by_path("maps/" + r["product_filename"]) for r in rows) and all(a.has_entry_by_path("t/" + n + ".jpg") for n, _ in small)
del a; os.rename(real, os.path.join(OUT, name)); os.remove(part); print("BUILT", name, done, f"{os.path.getsize(os.path.join(OUT, name))/1e9:.1f} GB", flush=True)
