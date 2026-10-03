#!/bin/bash
# Forward collector for the one dimension that is actually reachable on this account:
# the futures TERM STRUCTURE (carry). Order-book/tick and realtime quotes are blocked because the
# account has no futures quote permission (see docs/ipd/issues.md ISSUE-TT-STRATEGY-EDGE).
#
# Run every trading day after settlement, e.g. crontab:
#   30 6 * * 2-6  /home/cx/tigertrade/scripts/start_forward_collect.sh >> ~/logs/carry_cron.log 2>&1
# (06:30 UTC = after the US metals/energy close; adjust to taste.)
#
# Each run costs a handful of future_kline calls (nearest N months per root). The account is
# capped at 100 future_kline calls/window, so keep the root list short and the snapshot infrequent.
set -u
cd "$(dirname "$0")/.." || exit 1
PY="${PY:-/root/miniconda3/envs/emb-ai/bin/python}"
echo "[$(date -Is)] carry snapshot start"
"$PY" scripts/fetch_carry.py snapshot \
    --roots SIL,GC,HG,PL,CL,NG,ZC,ZS,ZW,ES,NQ,ZN,ZB \
    --out "${TRADING_DATA_DIR:-$HOME/trading_data}/kline/curve"
echo "[$(date -Is)] carry snapshot done rc=$?"
