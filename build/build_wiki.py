"""Snapshot everything the site needs from the OSRS Wiki into data/wiki.json and img/.

Run weekly (see .github/workflows/deploy.yml) so visitors never hit the wiki themselves.
Pages are only re-parsed when their revision changes (or once a month for shared tables),
and images are only downloaded once.

    python build/build_wiki.py            # full run
    python build/build_wiki.py --bosses   # only parse boss pages (quick local test)
"""
import io, json, os, re, sys, time, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WIKI = "https://oldschool.runescape.wiki"
PRICES = "https://prices.runescape.wiki/api/v1/osrs/mapping"
UA = "hcw-boss-profit data build (https://github.com/javlanoob/hcw-boss-profit)"
CACHE = os.path.join(ROOT, "build", "cache.json")
OUT = os.path.join(ROOT, "data", "wiki.json")
REPARSE_DAYS, RETRY_MISSING_DAYS, SRC_PX = 30, 30, 96
EXTRA_BOSSES = ["Demonic gorilla", "Tormented Demon"]
RAID_IMAGES = ["Olmlet.png", "Lil' Zik.png", "Tumeken's guardian.png"]
DAY = 86400


def get(url, raw=False, tries=4):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Encoding": "identity"})
            with urllib.request.urlopen(req, timeout=60) as r:
                body = r.read()
            return body if raw else json.loads(body)
        except urllib.error.HTTPError as e:
            if e.code == 404 or i == tries - 1: raise
        except Exception:
            if i == tries - 1: raise
        time.sleep(5 * (i + 1))


def api(**params):
    params.update(format="json", formatversion="2", maxlag="5")
    j = get(f"{WIKI}/api.php?" + urllib.parse.urlencode(params))
    if "error" in j:
        if j["error"].get("code") == "maxlag":
            time.sleep(10); return api(**params)
        raise RuntimeError(j["error"])
    time.sleep(0.3)                      # stay well under the wiki's rate limits
    return j


def bucket(query):
    j = api(action="bucket", query=query)
    return j.get("bucket") or []


# ---- drop rows (same compact format the page used to build in the browser) ----
def num(x):
    try:
        f = float(x)
        return int(f) if f == int(f) else f
    except (TypeError, ValueError):
        return 0


def compact(b):
    d = json.loads(b["drop_json"])
    lvl = re.match(r"\s*(-?\d+)", str(d.get("Drop level") or ""))
    q = d.get("Drop Quantity")
    return [d.get("Dropped from") or b["page_name"], b["page_name"], d.get("Drop type") or "other", int(lvl.group(1)) if lvl else 0,
            d.get("Dropped item") or "", "1" if q is None else str(q), d.get("Quantity Low"), d.get("Quantity High"),
            str(d.get("Rarity") or ""), num(d.get("Rolls")) or 1, str(d.get("Alt Rarity") or ""), 1 if d.get("Approx") else 0]


def all_drops():
    rows, off = [], 0
    while True:
        part = bucket(f"bucket('dropsline').select('page_name','drop_json').limit(5000).offset({off}).run()")
        rows += [compact(b) for b in part]
        print(f"drops: {len(rows)}", flush=True)
        if len(part) < 5000: return rows
        off += 5000


def guides():
    out = []
    for b in bucket("bucket('money_making_guide').select('page_name','json').limit(5000).run()"):
        try:
            d = json.loads(b["json"]); kph = float((d.get("prices") or {}).get("default_kph") or 0)
            if (d.get("prices") or {}).get("kph_text") != "Kills per hour" or kph <= 0: continue
            links = [m.strip() for m in re.findall(r"\[\[([^\]|#]+)", str(d.get("activity") or ""))]
            # per-kill item amounts the guide credits to you: used to work out your share of a group kill
            outs = []
            for o in d.get("outputs") or []:
                q, v = num(o.get("qty")), num(o.get("value"))
                if not o.get("isph") and q > 0 and v > 0: outs.append([o.get("name") or "", q, v])
            out.append([b["page_name"], int(kph) if kph == int(kph) else kph, links, outs])
        except Exception:
            pass
    return out


