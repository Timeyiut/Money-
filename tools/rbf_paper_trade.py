#!/usr/bin/env python3
"""中磊期貨 (RBF) 當沖模擬下單。只讀報價、只記錄模擬成交，沒有任何下單功能。

報價來源：永豐 Shioaji API 的模擬模式 (需永豐帳戶與 API Key)。
安裝:  pip install shioaji
金鑰:  在自己電腦設定環境變數 SJ_API_KEY、SJ_SEC_KEY (不要寫進檔案或傳給別人)
用法:
  python rbf_paper_trade.py --demo    用假資料跑一遍，不需帳號
  python rbf_paper_trade.py --check   登入並印出合約與收到的報價
  python rbf_paper_trade.py           盤中執行 (請在 9:00 前啟動)
"""
import csv
import os
import queue
import sys
import time
from datetime import datetime, time as dtime, timedelta, timezone

# ---------- 可調參數 ----------
UNDERLYING = "5388"     # 中磊
ROOT = "RBF"            # 中磊股票期貨
MONTH = "202701"        # 交易月份
SHARES = 2000           # 每口股數
LOTS = 1
FEE = 50                # 手續費 (單邊/口)
TAX_RATE = 0.00002      # 期交稅率
MARGIN_RATE = 0.135
STOP = 1.0              # 停損距離 (元)
TARGET = 2.0            # 目標距離 (元)
MAX_RANGE = 2.0         # 開盤區間超過此值就不做
MAX_SPREAD = 0.5        # 買賣價差超過此值不進場
MAX_LOSSES = 2          # 當日虧損筆數上限
NEAR_LIMIT = 0.095      # 漲跌超過 9.5% 不開新倉
LOG_FILE = "rbf_paper_log.csv"

OR_START = dtime(9, 0)
OR_END, ENTRY_END, FLAT_AT = dtime(9, 15), dtime(12, 30), dtime(13, 20)
TPE = timezone(timedelta(hours=8))
HEADER = ["方向", "進場價", "停損價", "目標價", "出場價", "淨損益", "口數",
          "日期", "進場理由", "成本", "保證金", "進場時間", "出場時間", "出場原因"]


def num(value):
    try:
        return float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return 0.0


def connect():
    """以模擬模式登入，回傳 (api, 合約, 合約資訊, 事件佇列)。"""
    import shioaji as sj
    key, secret = os.environ.get("SJ_API_KEY"), os.environ.get("SJ_SEC_KEY")
    if not key or not secret:
        sys.exit("請先設定環境變數 SJ_API_KEY 與 SJ_SEC_KEY")
    api = sj.Shioaji(simulation=True)   # 固定模擬模式，請勿修改
    api.login(api_key=key, secret_key=secret)
    stock = api.contracts.get(UNDERLYING)
    for contract in api.contracts.futures_by_underlying(stock):
        code = contract.code
        if code.startswith(ROOT) and not code.endswith(("R1", "R2")):
            info = api.contracts.info(contract)
            if str(info.delivery_month) == MONTH:
                break
    else:
        sys.exit("找不到 %s %s 合約" % (ROOT, MONTH))
    events = queue.Queue()

    @api.on_tick_fop_v1()
    def on_tick(exchange, tick):
        if not tick.simtrade:           # 略過試撮
            events.put((tick.datetime, {"last": float(tick.close)}))

    @api.on_bidask_fop_v1()
    def on_bidask(exchange, ba):
        if not ba.simtrade and ba.bid_price and ba.ask_price:  # 鎖漲跌停時可能是空列表
            events.put((ba.datetime, {"bid": float(ba.bid_price[0]),
                                      "ask": float(ba.ask_price[0])}))

    api.subscribe(contract, quote_type=sj.QuoteType.Tick)
    api.subscribe(contract, quote_type=sj.QuoteType.BidAsk)
    return api, contract, info, events


