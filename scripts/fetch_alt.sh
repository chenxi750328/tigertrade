#!/bin/bash
# Download alternative-data dimensions that are NOT in our OHLCV files, into
# $TRADING_DATA_DIR/alt (default ~/trading_data/alt). Run parse_cot.py afterwards for CFTC.
# Verified with curl through the WSL proxy; no API keys needed.
set -u
ALT="${TRADING_DATA_DIR:-$HOME/trading_data}/alt"
mkdir -p "$ALT"
cd "$ALT" || exit 1

echo "== FRED (rates / dollar / inflation / vol) =="
for sid in DTWEXBGS DFII10 DGS10 DGS2 T10YIE VIXCLS DCOILWTICO; do
    timeout 40 curl -s "https://fred.stlouisfed.org/graph/fredgraph.csv?id=${sid}" -o "${sid}.csv" \
        && printf "  %-12s %6s lines\n" "$sid" "$(wc -l < "${sid}.csv")"
done

echo "== CBOE gold implied vol (GVZ, 2008+) =="
timeout 60 curl -sL "https://cdn.cboe.com/api/global/us_indices/daily_prices/GVZ_History.csv" \
    -o GVZ_History.csv && printf "  %-12s %6s lines\n" GVZ "$(wc -l < GVZ_History.csv)"

echo "== CFTC Commitments of Traders, disaggregated (2010+, data = Tuesday) =="
for y in $(seq 2010 "$(date +%Y)"); do
    timeout 60 curl -s "https://www.cftc.gov/files/dea/history/fut_disagg_txt_${y}.zip" -o "cot_${y}.zip"
    sz=$(stat -c%s "cot_${y}.zip" 2>/dev/null || echo 0)
    if [ "$sz" -lt 10000 ]; then rm -f "cot_${y}.zip"; echo "  cot ${y}: no file yet (current year listed weekly)"; else echo "  cot ${y}: ${sz} bytes"; fi
done

echo "done -> $ALT"