def bosses():
    out, cont = [], {}
    while True:
        j = api(action="query", list="categorymembers", cmtitle="Category:Bosses", cmlimit="500", cmnamespace="0", **cont)
        out += [m["title"] for m in j["query"]["categorymembers"]]
        if "continue" not in j: return out
        cont = {"cmcontinue": j["continue"]["cmcontinue"]}


# ---- collection log: which items count as a monster's uniques when its page has no "Uniques" section ----
def clog():
    out = {}
    for b in bucket("bucket('collection_log_source').select('item_name','sources').limit(5000).run()"):
        for src in b.get("sources") or []:
            m = re.match(r"\[\[([^\]|#]+)", src)
            if m: out.setdefault(m.group(1).strip(), set()).add(b["item_name"].lower())
    return {k: sorted(v) for k, v in out.items()}


# ---- page sections: which drop table each row sits under, plus italic notes ----
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
norm = lambda s: re.sub(r"[^a-z0-9()]+", " ", s.lower()).strip()


class PageParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.stack, self.out, self.notes, self.sec, self.seen = [], [], {}, "", False
        self.buf = {}

    def roles(self): return [r for _, r in self.stack]

    def handle_starttag(self, tag, attrs):
        if tag in VOID: return
        cls = (dict(attrs).get("class") or "").split()
        rs = self.roles(); role = None
        if "mw-editsection" in cls: role = "edit"
        elif tag in ("h2", "h3", "h4", "h5"): role = "h"; self.buf["h"] = []
        elif tag == "table" and "item-drops" in cls: role = "drops"; self.seen = True
        elif tag == "td" and "item-col" in cls and "drops" in rs: role = "td"; self.buf["td"] = []
        elif "td" in rs and (tag == "sup" or "noted" in cls): role = "skip"
        elif tag == "p" and "p" not in rs: role = "p"; self.buf["p"] = []; self.buf["i"] = None
        elif tag == "i" and "p" in rs and self.buf.get("i") is None: role = "i"; self.buf["i"] = []
        self.stack.append((tag, role))

    def handle_endtag(self, tag):
        if tag in VOID or not any(t == tag for t, _ in self.stack): return
        while self.stack:
            t, role = self.stack.pop()
            self.end(role)
            if t == tag: break

    def end(self, role):
        if role == "h":
            self.sec = "".join(self.buf["h"]).strip(); self.seen = False
        elif role == "td":
            self.out.append([norm(re.sub(r"\(noted\)|\(m\)", "", "".join(self.buf["td"]), flags=re.I)), self.sec])
        elif role == "p":
            p, i = "".join(self.buf["p"]).strip(), self.buf.get("i")
            if self.sec and not self.seen and self.sec not in self.notes and i is not None and "".join(i).strip() == p:
                self.notes[self.sec] = re.sub(r"\[\w+\]", "", p).strip()

    def handle_data(self, data):
        rs = self.roles()
        if "h" in rs and "edit" not in rs: self.buf["h"].append(data)
        if "td" in rs and "skip" not in rs[rs.index("td"):]: self.buf["td"].append(data)
        if "p" in rs:
            self.buf["p"].append(data)
            if "i" in rs: self.buf["i"].append(data)


def parse_page(title):
    j = api(action="parse", page=title, prop="wikitext|text", redirects="1")
    wt, html = j["parse"].get("wikitext", ""), j["parse"].get("text", "")
    vers, img = {}, {}
    for m in re.finditer(r"\|\s*version(\d*)\s*=\s*([^|\n}]+)", wt, re.I): vers[m.group(1)] = m.group(2).strip()
    for m in re.finditer(r"\|\s*image(\d*)\s*=\s*\[\[File:([^\]|]+)", wt, re.I):
        v = vers.get(m.group(1), ""); f = m.group(2).strip()
        img.setdefault(v, f); img.setdefault("", f)
    p = PageParser(); p.feed(html); p.close()
    return {"hrows": p.out, "notes": p.notes, "img": img}


def revisions(titles):
    rev = {}
    for i in range(0, len(titles), 50):
        chunk = titles[i:i + 50]
        j = api(action="query", prop="info", titles="|".join(chunk), redirects="1")
        q = j["query"]; back = {}
        for k in ("normalized", "redirects"):
            for r in q.get(k, []): back[r["to"]] = back.get(r["from"], r["from"])
        for pg in q["pages"]:
            rev[back.get(pg["title"], pg["title"])] = pg.get("lastrevid", 0)
    return rev


