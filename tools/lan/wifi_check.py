#!/usr/bin/env python3
"""Wi-Fi 診斷:讀取目前連線、量測延遲,並給出提速建議。

用法:python wifi_check.py [--speed]
支援 Windows / macOS / Linux,只用標準函式庫,不會更改任何設定。
--speed 會從 Cloudflare 下載約 25 MB 測試對外網速。
"""
import argparse
import platform
import re
import statistics
import subprocess
import sys
import time
import urllib.request
from collections import Counter

SYSTEM = platform.system()


def run(*cmd, timeout=40):
    try:
        raw = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             timeout=timeout).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""
    # 中文 Windows 的 netsh 可能輸出 UTF-8 或 Big5 (cp950)
    for enc in ("utf-8", "cp950"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass
    return raw.decode("utf-8", "replace")


def band_of(channel):
    return "2.4" if channel <= 14 else "5"


def parse_windows(text):
    """盡量用「值」而非欄位名稱判斷,因為 netsh 的欄位會隨系統語言改變。"""
    info, rates = {}, []
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, value = (s.strip() for s in line.split(":", 1))
        if key == "SSID":
            info["ssid"] = value
        elif re.fullmatch(r"\d+%", value):
            info["signal"] = int(value[:-1])
        elif re.match(r"802\.11", value):
            info["phy"] = value
        elif re.fullmatch(r"(2\.4|5|6) ?GHz", value):
            info["band"] = value.replace("GHz", "").strip()
        elif re.search(r"channel|通道|頻道|信道", key, re.I) and value.isdigit():
            info["channel"] = int(value)
        elif "Mbps" in key:
            m = re.match(r"[\d.]+", value)
            if m:
                rates.append(float(m.group()))
    if rates:
        info["rate"] = min(rates)
    return info


def parse_macos(text):
    parts = text.split("Current Network Information:", 1)
    if len(parts) < 2:
        return {}
    cur = parts[1].split("Other Local Wi-Fi Networks:", 1)[0]
    info = {}
    m = re.search(r"^\s*(\S.*):\s*$", cur, re.M)
    if m:
        info["ssid"] = m.group(1)
    m = re.search(r"PHY Mode: (.+)", cur)
    if m:
        info["phy"] = m.group(1).strip()
    m = re.search(r"Channel: (\d+)(?: \((2|2\.4|5|6)GHz(?:, (\d+)MHz)?)?", cur)
    if m:
        info["channel"] = int(m.group(1))
        if m.group(2):
            info["band"] = "2.4" if m.group(2).startswith("2") else m.group(2)
        if m.group(3):
            info["width"] = int(m.group(3))
    m = re.search(r"Signal / Noise: (-\d+) dBm", cur)
    if m:
        info["signal"] = max(0, min(100, 2 * (int(m.group(1)) + 100)))
    m = re.search(r"Transmit Rate: ([\d.]+)", cur)
    if m:
        info["rate"] = float(m.group(1))
    return info


def parse_linux(text):
    for line in text.splitlines():
        f = line.split(":", 5)
        if len(f) == 6 and f[0] == "yes":
            freq = int(re.match(r"\d+", f[2]).group())
            return {"channel": int(f[1]), "signal": int(f[4]), "ssid": f[5],
                    "band": "2.4" if freq < 3000 else "5" if freq < 5945 else "6",
                    "rate": float(re.match(r"[\d.]+", f[3]).group())}
    return {}


def read_wifi():
    """回傳 (目前連線資訊, 附近基地台頻道清單, 原始輸出)。"""
    if SYSTEM == "Windows":
        raw = run("netsh", "wlan", "show", "interfaces")
        near = run("netsh", "wlan", "show", "networks", "mode=bssid")
        channels = re.findall(r"^\s*(?:Channel|通道|頻道|信道)\s*:\s*(\d+)", near, re.M | re.I)
        info = parse_windows(raw)
    elif SYSTEM == "Darwin":
        raw = run("system_profiler", "SPAirPortDataType")
        channels = re.findall(r"Channel: (\d+)", raw.split("Other Local Wi-Fi Networks:", 1)[-1])
        info = parse_macos(raw)
    else:
        raw = run("nmcli", "-t", "-f", "ACTIVE,CHAN,FREQ,RATE,SIGNAL,SSID", "dev", "wifi")
        channels = re.findall(r"^(?:yes|no):(\d+):", raw, re.M)
        info = parse_linux(raw)
    if "band" not in info and "channel" in info:
        info["band"] = band_of(info["channel"])
    return info, [int(c) for c in channels], raw


def gateway():
    if SYSTEM == "Windows":
        m = re.search(r"0\.0\.0\.0\s+0\.0\.0\.0\s+(\d+(?:\.\d+){3})", run("route", "print", "-4"))
    elif SYSTEM == "Darwin":
        m = re.search(r"gateway: (\S+)", run("route", "-n", "get", "default"))
    else:
        m = re.search(r"default via (\S+)", run("ip", "route"))
    return m.group(1) if m else None


def parse_ping(text):
    # 每個成功回應都帶 TTL,藉此排除統計行
    return [float(m.group(1)) for line in text.splitlines() if "ttl" in line.lower()
            for m in [re.search(r"[=<]\s*([\d.]+)\s*ms", line)] if m]


def ping(host, count=15):
    times = parse_ping(run("ping", "-n" if SYSTEM == "Windows" else "-c", str(count), host))
    if not times:
        return None
    return {"avg": statistics.mean(times), "max": max(times),
            "loss": max(0, 100 * (count - len(times)) / count)}


def internet_speed(size=25_000_000):
    req = urllib.request.Request(f"https://speed.cloudflare.com/__down?bytes={size}",
                                 headers={"User-Agent": "Mozilla/5.0"})
    start, got = time.perf_counter(), 0
    with urllib.request.urlopen(req, timeout=30) as r:
        while True:
            chunk = r.read(65536)
            if not chunk:
                break
            got += len(chunk)
    return got * 8 / (time.perf_counter() - start) / 1e6


def advise(info, channels, gw, net, speed):
    tips = []
    band, signal, rate = info.get("band"), info.get("signal"), info.get("rate")
    if band == "2.4":
        tips.append("目前在 2.4 GHz:改連 5 GHz(或 6 GHz)網路,通常是提升最大的一步。"
                    "若兩個頻段同名,到路由器把 5 GHz 設成不同名稱再連。")
        c = info.get("channel")
        if c and c not in (1, 6, 11):
            tips.append(f"2.4 GHz 頻道 {c} 會與鄰近頻道重疊,請改用 1、6 或 11。")
        near = [x for x in channels if x <= 14]
        if near:
            load = {k: sum(abs(x - k) < 5 for x in near) for k in (1, 6, 11)}
            best = min(load, key=load.get)
            tips.append(f"附近 2.4 GHz 干擾最少的頻道是 {best}"
                        f"(重疊基地台數:{', '.join(f'ch{k}={v}' for k, v in load.items())})。")
    if signal is not None and signal < 60:
        tips.append(f"訊號只有約 {signal}%:靠近路由器,或把路由器移到房屋中央、高處、"
                    "遠離金屬與微波爐;距離無法改善就加裝 Mesh(節點間最好接網路線)。")
    if info.get("phy") and re.search(r"802\.11(n|g|b|a)\b", info["phy"]) and "/" not in info["phy"]:
        tips.append(f"連線規格是舊的 {info['phy']}:確認路由器與網卡都支援 Wi-Fi 5/6,並更新網卡驅動。")
    if info.get("width") and info["width"] < 80 and band in ("5", "6"):
        tips.append(f"頻寬只有 {info['width']} MHz:在路由器把 5 GHz 頻寬設為 80 MHz。")
    if gw and (gw["loss"] > 0 or gw["avg"] > 15):
        tips.append("到路由器的延遲或掉包偏高:瓶頸在 Wi-Fi 這一段(干擾、距離或路由器過載),"
                    "先重開路由器、更新韌體,固定不動的裝置改接網路線。")
    elif gw and net and (net["loss"] > 0 or net["avg"] - gw["avg"] > 40):
        tips.append("Wi-Fi 正常但對外延遲或掉包偏高:問題較可能在電信業者或數據機。")
    if speed and rate:
        if speed > rate * 0.35:
            tips.append("實測網速已接近這條 Wi-Fi 連線的實際上限(約為連線速率的一半),應先改善 Wi-Fi。")
        else:
            tips.append("實測網速遠低於 Wi-Fi 連線速率:瓶頸較可能是方案頻寬或電信業者。"
                        "接網路線再測一次,若仍相同就要升級方案。")
    return tips or ["沒有發現明顯問題。要更快請改接網路線,或升級網路方案。"]


def main():
    ap = argparse.ArgumentParser(description="Wi-Fi 診斷與提速建議")
    ap.add_argument("--speed", action="store_true", help="測試對外下載速度(約用 25 MB 流量)")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    print("讀取 Wi-Fi 資訊並量測延遲,約需 30 秒…\n")
    info, channels, raw = read_wifi()
    if not info.get("channel"):
        print("讀不到 Wi-Fi 連線:可能是接網路線、Wi-Fi 未開,或系統權限不足"
              "(Windows 11 需開啟定位服務)。原始輸出:\n" + (raw.strip()[:2000] or "(無)") + "\n")
    labels = (("ssid", "網路名稱", ""), ("band", "頻段", " GHz"), ("channel", "頻道", ""),
              ("width", "頻寬", " MHz"), ("phy", "規格", ""), ("signal", "訊號", "%"),
              ("rate", "連線速率", " Mbps"))
    for key, label, unit in labels:
        if key in info:
            print(f"{label}:{info[key]}{unit}")
    if channels:
        print("附近頻道:" + "、".join(f"ch{c}×{n}" for c, n in sorted(Counter(channels).items())))

    gw_ip = gateway()
    gw = ping(gw_ip) if gw_ip else None
    net = ping("1.1.1.1")
    for label, r in ((f"到路由器 {gw_ip}", gw), ("到網際網路", net)):
        print(f"{label}:" + (f"平均 {r['avg']:.0f} ms,最高 {r['max']:.0f} ms,掉包 {r['loss']:.0f}%"
                             if r else "無回應(對方可能封鎖 ping)"))
    speed = None
    if args.speed:
        try:
            speed = internet_speed()
            print(f"對外下載:{speed:.0f} Mbps")
        except OSError as e:
            print(f"對外測速失敗:{e}")

    if info.get("channel"):
        print("\n建議:")
        for i, tip in enumerate(advise(info, channels, gw, net, speed), 1):
            print(f"{i}. {tip}")


if __name__ == "__main__":
    main()
