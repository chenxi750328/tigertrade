"""Download the A-share billboard list. Forward-return fields are outcomes, not signals."""
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import pandas as pd
import requests

OUT = Path.home() / "trading_data/cn/billboard.csv"
HEADERS = {"User-Agent": "Mozilla/5.0"}
COLS = "TRADE_DATE,SECURITY_CODE,BILLBOARD_BUY_AMT,BILLBOARD_SELL_AMT,D1_CLOSE_ADJCHRATE,D2_CLOSE_ADJCHRATE,EXPLAIN"


def page(n, pages):
    url = (
        "https://datacenter-web.eastmoney.com/api/data/v1/get?reportName=RPT_DAILYBILLBOARD_DETAILS"
        f"&columns={COLS}&pageSize=500&pageNumber={n}"
        "&sortColumns=TRADE_DATE&sortTypes=1&source=WEB&client=WEB"
    )
    for _ in range(3):
        try:
            j = requests.get(url, headers=HEADERS, timeout=30).json()
            data = (j.get("result") or {}).get("data") or []
            got_pages = (j.get("result") or {}).get("pages") or pages
            return n, got_pages, data
        except requests.RequestException:
            time.sleep(0.5)
    return n, pages, []


def main():
    _, pages, _ = page(1, 1)
    print("pages", pages, flush=True)
    rows = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = [pool.submit(page, n, pages) for n in range(1, pages + 1)]
        done = 0
        for fut in as_completed(futs):
            n, _, data = fut.result()
            rows.extend(data)
            done += 1
            if done % 50 == 0:
                print(f"pages {done}/{pages} rows {len(rows)}", flush=True)
    df = pd.DataFrame(rows)
    if df.empty:
        print("no rows")
        return
    df["TRADE_DATE"] = df["TRADE_DATE"].str.slice(0, 10)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(OUT, index=False)
    print(f"rows {len(df)} {df['TRADE_DATE'].min()} {df['TRADE_DATE'].max()}")


if __name__ == "__main__":
    main()