def align(rows, hrows):
    p, cur = 0, hrows[0][1] if hrows else ""
    for r in rows:
        name = norm(r[4]); j = -1
        for i in range(p, len(hrows)):
            if hrows[i][0] == name: j = i; break
        if j >= 0: cur = hrows[j][1]; p = j + 1
        r.append(cur)


# ---- images ----
slug = lambda f: re.sub(r"[^A-Za-z0-9._-]+", "_", f)
wiki_path = lambda f: urllib.parse.quote(f.replace(" ", "_"), safe="")


def local_name(f, used, ext=None):
    base = slug(f)
    if ext: base = os.path.splitext(base)[0] + ext
    name, n = base, 2
    while name.lower() in used: name = f"{os.path.splitext(base)[0]}_{n}{os.path.splitext(base)[1]}"; n += 1
    used.add(name.lower())
    return name


def fetch_icon(f, path):
    open(path, "wb").write(get(f"{WIKI}/images/{wiki_path(f)}", raw=True))


def fetch_src(f, path):
    from PIL import Image
    try:
        data = get(f"{WIKI}/images/thumb/{wiki_path(f)}/{SRC_PX * 2}px-{wiki_path(f)}", raw=True)
    except Exception:
        data = get(f"{WIKI}/images/{wiki_path(f)}", raw=True)
    im = Image.open(io.BytesIO(data)); im.seek(0); im = im.convert("RGBA")
    im.thumbnail((SRC_PX, SRC_PX), Image.LANCZOS)
    im.save(path, "WEBP", quality=85, method=6)


def sync_images(kind, files, cache, fetch, ext=None):
    """Download each wiki file once into img/<kind>/; returns {wiki file: local path}."""
    d = os.path.join(ROOT, "img", kind); os.makedirs(d, exist_ok=True)
    idx, missing = cache.setdefault("img_" + kind, {}), cache.setdefault("missing_" + kind, {})
    used = {v.split("/")[-1].lower() for v in idx.values()}
    now, todo = time.time(), []
    for f in sorted(set(files)):
        if f in idx and os.path.exists(os.path.join(ROOT, idx[f])): continue
        if now - missing.get(f, 0) < RETRY_MISSING_DAYS * DAY: continue
        todo.append(f)
    print(f"img/{kind}: {len(idx)} cached, {len(todo)} to fetch", flush=True)

    def one(f):
        name = local_name(f, used, ext)
        try:
            fetch(f, os.path.join(d, name)); time.sleep(0.1)
            return f, f"img/{kind}/{name}"
        except Exception:
            return f, None
    with ThreadPoolExecutor(4) as ex:
        for n, (f, path) in enumerate(ex.map(one, todo), 1):
            if path: idx[f] = path; missing.pop(f, None)
            else: missing[f] = now
            if n % 250 == 0: print(f"  {n}/{len(todo)}", flush=True)
    return {f: p for f, p in idx.items() if f in set(files)}


# inventory icon of every item (the GE mapping only knows tradeables; untradeables are named e.g. "Brimstone key 1.png")
def item_images():
    out, off = {}, 0
    while True:
        part = bucket(f"bucket('infobox_item').select('item_name','image').limit(5000).offset({off}).run()")
        for b in part:
            img = b.get("image") or []
            if isinstance(img, str): img = [img]
            if img and b.get("item_name"): out.setdefault(b["item_name"].lower(), img[0].replace("File:", "", 1))
        if len(part) < 5000: return out
        off += 5000


# items the page's raid loot calculators add themselves (COX_UNI, TOB_NORM… in index.html), which aren't wiki drop rows
def raid_items():
    html = open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
    arrs = re.findall(r"const (?:(?:COX|TOB|TOA)_[A-Z]+|U) = \[(.*?)\];", html, re.S)
    return {n for arr in arrs for n in re.findall(r'\["([^"]+)"', arr)} | set(re.findall(r'raidRow\("[^"]+", "([^"]+)"', html))


