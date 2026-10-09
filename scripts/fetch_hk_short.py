"""Download the free eastmoney HK short-ratio pages for names we already have daily bars for.

The site only keeps about one year, five pages per code. This does not request new futures symbols.
"""
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import pandas as pd
import requests

OUT = Path.home() / "trading_data/hk/short_ratio.csv"
BARS = Path.home() / "trading_data/hk/1d"
HEADERS = {"User-Agent": "Mozilla/5.0"}


def pages(code):
    urls = [f"https://hk.eastmoney.com/sellshort.html?code={code}"]
    urls += [f"https://hk.eastmoney.com/sellshort_{n}.html?code={code}" for n in range(2, 6)]
    return urls


def parse(html, code):
    rows = []
    for tr in re.findall(r"<tr>(.*?)</tr>", html, flags=re.S):
        found = re.search(r"hk/(\d+)\.html", tr)
        date = re.search(r"(20\d{2}-\d{2}-\d{2})", tr)
        pct = re.findall(r"([\d.]+)\s*%", tr)
        if not found or not date or not pct:
            continue
        if found.group(1).zfill(5) != code:
            continue
        rows.append((code, date.group(1), float(pct[-1]) / 100.0))
    return rows


def one(code):
    got = []
    for url in pages(code):
        last = None
        for _ in range(2):
            try:
                r = requests.get(url, headers=HEADERS, timeout=20)
                if r.status_code == 200 and "<tbody>" in r.text:
                    last = parse(r.text, code)
                    break
            except requests.RequestException:
                time.sleep(0.5)
        if last:
            got.extend(last)
    return got


def main():
    codes = sorted(p.stem.zfill(5) for p in BARS.glob("*.csv"))
    done = set()
    if OUT.exists():
        old = pd.read_csv(OUT, dtype={"code": str})
        done = set(old["code"].str.zfill(5))
    todo = [c for c in codes if c not in done]
    frames = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = {pool.submit(one, c): c for c in todo}
        for i, fut in enumerate(as_completed(futs), 1):
            rows = fut.result()
            if rows:
                frames.append(pd.DataFrame(rows, columns=["code", "date", "short_ratio"]))
            if i % 20 == 0:
                print(f"fetched {i}/{len(todo)}", flush=True)
    if not frames and not OUT.exists():
        print("no rows")
        return
    new = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=["code", "date", "short_ratio"])
    if OUT.exists():
        new = pd.concat([pd.read_csv(OUT, dtype={"code": str}), new], ignore_index=True)
    new["code"] = new["code"].astype(str).str.zfill(5)
    new = new.drop_duplicates(["code", "date"])
    OUT.parent.mkdir(parents=True, exist_ok=True)
    new.to_csv(OUT, index=False)
    print(f"rows {len(new)} names {new['code'].nunique()} {new['date'].min()} {new['date'].max()}")


if __name__ == "__main__":
    main()
