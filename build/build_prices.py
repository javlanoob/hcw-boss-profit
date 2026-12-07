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


def main():
    mapping, h6, h24, latest = get("mapping"), get("6h"), get("24h"), get("latest")
    out = {
        "fetched": int(time.time() * 1000), "t": h6.get("timestamp"),
        "map": [[m["id"], m["name"], m.get("icon")] for m in mapping],
        "h6": trim(h6["data"], ["avgHighPrice", "avgLowPrice"]),
        "h24": trim(h24["data"], ["highPriceVolume", "lowPriceVolume"]),
        "latest": trim(latest["data"], ["high", "highTime", "low", "lowTime"]),
    }
    path = os.path.join(ROOT, "data", "prices.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    json.dump(out, open(path, "w", encoding="utf-8"), separators=(",", ":"), ensure_ascii=False)
    print(f"wrote {path}: {os.path.getsize(path) // 1024} KB")


if __name__ == "__main__":
    main()
