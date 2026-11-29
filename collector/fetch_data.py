#!/usr/bin/env python3
"""Thu dữ liệu nến cho forex, vàng, cổ phiếu Mỹ và cổ phiếu VN, ghi ra data/*.json.

Chạy định kỳ bằng GitHub Actions (xem .github/workflows/collect.yml).
Chỉ dùng thư viện chuẩn của Python.

Biến môi trường:
  OANDA_TOKEN  token OANDA (tuỳ chọn). Không có thì forex/vàng lấy từ Yahoo.
  OANDA_ENV    practice (mặc định) hoặc live
  TFS          các khung cần thu, mặc định 5m,15m,1h,4h,1d
"""
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "data")
TFS = [t.strip() for t in os.environ.get("TFS", "5m,15m,1h,4h,1d").split(",") if t.strip()]
OANDA_TOKEN = os.environ.get("OANDA_TOKEN", "").strip()
OANDA_HOST = "api-fxtrade.oanda.com" if os.environ.get("OANDA_ENV") == "live" else "api-fxpractice.oanda.com"
VN_INDEX = {"VNINDEX", "VN30", "HNXINDEX", "HNX30", "UPCOMINDEX"}
UA = {"User-Agent": "Mozilla/5.0 (compatible; tracker-collector/1.0)"}


def get_json(url, headers=None):
    req = urllib.request.Request(url, headers={**UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def canon(s):
    return re.sub(r"[^A-Z0-9]", "", re.sub(r"=X$", "", s.upper()))


def aggregate(candles, secs):
    out, cur = [], None
    for t, o, h, l, c in candles:
        b = t // secs * secs
        if cur is None or cur[0] != b:
            if cur:
                out.append(cur)
            cur = [b, o, h, l, c]
        else:
            cur[2] = max(cur[2], h)
            cur[3] = min(cur[3], l)
            cur[4] = c
    if cur:
        out.append(cur)
    return out


DAY = 86400
SPAN = {"1m": 5, "5m": 30, "15m": 60, "30m": 90, "1h": 90, "4h": 90, "1d": 3650, "1w": 7300, "1M": 9000}


def oanda(sym, tf):
    g = {"1m": "M1", "5m": "M5", "15m": "M15", "30m": "M30", "1h": "H1", "4h": "H4", "1d": "D", "1w": "W", "1M": "M"}[tf]
    c = canon(sym)
    if not re.fullmatch(r"[A-Z]{6}", c):
        raise ValueError("OANDA cần cặp 6 chữ cái")
    url = f"https://{OANDA_HOST}/v3/instruments/{c[:3]}_{c[3:]}/candles?granularity={g}&count=1500&price=M"
    d = get_json(url, {"Authorization": "Bearer " + OANDA_TOKEN})
    out = []
    for k in d["candles"]:
        t = int(datetime.strptime(k["time"][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp())
        m = k["mid"]
        out.append([t, float(m["o"]), float(m["h"]), float(m["l"]), float(m["c"])])
    return out


def yahoo_symbol(cat, sym):
    s = sym.strip().upper()
    if cat in ("forex", "gold"):
        c = canon(s)
        if c == "XAUUSD":
            return "GC=F"
        if c == "XAGUSD":
            return "SI=F"
        return c + "=X" if re.fullmatch(r"[A-Z]{6}", c) else s
    return s


def yahoo(cat, sym, tf):
    iv, rg = {"1m": ("1m", "7d"), "5m": ("5m", "60d"), "15m": ("15m", "60d"), "30m": ("30m", "60d"),
              "1h": ("60m", "730d"), "4h": ("60m", "730d"), "1d": ("1d", "10y"),
              "1w": ("1wk", "20y"), "1M": ("1mo", "max")}[tf]
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(yahoo_symbol(cat, sym))}?interval={iv}&range={rg}"
    r = get_json(url)["chart"]["result"][0]
    q = r["indicators"]["quote"][0]
    out = []
    for i, t in enumerate(r["timestamp"]):
        if q["close"][i] is not None and q["open"][i] is not None:
            out.append([t, q["open"][i], q["high"][i], q["low"][i], q["close"][i]])
    return aggregate(out, 4 * 3600) if tf == "4h" else out


def dnse(sym, tf):
    res = {"1m": "1", "5m": "5", "15m": "15", "30m": "30", "1h": "1H", "4h": "1H", "1d": "1D", "1w": "1W"}.get(tf)
    if not res:
        raise ValueError("DNSE không có khung " + tf)
    s = sym.strip().upper()
    to = int(time.time())
    typ = "index" if s in VN_INDEX else "stock"
    d = get_json(f"https://services.entrade.com.vn/chart-api/v2/ohlcs/{typ}?from={to - SPAN[tf] * DAY}&to={to}&symbol={s}&resolution={res}")
    if not d.get("t"):
        raise ValueError("DNSE không có dữ liệu " + s)
    out = [[int(t), d["o"][i], d["h"][i], d["l"][i], d["c"][i]] for i, t in enumerate(d["t"])]
    return aggregate(out, 4 * 3600) if tf == "4h" else out


def vndirect(sym, tf):
    res = {"1m": "1", "5m": "5", "15m": "15", "30m": "30", "1h": "60", "4h": "60", "1d": "D", "1w": "W", "1M": "M"}[tf]
    s = sym.strip().upper()
    to = int(time.time())
    d = get_json(f"https://dchart-api.vndirect.com.vn/dchart/history?resolution={res}&symbol={s}&from={to - SPAN[tf] * DAY}&to={to}")
    if d.get("s") != "ok":
        raise ValueError("VNDirect không có dữ liệu " + s)
    out = [[int(t), d["o"][i], d["h"][i], d["l"][i], d["c"][i]] for i, t in enumerate(d["t"])]
    return aggregate(out, 4 * 3600) if tf == "4h" else out


def fetch(cat, sym, tf):
    if cat == "vn":
        try:
            return dnse(sym, tf), "DNSE"
        except Exception:
            return vndirect(sym, tf), "VNDirect"
    if cat in ("forex", "gold") and OANDA_TOKEN:
        try:
            return oanda(sym, tf), "OANDA"
        except Exception as e:
            print(f"  OANDA lỗi ({e}), chuyển sang Yahoo")
    return yahoo(cat, sym, tf), "Yahoo"


def main():
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(ROOT, "watchlist.json"), encoding="utf-8") as f:
        items = json.load(f)
    now = datetime.now(timezone.utc).isoformat()
    failed = 0
    for it in items:
        cat, sym = it["cat"], it["sym"]
        key = f"{cat}_{canon(sym)}"
        for tf in TFS:
            try:
                candles, src = fetch(cat, sym, tf)
                if len(candles) < 2:
                    raise ValueError("quá ít nến")
                candles = sorted({c[0]: c for c in candles}.values())
                with open(os.path.join(OUT, f"{key}_{tf}.json"), "w", encoding="utf-8") as f:
                    json.dump({"updated": now, "source": src, "candles": candles}, f, separators=(",", ":"))
                print(f"ok   {key} {tf} {len(candles)} nến ({src})")
            except Exception as e:
                failed += 1
                print(f"lỗi  {key} {tf}: {e}", file=sys.stderr)
            time.sleep(0.3)
    print(f"xong, {failed} lỗi")


if __name__ == "__main__":
    main()