class Trader:
    def __init__(self, log_file=LOG_FILE, full_range=True):
        self.log_file = log_file
        self.full_range = full_range    # 是否從 9:00 前就開始收報價
        self.high = self.low = None
        self.position = None
        self.losses = 0
        self.armed = True   # 出場後價格要回到區間內，才能再進場
        self.trades = []

    def on_quote(self, now, q):
        last, bid, ask, ref = q["last"], q["bid"], q["ask"], q["ref"]
        t = now.time()
        if self.position:
            self._manage(now, q)
            return
        if last <= 0 or t < OR_START:
            return
        if t < OR_END:
            self.high = last if self.high is None else max(self.high, last)
            self.low = last if self.low is None else min(self.low, last)
            return
        if (t >= ENTRY_END or self.high is None or not self.full_range
                or self.high - self.low > MAX_RANGE or self.losses >= MAX_LOSSES):
            return
        if self.low <= last <= self.high:
            self.armed = True
            return
        if not self.armed or ref <= 0 or abs(last / ref - 1) >= NEAR_LIMIT:
            return
        if bid <= 0 or ask <= 0 or ask - bid > MAX_SPREAD:
            return
        if last > self.high and last > ref:
            self._open(now, "做多", ask, "突破開盤區間高 %.1f" % self.high)
        elif last < self.low and last < ref:
            self._open(now, "做空", bid, "跌破開盤區間低 %.1f" % self.low)

    def _open(self, now, side, price, reason):
        sign = 1 if side == "做多" else -1
        self.position = {"side": side, "sign": sign, "entry": price,
                         "stop": price - sign * STOP, "target": price + sign * TARGET,
                         "reason": reason, "time": now.strftime("%H:%M:%S")}
        self.armed = False
        print("%s 模擬%s @ %.1f  停損 %.1f  目標 %.1f" % (
            self.position["time"], side, price,
            self.position["stop"], self.position["target"]))

    def _manage(self, now, q):
        p = self.position
        exit_price = q["bid"] if p["sign"] == 1 else q["ask"]
        if exit_price <= 0:
            print("警告：沒有對手價 (可能鎖漲跌停)，無法平倉")
            return
        move = (exit_price - p["entry"]) * p["sign"]
        if move <= -STOP + 1e-9:
            self.close(now, exit_price, "停損")
        elif move >= TARGET - 1e-9:
            self.close(now, exit_price, "停利")
        elif now.time() >= FLAT_AT:
            self.close(now, exit_price, "收盤前平倉")

    def close(self, now, price, why):
        p = self.position
        tax = sum(round(x * SHARES * TAX_RATE) for x in (p["entry"], price))
        cost = LOTS * (2 * FEE + tax)
        pnl = round((price - p["entry"]) * p["sign"] * SHARES * LOTS - cost)
        row = [p["side"], p["entry"], round(p["stop"], 2), round(p["target"], 2), price,
               pnl, LOTS, now.strftime("%Y-%m-%d"), p["reason"], cost,
               round(p["entry"] * SHARES * MARGIN_RATE * LOTS),
               p["time"], now.strftime("%H:%M:%S"), why]
        self.trades.append(row)
        self.position = None
        if pnl < 0:
            self.losses += 1
        with open(self.log_file, "a", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            if f.tell() == 0:
                writer.writerow(HEADER)
            writer.writerow(row)
        print("%s %s平倉 @ %.1f  淨損益 %+d  (%s)" % (row[12], p["side"], price, pnl, why))

    def abandon(self, now, why):
        """收盤前仍拿不到有效報價、無法平倉時，把部位寫進記錄，避免憑空消失不留痕跡。"""
        p = self.position
        row = [p["side"], p["entry"], round(p["stop"], 2), round(p["target"], 2), "",
               "", LOTS, now.strftime("%Y-%m-%d"), p["reason"], "",
               round(p["entry"] * SHARES * MARGIN_RATE * LOTS),
               p["time"], now.strftime("%H:%M:%S"), why]
        self.position = None
        with open(self.log_file, "a", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            if f.tell() == 0:
                writer.writerow(HEADER)
            writer.writerow(row)
        print("%s %s未能平倉 (%s)，部位懸空，已記錄於 %s，請自行確認後續" % (
            row[12], p["side"], why, self.log_file))


def losses_today(log_file, today):
    """重新啟動時，沿用當天已經虧損的筆數。"""
    try:
        with open(log_file, encoding="utf-8-sig") as f:
            return sum(1 for r in csv.DictReader(f)
                       if r["日期"] == today and num(r["淨損益"]) < 0)
    except FileNotFoundError:
        return 0


def demo():
    trader = Trader("rbf_demo_log.csv")
    path = [("09:00:30", 94.0), ("09:05:00", 94.8), ("09:10:00", 93.9),
            ("09:20:00", 95.0), ("09:40:00", 97.2),     # 做多 -> 停利
            ("10:00:00", 94.5), ("10:30:00", 93.5),     # 回區間, 再跌破 -> 做空
            ("10:45:00", 94.8),                         # 停損
            ("13:20:00", 94.0)]
    for stamp, price in path:
        now = datetime.strptime("2026-12-23 " + stamp, "%Y-%m-%d %H:%M:%S")
        trader.on_quote(now, {"last": price, "bid": price - 0.1,
                              "ask": price + 0.1, "ref": 93.7})
    print("測試完成，共 %d 筆，合計 %+d 元" % (
        len(trader.trades), sum(r[5] for r in trader.trades)))
    return trader


def now_tpe():
    return datetime.now(TPE).replace(tzinfo=None)


def run(api, info, events):
    started = now_tpe()
    trader = Trader(full_range=started.time() < OR_START)
    trader.losses = losses_today(LOG_FILE, started.strftime("%Y-%m-%d"))
    if not trader.full_range:
        print("注意：9:00 之後才啟動，沒有完整開盤區間，今天不會進場。")
    q = {"last": 0.0, "bid": 0.0, "ask": 0.0, "ref": float(info.reference)}
    print("監看 %s%s，參考價 %.1f。只做模擬記帳，按 Ctrl+C 結束。" % (ROOT, MONTH, q["ref"]))
    heard, warned, shown = time.time(), 0, 0
    try:
        while now_tpe().time() < dtime(13, 45):
            try:
                stamp, update = events.get(timeout=1)
            except queue.Empty:
                if time.time() - heard > 300 and time.time() - warned > 300:
                    print("警告：5 分鐘沒收到報價%s" % (
                        " (目前有模擬部位!)" if trader.position else ""))
                    warned = time.time()
                # 沒有新報價也要準時平倉
                if trader.position and now_tpe().time() >= FLAT_AT:
                    trader.on_quote(now_tpe(), q)
                continue
            heard = time.time()
            q.update(update)
            trader.on_quote(stamp.replace(tzinfo=None), q)
            if time.time() - shown > 60:
                print("%s 成交 %.1f 買 %.1f 賣 %.1f 區間 %s~%s" % (
                    stamp.strftime("%H:%M:%S"), q["last"], q["bid"], q["ask"],
                    trader.low, trader.high))
                shown = time.time()
    except KeyboardInterrupt:
        pass
    if trader.position:
        price = q["bid"] if trader.position["sign"] == 1 else q["ask"]
        if price > 0:
            trader.close(now_tpe(), price, "程式中止")
        else:
            trader.abandon(now_tpe(), "程式中止時仍無報價，無法平倉")
    print("本次 %d 筆，合計 %+d 元，紀錄在 %s" % (
        len(trader.trades), sum(r[5] for r in trader.trades), LOG_FILE))
    return trader


def main():
    if "--demo" in sys.argv:
        demo()
        return
    api, contract, info, events = connect()
    try:
        if "--check" in sys.argv:
            print("合約:", contract.code, "月份:", info.delivery_month,
                  "參考價:", info.reference, "漲停:", info.limit_up,
                  "跌停:", info.limit_down)
            print("等 20 秒看有沒有報價 (休市時沒有屬正常)...")
            time.sleep(20)
            print("收到 %d 筆" % events.qsize())
            while not events.empty():
                print(events.get())
        else:
            run(api, info, events)
    finally:
        api.logout()


if __name__ == "__main__":
    main()
