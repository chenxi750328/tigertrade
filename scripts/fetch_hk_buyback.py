"""Download eastmoney HK daily buyback prints for names we already have bars for."""
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import pandas as pd
import requests

OUT = Path.home() / "trading_data/hk/buyback.csv"
BARS = Path.home() / "trading_data/hk/1d"
HEADERS = {"User-Agent": "Mozilla/5.0"}


def get(url):
    last = None
    for _ in range(2):
        try:
            r = requests.get(url, headers=HEADERS, timeout=20)
            if r.status_code == 200:
                return r.text
        except requests.RequestException:
            time.sleep(0.4)
    return last


def parse(html, code):
    rows = []
    for tr in re.findall(r"<tr>(.*?)</tr>", html or "", flags=re.S):
        found = re.search(r"hk/(\d+)\.html", tr)
        date = re.search(r"(20\d{2}-\d{2}-\d{2})", tr)
        if not found or not date or found.group(1).zfill(5) != code:
            continue
        rows.append((code, date.group(1)))
    return rows


def one(code):
    first = get(f"https://hk.eastmoney.com/buyback.html?code={code}")
    rows = parse(first, code)
    nums = [int(n) for n in re.findall(r"buyback_(\d+)\.html", first or "")]
    last_page = max(nums) if nums else 1
    for n in range(2, last_page + 1):
        rows.extend(parse(get(f"https://hk.eastmoney.com/buyback_{n}.html?code={code}"), code))
    return rows


def main():
    codes = sorted(p.stem.zfill(5) for p in BARS.glob("*.csv"))
    done = set()
    if OUT.exists():
        old = pd.read_csv(OUT, dtype={"code": str})
        done = set(old["code"].astype(str).str.zfill(5))
    todo = [c for c in codes if c not in done]
    frames = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = {pool.submit(one, c): c for c in todo}
        for i, fut in enumerate(as_completed(futs), 1):
            rows = fut.result()
            frames.append(pd.DataFrame(rows, columns=["code", "date"]))
            if i % 20 == 0:
                print(f"fetched {i}/{len(todo)}", flush=True)
    new = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=["code", "date"])
    if OUT.exists():
        new = pd.concat([pd.read_csv(OUT, dtype={"code": str}), new], ignore_index=True)
    if len(new):
        new["code"] = new["code"].astype(str).str.zfill(5)
        new = new.drop_duplicates(["code", "date"])
    OUT.parent.mkdir(parents=True, exist_ok=True)
    new.to_csv(OUT, index=False)
    if len(new) == 0:
        print("no rows")
        return
    print(f"rows {len(new)} names {new['code'].nunique()} {new['date'].min()} {new['date'].max()}")


if __name__ == "__main__":
    main()
