"""Download eastmoney margin-financing balance for the ten A-share names already on disk."""
import time
from pathlib import Path

import pandas as pd
import requests

OUT = Path.home() / "trading_data/cn/margin_rzye.csv"
CODES = [
    "000333", "000858", "002594", "600036", "600276",
    "600519", "600900", "601318", "601398", "601899",
]
HEADERS = {"User-Agent": "Mozilla/5.0"}


def pages(code):
    rows = []
    page = 1
    while True:
        url = (
            "https://datacenter-web.eastmoney.com/api/data/v1/get"
            "?reportName=RPTA_WEB_RZRQ_GGMX&columns=DATE,SCODE,RZYE"
            f"&filter=(SCODE%3D%22{code}%22)&pageSize=500&pageNumber={page}"
            "&sortColumns=DATE&sortTypes=1&source=WEB&client=WEB"
        )
        j = None
        for _ in range(2):
            try:
                j = requests.get(url, headers=HEADERS, timeout=20).json()
                break
            except requests.RequestException:
                time.sleep(0.4)
        data = ((j or {}).get("result") or {}).get("data") or []
        if not data:
            break
        for row in data:
            if str(row.get("SCODE")) == code and row.get("RZYE") is not None:
                rows.append((code, row["DATE"][:10], float(row["RZYE"])))
        pages_n = ((j or {}).get("result") or {}).get("pages") or page
        if page >= pages_n:
            break
        page += 1
    return rows


def main():
    frames = []
    for code in CODES:
        rows = pages(code)
        print(code, len(rows), flush=True)
        if rows:
            frames.append(pd.DataFrame(rows, columns=["code", "date", "rzye"]))
    out = pd.concat(frames, ignore_index=True).drop_duplicates(["code", "date"])
    OUT.parent.mkdir(parents=True, exist_ok=True)
    out.to_csv(OUT, index=False)
    print(f"rows {len(out)} {out['date'].min()} {out['date'].max()} names {out['code'].nunique()}")


if __name__ == "__main__":
    main()
