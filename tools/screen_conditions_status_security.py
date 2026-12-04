#!/usr/bin/env python3
"""Runs in CI. Same measuring-tape approach as tools/screen_conditions_status.py
(the 9-stock 光通訊 watchlist), applied to a second, separate watchlist of
Taiwan "資安" (cybersecurity) concept stocks the user asked to add.

This watchlist is NOT an endorsement of these 11 names -- it was compiled
from public news/brokerage reporting on which companies get called
"資安概念股" in the Taiwan market (sources noted where the list was
assembled), the same way the 光通訊/瓶頸理論 watchlist in
tools/fetch_momentum.py was. "Reported as belonging to this theme" is a
fact about market commentary, not a judgement that any of them is a good
buy.

Same 6 mechanical conditions, same framing: a fact sheet, not a screener.
No sorting by how many conditions are met, no score, no buy/watch signal.
Also computes classic pivot points (P/R1/R2/S1/S2) from the latest
completed trading day's OHLC -- see pivot_points() in
screen_conditions_status.py for the same formula and the same disclaimer
(a next-session reference level computed from real historical price, not
a forecast).

Market (上市/上櫃) for several of these codes could not be confirmed from
public sources at the time this was written, so fetch_history_auto()
below tries TWSE first and falls back to TPEx automatically, instead of
hard-coding a possibly-wrong market like the WATCHLIST tuples elsewhere
in this repo do. A code that is wrong on both markets just shows up as
"資料不足" in the output -- it never breaks the rest of the list.

Writes data/momentum_screen_status_security.json.
"""
from __future__ import annotations

import json
import statistics
import sys
import time
from datetime import date
from urllib.request import Request, urlopen

HEADERS = {"User-Agent": "Mozilla/5.0"}
REQUEST_TIMEOUT = 15
YEARS_BACK = 2
SHARES_PER_LOT = 1000  # 1 張 = 1000 股

# Compiled from public news/brokerage reporting (2026), not an official
# TWSE/TPEx industry classification. See the commit this was added in for
# the specific articles each name/code came from.
WATCHLIST = [
    ("7823", "奧義賽博-KY"),
    ("6865", "偉康科技"),
    ("2471", "資通"),
    ("6214", "精誠"),
    ("7714", "創泓科技"),
    ("2468", "華經"),
    ("6148", "驊宏資"),
    ("4906", "台灣雲端"),
    ("3029", "零壹科技"),
    ("7765", "中華資安國際"),
    ("6112", "邁達特"),
]


def parse_ohlcv_row(row, volume_index: int, close_index: int, volume_scale: int):
    """Same parser as tools/backtest_momentum_screen.py. Returns None for
    non-trading rows (holidays print '--' or blanks)."""
    try:
        parts = str(row[0]).strip().split("/")
        if len(parts) != 3:
            return None
        year = int(parts[0])
        if year < 1911:
            year += 1911
        d = f"{year:04d}-{int(parts[1]):02d}-{int(parts[2]):02d}"
        close = float(str(row[close_index]).replace(",", ""))
        open_ = float(str(row[close_index - 3]).replace(",", ""))
        high = float(str(row[close_index - 2]).replace(",", ""))
        low = float(str(row[close_index - 1]).replace(",", ""))
        volume = float(str(row[volume_index]).replace(",", "")) * volume_scale
    except (ValueError, IndexError, TypeError):
        return None
    if close <= 0 or high <= 0 or low <= 0:
        return None
    return {"date": d, "open": open_, "high": high, "low": low, "close": close, "volume": volume}


def fetch_twse_month(code: str, ym: str) -> list[dict]:
    url = f"https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY?date={ym}&stockNo={code}&response=json"
    with urlopen(Request(url, headers=HEADERS), timeout=REQUEST_TIMEOUT) as resp:
        data = json.loads(resp.read())
    if data.get("stat") != "OK":
        return []
    return [r for row in data.get("data", []) if (r := parse_ohlcv_row(row, 1, 6, 1))]


def fetch_tpex_month(code: str, ym: str) -> list[dict]:
    d = f"{ym[:4]}/{ym[4:6]}/01"
    url = f"https://www.tpex.org.tw/www/zh-tw/afterTrading/tradingStock?code={code}&date={d}&id=&response=json"
    with urlopen(Request(url, headers=HEADERS), timeout=REQUEST_TIMEOUT) as resp:
        data = json.loads(resp.read())
    raw_rows = []
    for table in data.get("tables", []) or []:
        raw_rows.extend(table.get("data", []) or [])
    if not raw_rows:
        raw_rows = data.get("aaData", []) or data.get("data", []) or []
    return [r for row in raw_rows if (r := parse_ohlcv_row(row, 1, 6, 1000))]


def month_iter(start: date, end: date):
    cur = date(start.year, start.month, 1)
    while cur <= end:
        yield f"{cur.year:04d}{cur.month:02d}01"
        cur = date(cur.year + (cur.month == 12), cur.month % 12 + 1, 1)


def fetch_history_for_market(code: str, fetch) -> list[dict]:
    today = date.today()
    start = date(today.year - YEARS_BACK, today.month, 1)
    by_date: dict[str, dict] = {}
    for ym in month_iter(start, today):
        try:
            for row in fetch(code, ym):
                by_date[row["date"]] = row
        except Exception as e:  # noqa: BLE001
            print(f"warn: {code} {ym}: {e}", file=sys.stderr)
        time.sleep(0.3)
    return [by_date[d] for d in sorted(by_date)]


