"""Snapshot HCW prices into data/prices.json (run hourly by the deploy workflow), trimmed to the fields the site uses."""
import json, os, time, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
API = "https://prices.runescape.wiki/api/v2/osrs-hc"
UA = "hcw-boss-profit price snapshot (https://github.com/javlanoob/hcw-boss-profit)"


def get(path):
    for i in range(4):
        try:
            req = urllib.request.Request(f"{API}/{path}", headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except Exception:
            if i == 3: raise
            time.sleep(5 * (i + 1))


def trim(data, keys):
    out = {}
    for k, v in data.items():
        x = {f: v[f] for f in keys if v.get(f) is not None}
        if x: out[k] = x
    return out


# Scheduled runs start at :53 (away from GitHub's busy top of the hour), fetch, then hold until the hour so the
# site goes live at :00 with that as its time. A run GitHub starts late (past the hour) just uses the real time.
def stamp():
    now = time.time()
    if not os.environ.get("HOLD_TO_HOUR"): return now, 0
    nxt = (now // 3600 + 1) * 3600
    return (nxt, nxt - now) if nxt - now <= 15 * 60 else (now, 0)


def main():
    mapping, h6, h24, latest = get("mapping"), get("6h"), get("24h"), get("latest")
    t, wait = stamp()
    out = {
        "fetched": int(t * 1000), "t": h6.get("timestamp"),
        "map": [[m["id"], m["name"], m.get("icon")] for m in mapping],
        "h6": trim(h6["data"], ["avgHighPrice", "avgLowPrice"]),
        "h24": trim(h24["data"], ["highPriceVolume", "lowPriceVolume"]),
        "latest": trim(latest["data"], ["high", "highTime", "low", "lowTime"]),
    }
    path = os.path.join(ROOT, "data", "prices.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    json.dump(out, open(path, "w", encoding="utf-8"), separators=(",", ":"), ensure_ascii=False)
    print(f"wrote {path}: {os.path.getsize(path) // 1024} KB")
    # upload + deploy take about a minute, so let go a little before the hour
    if wait > 60: print(f"holding {int(wait - 60)} s for the hour", flush=True); time.sleep(wait - 60)


if __name__ == "__main__":
    main()
