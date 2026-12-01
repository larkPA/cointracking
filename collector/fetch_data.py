#!/usr/bin/env python3
"""Thu nến, ghi data/*.json cho trang web và gửi cảnh báo EMA cắt nhau qua Telegram.

Nguồn: crypto = Binance/OKX; vàng và forex = OANDA (cần OANDA_TOKEN) hoặc Yahoo; cổ phiếu VN = DNSE/VNDirect.

Chỉ dùng thư viện chuẩn. Chạy bằng GitHub Actions (xem .github/workflows/).

Tham số:
  --kind live|static|all   live = crypto qua Binance/OKX, static = vàng/forex/cổ phiếu (mặc định all)
  --cats a,b               giới hạn loại tài sản: crypto,gold,forex,us,vn
  --alerts-only            chỉ cảnh báo, không ghi file nến
  --no-alert-cats a,b      ghi nến nhưng không cảnh báo cho các loại này (tránh báo trùng giữa 2 workflow)
  --state FILE             file lưu các cảnh báo đã gửi (mặc định data/alerts_state.json)

Biến môi trường:
  TFS          khung ghi file cho trang web       (mặc định 15m,1h,4h,1d,1w)
  ALERT_TFS    khung quét cảnh báo                (mặc định 15m,1h,4h,1d)
  TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID   gửi cảnh báo, thiếu thì chỉ in ra log
  OANDA_TOKEN, OANDA_ENV                 forex/vàng qua OANDA, thiếu thì dùng Yahoo
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "data")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
      "Accept": "application/json,text/plain,*/*"}
DEFAULT_CFG = {"pairs": [[10, 20], [50, 200]], "price_emas": [10, 200], "tfs": ["15m", "1h", "4h", "1d", "1w", "1M"]}
CFG = dict(DEFAULT_CFG)
try:                                    # alerts.json (xuất từ trang web) quyết định cặp EMA, EMA giá và khung giờ
    with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "alerts.json"), encoding="utf-8") as _f:
        CFG.update(json.load(_f))
except Exception:  # noqa: BLE001
    pass
PAIRS = [tuple(p) for p in CFG["pairs"]]
SEC = {"1m": 60, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "4h": 14400, "1d": 86400, "1w": 604800, "1M": 2592000}
SPAN = {"1m": 5, "5m": 30, "15m": 60, "30m": 90, "1h": 90, "4h": 90, "1d": 3650, "1w": 7300, "1M": 9000}
DAY = 86400
VN_INDEX = {"VNINDEX", "VN30", "HNXINDEX", "HNX30", "UPCOMINDEX"}
OANDA_TOKEN = os.environ.get("OANDA_TOKEN", "").strip()
OANDA_HOST = "api-fxtrade.oanda.com" if os.environ.get("OANDA_ENV") == "live" else "api-fxpractice.oanda.com"
TG_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TG_CHAT = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
OKBAR = {"1m": "1m", "5m": "5m", "15m": "15m", "30m": "30m", "1h": "1H", "4h": "4H", "1d": "1Dutc", "1w": "1Wutc", "1M": "1Mutc"}


def split_env(name, default):
    return [t.strip() for t in os.environ.get(name, default).split(",") if t.strip()]


# ---------- tiện ích ----------
def get_json(url, headers=None, data=None, retries=3):
    """GET/POST JSON, thử lại khi bị giới hạn (429) hoặc lỗi máy chủ (5xx)."""
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, data=data, headers={**UA, **(headers or {})})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            last = e
            if e.code not in (429, 500, 502, 503, 504):
                break
        except Exception as e:  # noqa: BLE001
            last = e
        time.sleep(2 * (i + 1))
    raise last


def canon(s):
    return re.sub(r"[^A-Z0-9]", "", re.sub(r"=X$", "", s.upper()))


def canon_crypto(s):
    x = re.sub(r"[^A-Z0-9]", "", s.upper())
    return x if re.search(r"(USDT|USDC)$", x) else x + "USDT"


def is_live(it):
    return it.get("cat") == "crypto" and it.get("ex") in ("binance", "okx")


def item_key(it):
    if is_live(it):
        return f"{it['cat']}_{it['ex']}_{it.get('mk', 'spot')}_{canon_crypto(it['sym'])}"
    return f"{it['cat']}_{canon(it['sym'])}"


def title(it):
    if is_live(it):
        return canon_crypto(it["sym"]) + (" (Binance" if it["ex"] == "binance" else " (OKX") + (" Futures)" if it.get("mk") == "perp" else " Spot)")
    return it["sym"].upper()


def aggregate(candles, secs):
    out, cur = [], None
    for t, o, h, l, c, v in candles:
        b = t // secs * secs
        if cur is None or cur[0] != b:
            if cur:
                out.append(cur)
            cur = [b, o, h, l, c, v]
        else:
            cur[2] = max(cur[2], h)
            cur[3] = min(cur[3], l)
            cur[4] = c
            cur[5] += v
    if cur:
        out.append(cur)
    return out


# ---------- nguồn dữ liệu (trả về [[t,o,h,l,c,v], ...]) ----------
def binance(it, tf):
    sym = canon_crypto(it["sym"])
    q = f"symbol={sym}&interval={tf}&limit=1000"
    if it.get("mk") == "perp":
        urls = [f"https://fapi.binance.com/fapi/v1/klines?{q}"]
    else:
        urls = [f"https://data-api.binance.vision/api/v3/klines?{q}", f"https://api.binance.com/api/v3/klines?{q}"]
    err = None
    for u in urls:
        try:
            d = get_json(u)
            return [[k[0] // 1000, float(k[1]), float(k[2]), float(k[3]), float(k[4]), float(k[5])] for k in d]
        except Exception as e:  # noqa: BLE001
            err = e
    raise err


def okx_inst(sym, mk):
    q = "USDC" if sym.endswith("USDC") else "USDT"
    b = sym[: -len(q)]
    return f"{b}-{q}-SWAP" if mk == "perp" else f"{b}-{q}"


def okx(it, tf):
    inst = okx_inst(canon_crypto(it["sym"]), it.get("mk", "spot"))
    out, after = [], ""
    for _ in range(3):
        d = get_json(f"https://www.okx.com/api/v5/market/candles?instId={inst}&bar={OKBAR[tf]}&limit=300{after}")
        if d.get("code") not in (None, "0"):
            raise ValueError(d.get("msg") or "OKX lỗi")
        rows = d.get("data") or []
        for r in rows:
            out.append([int(r[0]) // 1000, float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5])])
        if len(rows) < 300:
            break
        after = "&after=" + rows[-1][0]
    if not out:
        raise ValueError("OKX không có dữ liệu " + inst)
    return out


def oanda(sym, tf):
    g = {"1m": "M1", "5m": "M5", "15m": "M15", "30m": "M30", "1h": "H1", "4h": "H4", "1d": "D", "1w": "W", "1M": "M"}[tf]
    c = re.sub(r"USDT$", "USD", canon(sym))
    if not re.fullmatch(r"[A-Z]{6}", c):
        raise ValueError("OANDA cần cặp 6 chữ cái")
    d = get_json(f"https://{OANDA_HOST}/v3/instruments/{c[:3]}_{c[3:]}/candles?granularity={g}&count=1500&price=M",
                 {"Authorization": "Bearer " + OANDA_TOKEN})
    out = []
    for k in d["candles"]:
        t = int(datetime.strptime(k["time"][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp())
        m = k["mid"]
        out.append([t, float(m["o"]), float(m["h"]), float(m["l"]), float(m["c"]), float(k.get("volume", 0))])
    return out


def yahoo_symbol(cat, sym):
    s = sym.strip().upper()
    if cat in ("forex", "gold"):
        c = canon(s)
        if c in ("XAUUSD", "XAUUSDT"):
            return "GC=F"
        if c in ("XAGUSD", "XAGUSDT"):
            return "SI=F"
        return c + "=X" if re.fullmatch(r"[A-Z]{6}", c) else s
    return s


def yahoo(cat, sym, tf):
    iv, rg = {"1m": ("1m", "7d"), "5m": ("5m", "60d"), "15m": ("15m", "60d"), "30m": ("30m", "60d"),
              "1h": ("60m", "730d"), "4h": ("60m", "730d"), "1d": ("1d", "10y"),
              "1w": ("1wk", "20y"), "1M": ("1mo", "max")}[tf]
    path = f"/v8/finance/chart/{urllib.parse.quote(yahoo_symbol(cat, sym))}?interval={iv}&range={rg}"
    last = None
    r = None
    for host in ("query1", "query2"):                      # Yahoo hay chặn IP của GitHub, thử cả hai máy chủ
        try:
            r = get_json(f"https://{host}.finance.yahoo.com{path}")["chart"]["result"][0]
            break
        except Exception as e:  # noqa: BLE001
            last = e
    if r is None:
        raise last
    q = r["indicators"]["quote"][0]
    vols = q.get("volume") or [0] * len(r["timestamp"])
    out = []
    for i, t in enumerate(r["timestamp"]):
        if q["close"][i] is not None and q["open"][i] is not None:
            out.append([t, q["open"][i], q["high"][i], q["low"][i], q["close"][i], vols[i] or 0])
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
    v = d.get("v") or [0] * len(d["t"])
    out = [[int(t), d["o"][i], d["h"][i], d["l"][i], d["c"][i], v[i] or 0] for i, t in enumerate(d["t"])]
    return aggregate(out, 4 * 3600) if tf == "4h" else out


def vndirect(sym, tf):
    res = {"1m": "1", "5m": "5", "15m": "15", "30m": "30", "1h": "60", "4h": "60", "1d": "D", "1w": "W", "1M": "M"}[tf]
    s = sym.strip().upper()
    to = int(time.time())
    d = get_json(f"https://dchart-api.vndirect.com.vn/dchart/history?resolution={res}&symbol={s}&from={to - SPAN[tf] * DAY}&to={to}")
    if d.get("s") != "ok":
        raise ValueError("VNDirect không có dữ liệu " + s)
    v = d.get("v") or [0] * len(d["t"])
    out = [[int(t), d["o"][i], d["h"][i], d["l"][i], d["c"][i], v[i] or 0] for i, t in enumerate(d["t"])]
    return aggregate(out, 4 * 3600) if tf == "4h" else out


def fetch_static(cat, sym, tf):
    if cat == "vn":
        try:
            return dnse(sym, tf), "DNSE"
        except Exception:  # noqa: BLE001
            return vndirect(sym, tf), "VNDirect"
    if cat in ("forex", "gold") and OANDA_TOKEN:
        try:
            return oanda(sym, tf), "OANDA"
        except Exception as e:  # noqa: BLE001
            print(f"  OANDA lỗi ({e}), chuyển sang Yahoo")
    return yahoo(cat, sym, tf), "Yahoo"


def fetch(it, tf):
    if not is_live(it):
        return fetch_static(it["cat"], it["sym"], tf)
    first = it["ex"]
    for ex in (first, "okx" if first == "binance" else "binance"):   # runner GitHub ở Mỹ, Binance futures có thể bị chặn
        try:
            fn = binance if ex == "binance" else okx
            return fn({**it, "ex": ex}, tf), ex
        except Exception as e:  # noqa: BLE001
            print(f"  {ex} lỗi: {e}", file=sys.stderr)
    raise RuntimeError("không lấy được dữ liệu")


# ---------- EMA và cảnh báo ----------
def ema(vals, n):
    out = [None] * len(vals)
    if len(vals) < n:
        return out
    k = 2 / (n + 1)
    e = sum(vals[:n]) / n
    out[n - 1] = e
    for i in range(n, len(vals)):
        e = vals[i] * k + e * (1 - k)
        out[i] = e
    return out


def find_crosses(candles, lookback=2):
    """Tìm các lần cắt ở `lookback` nến đã đóng gần nhất (bỏ nến đang chạy)."""
    closed = candles[:-1]
    closes = [c[4] for c in closed]
    res = []
    for f, s in PAIRS:
        if len(closed) < s + 2:
            continue
        a, b = ema(closes, f), ema(closes, s)
        for i in range(max(1, len(closed) - lookback), len(closed)):
            if a[i] is None or b[i] is None or a[i - 1] is None or b[i - 1] is None:
                continue
            d0, d1 = a[i - 1] - b[i - 1], a[i] - b[i]
            if d0 <= 0 < d1:
                res.append((f, s, "up", closed[i][0], closed[i][4]))
            elif d0 >= 0 > d1:
                res.append((f, s, "down", closed[i][0], closed[i][4]))
    return res


def find_price_crosses(candles, lookback=2):
    """Giá đóng cửa cắt lên/xuống EMA n ở `lookback` nến đã đóng gần nhất."""
    closed = candles[:-1]
    closes = [c[4] for c in closed]
    res = []
    for n in CFG["price_emas"]:
        if len(closed) < n + 2:
            continue
        a = ema(closes, n)
        for i in range(max(1, len(closed) - lookback), len(closed)):
            if a[i] is None or a[i - 1] is None:
                continue
            d0, d1 = closes[i - 1] - a[i - 1], closes[i] - a[i]
            if d0 <= 0 < d1:
                res.append((n, "up", closed[i][0], closed[i][4]))
            elif d0 >= 0 > d1:
                res.append((n, "down", closed[i][0], closed[i][4]))
    return res


def due(tf, now):
    """Khung 5m/15m/30m quét mọi lượt; khung từ 1h trở lên chỉ quét 15 phút đầu mỗi giờ (nến đóng đúng giờ UTC)."""
    return tf in ("1m", "5m", "15m", "30m") or time.gmtime(now).tm_min < 15


def send_telegram(text):
    if not TG_TOKEN or not TG_CHAT:
        print("[chưa cấu hình Telegram]", text)
        return
    body = json.dumps({"chat_id": TG_CHAT, "text": text}).encode()
    try:
        get_json(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage", {"Content-Type": "application/json"}, body)
    except Exception as e:  # noqa: BLE001
        print("Telegram lỗi:", e, file=sys.stderr)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--kind", choices=["live", "static", "all"], default="all")
    ap.add_argument("--cats", default="")
    ap.add_argument("--alerts-only", action="store_true")
    ap.add_argument("--no-alert-cats", default="")
    ap.add_argument("--state", default=os.path.join("data", "alerts_state.json"))
    args = ap.parse_args()

    tfs_write = [] if args.alerts_only else split_env("TFS", "15m,1h,4h,1d,1w")
    tfs_alert = split_env("ALERT_TFS", ",".join(CFG["tfs"]))
    cats = {c.strip() for c in args.cats.split(",") if c.strip()}
    no_alert = {c.strip() for c in args.no_alert_cats.split(",") if c.strip()}

    with open(os.path.join(ROOT, "watchlist.json"), encoding="utf-8") as f:
        items = json.load(f)
    items = [it for it in items
             if (not cats or it["cat"] in cats)
             and (args.kind == "all" or (args.kind == "live") == is_live(it))]

    state_path = os.path.join(ROOT, args.state)
    try:
        with open(state_path, encoding="utf-8") as f:
            seen = json.load(f).get("seen", [])
    except Exception:  # noqa: BLE001
        seen = []
    seen_set, changed = set(seen), False

    os.makedirs(OUT, exist_ok=True)
    now_iso = datetime.now(timezone.utc).isoformat()
    now = time.time()
    failed = 0
    for it in items:
        key = item_key(it)
        for tf in dict.fromkeys(tfs_write + [t for t in tfs_alert if due(t, now)]):
            try:
                candles, src = fetch(it, tf)
                candles = sorted({c[0]: c for c in candles}.values())
                if len(candles) < 2:
                    raise ValueError("quá ít nến")
                if tf in tfs_write:
                    with open(os.path.join(OUT, f"{key}_{tf}.json"), "w", encoding="utf-8") as f:
                        json.dump({"updated": now_iso, "source": src, "candles": candles}, f, separators=(",", ":"))
                if tf in tfs_alert and it["cat"] not in no_alert:
                    events = [(f"{fa}/{sl}", d, t, price,
                               f"EMA{fa} {'cắt lên (golden cross)' if d == 'up' else 'cắt xuống (death cross)'} EMA{sl}")
                              for fa, sl, d, t, price in find_crosses(candles)]
                    events += [(f"P{n}", d, t, price, f"giá {'vượt lên trên' if d == 'up' else 'xuống dưới'} EMA{n}")
                               for n, d, t, price in find_price_crosses(candles)]
                    for tag, d, t, price, what in events:
                        k = f"{key}|{tf}|{tag}|{d}|{t}"
                        if k in seen_set:
                            continue
                        seen_set.add(k)
                        changed = True
                        if t >= now - 3 * SEC[tf]:       # chỉ báo tín hiệu còn mới
                            vn = datetime.fromtimestamp(t + SEC[tf], timezone(timedelta(hours=7))).strftime("%H:%M %d/%m")
                            icon = "🟢" if d == "up" else "🔴"
                            send_telegram(f"{icon} {title(it)} {tf}: {what}\nGiá {price:g} · nến đóng lúc {vn} (giờ VN)")
                print(f"ok   {key} {tf} {len(candles)} nến ({src})")
            except Exception as e:  # noqa: BLE001
                failed += 1
                print(f"lỗi  {key} {tf}: {e}", file=sys.stderr)
            time.sleep(0.2)

    if changed:
        with open(state_path, "w", encoding="utf-8") as f:
            json.dump({"seen": list(seen_set)[-1000:]}, f, separators=(",", ":"))
    print(f"xong, {failed} lỗi")


if __name__ == "__main__":
    main()