# Combat only (keep in step with COMBAT_CHESTS / NOT_COMBAT in index.html): no skilling, quest or minigame tables,
# so the weekly run never reads their pages or images.
COMBAT_CHESTS = {"Chest (Barrows)", "Reward Chest (The Gauntlet)", "Lunar Chest", "Rewards Chest (Fortis Colosseum)",
                 "Yama", "Unsired", "Brimstone chest", "Larran's big chest", "Larran's small chest", "Zombie Pirate's Locker",
                 "Chest (Obor's lair)", "Chest (Bryophyta's lair)"}
NOT_COMBAT = {"Zalcano"}
def is_combat(typ, page):
    return page not in NOT_COMBAT and (typ in ("combat", "raid") or page in COMBAT_CHESTS)


def main():
    only_bosses = "--bosses" in sys.argv
    cache = json.load(open(CACHE, encoding="utf-8")) if os.path.exists(CACHE) else {}
    pages = cache.setdefault("pages", {})

    rows = [r for r in all_drops() if is_combat(r[2], r[1])]
    boss_list = sorted(set(bosses()) | set(EXTRA_BOSSES))
    guide_rows = guides()
    print(f"{len(boss_list)} bosses, {len(guide_rows)} guides", flush=True)

    titles = list(dict.fromkeys(r[1] for r in rows))
    if only_bosses: titles = [t for t in titles if t in boss_list]
    rev, now = revisions(titles), time.time()
    stale = [t for t in titles if t not in pages or pages[t].get("rev") != rev.get(t)
             or now - pages[t].get("t", 0) > REPARSE_DAYS * DAY]
    print(f"pages: {len(titles)}, parsing {len(stale)}", flush=True)
    for n, t in enumerate(stale, 1):
        try:
            pages[t] = {**parse_page(t), "rev": rev.get(t), "t": now}
        except Exception as e:
            print(f"  failed {t}: {e}", flush=True)
        if n % 100 == 0:
            print(f"  {n}/{len(stale)}", flush=True)
            json.dump(cache, open(CACHE, "w", encoding="utf-8"), separators=(",", ":"))

    by_page = {}
    for r in rows: by_page.setdefault(r[1], []).append(r)
    for t, rs in by_page.items(): align(rs, pages.get(t, {}).get("hrows", []))

    mapping = get(PRICES)
    icon_of = {m["name"].lower(): m.get("icon") for m in mapping}
    infobox = item_images()
    def icon_file(name):
        if name == "Coins": return "Coins 10000.png"
        if name.startswith("Clue scroll"): return name + ".png"
        return icon_of.get(name.lower()) or infobox.get(name.lower()) or name + ".png"
    icon_files = {icon_file(r[4]) for r in rows if r[4] and (not only_bosses or r[1] in titles)} | {icon_file(n) for n in raid_items()}
    src_files = {f for t in titles for f in pages.get(t, {}).get("img", {}).values()} | set(RAID_IMAGES)
    icons = sync_images("i", icon_files, cache, fetch_icon)
    # untradeables whose icon file isn't "<name>.png": tell the page which file to use
    inames = {n.lower(): icon_file(n) for n in {r[4] for r in rows if r[4]} | raid_items()
              if not icon_of.get(n.lower()) and icon_file(n) != n + ".png" and icon_file(n) in icons}
    simgs = sync_images("s", src_files, cache, fetch_src, ext=".webp")

    out = {"t": int(now * 1000), "rows": rows, "guides": guide_rows, "bosses": boss_list,
           "pages": {t: {"notes": p["notes"], "img": p["img"]} for t, p in pages.items() if t in by_page and (p["notes"] or p["img"])},
           "icons": icons, "inames": inames, "simgs": simgs}
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump(out, open(OUT, "w", encoding="utf-8"), separators=(",", ":"), ensure_ascii=False)
    log = {t: v for t, v in clog().items() if t in by_page}
    json.dump(log, open(os.path.join(os.path.dirname(OUT), "clog.json"), "w", encoding="utf-8"), separators=(",", ":"), ensure_ascii=False)
    json.dump(cache, open(CACHE, "w", encoding="utf-8"), separators=(",", ":"))
    print(f"wrote {OUT}: {os.path.getsize(OUT) // 1024} KB", flush=True)


if __name__ == "__main__":
    main()