def fetch_history_auto(code: str) -> tuple[list[dict], str]:
    """Market (上市/上櫃) wasn't confirmed for every code in this list, so
    try TWSE (上市) first; if that comes back empty, try TPEx (上櫃)."""
    history = fetch_history_for_market(code, fetch_twse_month)
    if len(history) >= 25:
        return history, "上市"
    history = fetch_history_for_market(code, fetch_tpex_month)
    if len(history) >= 25:
        return history, "上櫃"
    return [], "unknown"


def pivot_points(history: list[dict]) -> dict:
    last = history[-1]
    h, l, c = last["high"], last["low"], last["close"]
    p = (h + l + c) / 3
    return {
        "basis_date": last["date"],
        "basis_high": round(h, 2),
        "basis_low": round(l, 2),
        "basis_close": round(c, 2),
        "pivot": round(p, 2),
        "r1": round(2 * p - l, 2),
        "r2": round(p + (h - l), 2),
        "s1": round(2 * p - h, 2),
        "s2": round(p - (h - l), 2),
    }


def status_for_stock(code: str, name: str, market: str, history: list[dict]) -> dict:
    closes = [r["close"] for r in history]
    highs = [r["high"] for r in history]
    lows = [r["low"] for r in history]
    volumes = [r["volume"] for r in history]
    n = len(history)
    i = n - 1

    month_line = sum(closes[i - 19 : i + 1]) / 20
    ret_10d = (closes[i] / closes[i - 10] - 1) * 100 if i >= 10 else None
    amplitude = (highs[i] - lows[i]) / closes[i - 1] * 100 if closes[i - 1] > 0 else None
    vol_5d_max = max(volumes[i - 4 : i + 1])
    high_5d_max = max(highs[i - 4 : i + 1])
    avg_vol_5d = statistics.mean(volumes[i - 4 : i + 1])

    return {
        "code": code,
        "name": name,
        "market": market,
        "last_date": history[-1]["date"],
        "close": round(closes[i], 2),
        "pivot_points": pivot_points(history),
        "conditions": {
            "above_month_line": {"met": closes[i] > month_line, "close": round(closes[i], 2), "month_line": round(month_line, 2)},
            "return_10d_over_5pct": {"met": ret_10d is not None and ret_10d > 5, "return_10d_pct": round(ret_10d, 2) if ret_10d is not None else None},
            "amplitude_over_3pct": {"met": amplitude is not None and amplitude > 3, "amplitude_pct": round(amplitude, 2) if amplitude is not None else None},
            "volume_5d_high": {"met": volumes[i] >= vol_5d_max, "volume": volumes[i], "max_5d": vol_5d_max},
            "high_5d_high": {"met": highs[i] >= high_5d_max, "high": highs[i], "max_5d": high_5d_max},
            "avg_volume_5d_over_1000_lots": {"met": avg_vol_5d > 1000 * SHARES_PER_LOT, "avg_volume_5d_lots": round(avg_vol_5d / SHARES_PER_LOT, 1)},
        },
    }


def main() -> int:
    results = []
    for code, name in WATCHLIST:  # fixed watchlist order -- never resorted by how many conditions are met
        history, market = fetch_history_auto(code)
        if len(history) < 25:
            results.append({"code": code, "name": name, "error": f"只取到 {len(history)} 個交易日，資料不足（可能代碼或市場別有誤）"})
            continue
        results.append(status_for_stock(code, name, market, history))

    out = {
        "generated_at": date.today().isoformat(),
        "universe_note": (
            "這11檔是公開新聞／券商報導中被歸類為「資安概念股」的公司，整理自多篇不同時間點的報導，"
            "不是證交所/櫃買中心的官方分類，也不是推薦買進——名單只代表「市場上這樣稱呼它們」這件事實。"
        ),
        "conditions_legend": [
            "股價位於月線（20日均線）之上",
            "10日漲幅大於5%",
            "股價1日振幅（(最高-最低)/前一日收盤）大於3%",
            "成交量創5日新高",
            "股價盤中最高價創5日新高",
            "5日均量大於1000張",
        ],
        "disclaimer": (
            "純粹顯示每檔股票目前每個條件是否成立的事實，刻意不排序、不計分、不標記「符合幾項」，"
            "也不是買進/觀察建議。"
        ),
        "pivot_points_disclaimer": (
            "樞紐點（pivot/R1/R2/S1/S2）是用最近一個完整交易日的高低收盤價，依傳統公式算出下一交易日的"
            "參考價位，純粹是對歷史價格做算術，不是預測股價會在哪裡止跌或止漲，也不是買賣建議。"
        ),
        "stocks": results,
    }
    with open("data/momentum_screen_status_security.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
        f.write("\n")
    for r in results:
        if "error" in r:
            print(f"{r['code']} {r['name']}: {r['error']}")
        else:
            met = [k for k, v in r["conditions"].items() if v["met"]]
            print(f"{r['code']} {r['name']} ({r['market']}, {r['last_date']}): {len(met)}/6 conditions true")
    return 0


if __name__ == "__main__":
    sys.exit(main())
