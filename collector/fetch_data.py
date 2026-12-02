#!/usr/bin/env python3
"""Thu nến và chạy bộ tín hiệu: cảnh báo EMA, tín hiệu lệnh (entry/SL/TP), theo dõi lệnh, gửi Telegram.

Hai chế độ:
  --mode data      ghi data/*.json (nến vàng/forex/cổ phiếu) cho các biểu đồ trên trang web
  --mode signals   quét cảnh báo, tạo và theo dõi lệnh; trạng thái lưu ở data/alerts_fast.json và data/trades.json

Chỉ xử lý những mã có trong watchlist.json (trang web đồng bộ danh sách này lên GitHub).
Cấu hình cảnh báo đọc từ alerts.json (xuất từ trang web).

Biến môi trường: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, OANDA_TOKEN, OANDA_ENV, TFS (khung ghi file ở chế độ data).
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
DEFAULT_FILTERS = {                      # mode: off = không dùng, score = cộng điểm, required = bắt buộc
    "trend": {"mode": "required", "min": 2},
    "fib": {"mode": "required", "min": 0.30, "max": 0.80},
    "candle": {"mode": "required"},
    "ema": {"mode": "score"},
    "vp": {"mode": "score"},
    "volume": {"mode": "score"},
    "rr": {"mode": "required", "min": 1.0},
}
DEFAULT_CFG = {
    "pairs": [[10, 20], [50, 200]],
    "price_emas": [10, 200],
    "price_min_tf": "15m",                  # báo giá cắt EMA chỉ từ khung này trở lên
    "tfs": ["15m", "1h", "4h", "1d", "1w", "1M"],
    "trade": {"on": True, "tfs": ["15m", "1h", "4h", "1d"], "min_score": 6, "expiry_candles": 80,
              "sl_atr": 0.3, "tp2_ext": 0.618, "filters": DEFAULT_FILTERS},
}
CFG = json.loads(json.dumps(DEFAULT_CFG))
try:                                    # alerts.json (xuất từ trang web) ghi đè mặc định
    with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "alerts.json"), encoding="utf-8") as _f:
        _c = json.load(_f)
    _t = _c.pop("trade", {})
    _flt = _t.pop("filters", {})
    CFG.update(_c)
    CFG["trade"].update(_t)
    for _k, _v in _flt.items():
        CFG["trade"]["filters"].setdefault(_k, {}).update(_v)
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


def tcbs(sym, tf):
    res = {"1m": "1", "5m": "5", "15m": "15", "30m": "30", "1h": "60", "4h": "60", "1d": "D", "1w": "W", "1M": "M"}[tf]
    s_ = sym.strip().upper()
    typ = "index" if s_ in VN_INDEX else "stock"
    d = get_json(f"https://apipubaws.tcbs.com.vn/stock-insight/v1/stock/bars-long-term?ticker={s_}&type={typ}&resolution={res}&to={int(time.time())}&countBack=1000")
    rows = d.get("data") or []
    if not rows:
        raise ValueError("TCBS không có dữ liệu " + s_)
    out = []
    for r in rows:
        t = int(datetime.fromisoformat(str(r["tradingDate"]).replace("Z", "+00:00")).timestamp())
        out.append([t, r["open"], r["high"], r["low"], r["close"], r.get("volume") or 0])
    return aggregate(out, 4 * 3600) if tf == "4h" else out


def fetch_static(cat, sym, tf):
    if cat == "vn":                                         # nguồn trong nước: VNDirect, TCBS, DNSE
        errs = []
        for name, fn in (("VNDirect", vndirect), ("TCBS", tcbs), ("DNSE", dnse)):
            try:
                return fn(sym, tf), name
            except Exception as e:  # noqa: BLE001
                errs.append(f"{name}: {e}")
        raise RuntimeError(" | ".join(errs))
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


# ====================================================================
# Chỉ báo
# ====================================================================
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


def atr(d, n=14):
    if len(d) < n + 1:
        return 0.0
    s = 0.0
    for i in range(len(d) - n, len(d)):
        h, l, pc = d[i][2], d[i][3], d[i - 1][4]
        s += max(h - l, abs(h - pc), abs(l - pc))
    return s / n


def zigzag(d):
    """ZigZag theo ngưỡng 3 lần ATR. Phần tử cuối là cực trị đang hình thành (prov=True)."""
    n = len(d)
    if n < 60:
        return []
    thr = max(atr(d, 50) * 3, d[-1][4] * 0.004)
    hi, lo, dr = (0, d[0][2]), (0, d[0][3]), 0
    piv = []
    for i in range(1, n):
        h, l = d[i][2], d[i][3]
        if dr == 0:
            if h > hi[1]:
                hi = (i, h)
            if l < lo[1]:
                lo = (i, l)
            if h - lo[1] >= thr and lo[0] <= hi[0]:
                piv.append({"i": lo[0], "p": lo[1], "k": "L"})
                dr = 1
            elif hi[1] - l >= thr and hi[0] <= lo[0]:
                piv.append({"i": hi[0], "p": hi[1], "k": "H"})
                dr = -1
        elif dr == 1:
            if h > hi[1]:
                hi = (i, h)
            elif hi[1] - l >= thr:
                piv.append({"i": hi[0], "p": hi[1], "k": "H"})
                dr, lo = -1, (i, l)
        else:
            if l < lo[1]:
                lo = (i, l)
            elif h - lo[1] >= thr:
                piv.append({"i": lo[0], "p": lo[1], "k": "L"})
                dr, hi = 1, (i, h)
    if dr == 1:
        piv.append({"i": hi[0], "p": hi[1], "k": "H", "prov": True})
    elif dr == -1:
        piv.append({"i": lo[0], "p": lo[1], "k": "L", "prov": True})
    return piv


def volume_profile(d, i0, i1, nb=48):
    seg = d[i0:i1 + 1]
    if len(seg) < 5:
        return None
    lo, hi = min(c[3] for c in seg), max(c[2] for c in seg)
    step = (hi - lo) / nb
    if step <= 0:
        return None
    anyv = any(c[5] > 0 for c in seg)
    bins = [0.0] * nb
    for c in seg:
        v = c[5] if anyv else 1.0
        a, b = min(nb - 1, int((c[3] - lo) / step)), min(nb - 1, int((c[2] - lo) / step))
        w = v / (b - a + 1)
        for k in range(a, b + 1):
            bins[k] += w
    poc = max(range(nb), key=lambda k: bins[k])
    total, l, u, acc = sum(bins), poc, poc, bins[poc]
    while acc < 0.7 * total and (l > 0 or u < nb - 1):
        dn = bins[l - 1] if l > 0 else -1
        up = bins[u + 1] if u < nb - 1 else -1
        if up >= dn:
            u += 1
            acc += bins[u]
        else:
            l -= 1
            acc += bins[l]
    return {"poc": lo + (poc + .5) * step, "vah": lo + (u + 1) * step, "val": lo + l * step}


def trend_score(closes, em, piv):
    """Điểm xu hướng từ -5 đến +5: giá/EMA200, EMA50/EMA200, EMA100/EMA200, dốc EMA50, cấu trúc đỉnh đáy."""
    i, s = len(closes) - 1, 0
    e200, e100, e50 = em[200][i], em[100][i], em[50][i]
    if e200 is not None:
        s += 1 if closes[i] > e200 else -1
    if e50 is not None and e200 is not None:
        s += 1 if e50 > e200 else -1
    if e100 is not None and e200 is not None:      # không dùng EMA20 để nhịp hồi ngắn không làm sai lệch xu hướng
        s += 1 if e100 > e200 else -1
    if e50 is not None and i >= 10 and em[50][i - 10] is not None:
        s += 1 if e50 > em[50][i - 10] else -1
    hs = [p for p in piv if p["k"] == "H"]
    ls = [p for p in piv if p["k"] == "L"]
    if len(hs) >= 2 and len(ls) >= 2:
        if hs[-1]["p"] > hs[-2]["p"] and ls[-1]["p"] > ls[-2]["p"]:
            s += 1
        elif hs[-1]["p"] < hs[-2]["p"] and ls[-1]["p"] < ls[-2]["p"]:
            s -= 1
    return s


def trend_label(s):
    if s >= 4:
        return f"Tăng mạnh ({s:+d}/5)"
    if s >= 2:
        return f"Tăng ({s:+d}/5)"
    if s <= -4:
        return f"Giảm mạnh ({s:+d}/5)"
    if s <= -2:
        return f"Giảm ({s:+d}/5)"
    return f"Đi ngang / chưa rõ ({s:+d}/5)"


# ====================================================================
# Bộ logic tín hiệu lệnh
# ====================================================================
def analyze(closed, T):
    """Tìm tín hiệu vào lệnh ở nến đã đóng cuối cùng của `closed`.

    Thuận cấu trúc sóng (ZigZag): giá hồi về vùng Fibonacci của sóng gần nhất, có nến xác nhận.
    Mỗi yếu tố trong T["filters"] có chế độ off / score / required (xem DEFAULT_FILTERS).
    """
    F = T["filters"]
    n = len(closed)
    if n < 120:
        return None
    closes = [c[4] for c in closed]
    em = {k: ema(closes, k) for k in (10, 20, 50, 100, 200)}
    a = atr(closed, 14)
    if a <= 0:
        return None
    piv = zigzag(closed)
    if len(piv) < 3:
        return None
    last = n - 1
    aa, bb, pb = piv[-3], piv[-2], piv[-1]
    if pb["k"] == "L" and bb["k"] == "H" and aa["k"] == "L":
        side = "long"
    elif pb["k"] == "H" and bb["k"] == "L" and aa["k"] == "H":
        side = "short"
    else:
        return None
    sg = 1 if side == "long" else -1
    leg = abs(bb["p"] - aa["p"])
    if leg < 2.5 * a:
        return None
    r = (bb["p"] - pb["p"]) * sg / leg                      # độ sâu hồi
    fb = F["fib"]
    lo, hi = (fb["min"], fb["max"]) if fb["mode"] == "required" else (0.10, 0.95)
    if not lo <= r <= hi or last - pb["i"] > 3:
        return None
    t_s = trend_score(closes, em, piv)
    if F["trend"]["mode"] == "required" and sg * t_s < F["trend"]["min"]:
        return None
    t, o, h, l, cl, v = closed[last]
    rng = (h - l) or 1e-12
    prev = closed[last - 1]
    if side == "long":
        pin = (cl - l) / rng >= 0.6 and cl > o
        engulf = prev[4] < prev[1] and cl >= prev[1] and o <= prev[4] and cl > o
    else:
        pin = (h - cl) / rng >= 0.6 and cl < o
        engulf = prev[4] > prev[1] and cl <= prev[1] and o >= prev[4] and cl < o
    if F["candle"]["mode"] == "required" and not (pin or engulf):
        return None
    entry = cl
    sl = pb["p"] - sg * T["sl_atr"] * a
    risk = abs(entry - sl)
    if risk <= 0 or risk > 8 * a:
        return None
    tp1 = bb["p"]
    tp2 = bb["p"] + sg * T["tp2_ext"] * leg
    if (tp1 - entry) * sg <= 0:
        return None
    rr1, rr2 = (tp1 - entry) * sg / risk, (tp2 - entry) * sg / risk
    if F["rr"]["mode"] == "required" and rr1 < F["rr"]["min"]:
        return None
    # ---- chấm điểm hợp lưu (mỗi yếu tố ở chế độ off thì không tính, kể cả điểm tối đa) ----
    score, mx, why = 0, 0, []
    ts_ = sg * t_s
    if F["trend"]["mode"] != "off":
        mx += 2
        if ts_ >= 2:
            score += 2 if ts_ >= 4 else 1
            why.append(f"Xu hướng {'tăng' if side == 'long' else 'giảm'} ({t_s:+d}/5), giao dịch thuận xu hướng")
    if fb["mode"] != "off":
        mx += 2
        zone = "vàng 0.5-0.618" if 0.5 <= r <= 0.65 else "0.382-0.786"
        pts = 2 if 0.5 <= r <= 0.65 else (1 if fb["min"] <= r <= fb["max"] else 0)
        score += pts
        if pts:
            why.append(f"Giá hồi {r * 100:.1f}% sóng {fp(aa['p'])} → {fp(bb['p'])}, nằm vùng Fibo {zone}")
    if F["candle"]["mode"] != "off":
        mx += 1
        if engulf or pin:
            score += 1
            why.append("Nến xác nhận: nhấn chìm " + ("tăng" if side == "long" else "giảm") if engulf
                       else "Nến xác nhận: râu từ chối " + ("dưới" if side == "long" else "trên"))
    if F["ema"]["mode"] != "off":
        mx += 1
        touched = [k for k in (20, 50, 100, 200) if em[k][last] is not None and
                   min(abs(pb["p"] - em[k][last]), abs(cl - em[k][last])) <= 0.5 * a]
        if F["ema"]["mode"] == "required" and not touched:
            return None
        if touched:
            score += 1
            why.append("Hợp lưu EMA" + "/".join(str(k) for k in touched) + (" làm hỗ trợ" if side == "long" else " làm kháng cự"))
    vp = None
    if F["vp"]["mode"] != "off":
        mx += 2
        vp = volume_profile(closed, max(0, aa["i"]), last)
        near = []
        if vp:
            lvl = vp["val"] if side == "long" else vp["vah"]
            near = [nm for nm, x in (("POC", vp["poc"]), ("VAL" if side == "long" else "VAH", lvl))
                    if abs(pb["p"] - x) <= 0.6 * a or abs(cl - x) <= 0.6 * a]
        if F["vp"]["mode"] == "required" and not near:
            return None
        if near:
            score += 1
            why.append("Hợp lưu Volume Profile: " + ", ".join(near))
        if vp and ((side == "long" and cl > vp["poc"]) or (side == "short" and cl < vp["poc"])):
            score += 1
            why.append(f"Giá {'trên' if side == 'long' else 'dưới'} POC {fp(vp['poc'])} (vùng giá trị có lợi)")
    if F["volume"]["mode"] != "off":
        mx += 1
        vols = [c[5] for c in closed[-21:-1]]
        spike = bool(vols) and sum(vols) > 0 and v >= 1.2 * (sum(vols) / len(vols))
        if F["volume"]["mode"] == "required" and not spike:
            return None
        if spike:
            score += 1
            why.append(f"Volume nến tín hiệu gấp {v / (sum(vols) / len(vols)):.1f} lần trung bình 20 nến")
    if F["rr"]["mode"] != "off":
        mx += 1
        if rr2 >= 2.5:
            score += 1
            why.append(f"Tỷ lệ lợi nhuận/rủi ro tốt (TP2 = {rr2:.1f}R)")
    if score * 10 < T["min_score"] * mx:                # điểm tối thiểu quy về thang 10, tự co theo số yếu tố đang bật
        return None
    return {"side": side, "entry": entry, "sl": sl, "tp1": tp1, "tp2": tp2, "risk": risk,
            "rr1": rr1, "rr2": rr2, "score": score, "max_score": mx, "reasons": why, "trend": trend_label(t_s),
            "fib": {"a": {"t": closed[aa["i"]][0], "p": aa["p"]}, "b": {"t": closed[bb["i"]][0], "p": bb["p"]}, "r": round(r, 3)},
            "vp": vp, "candle_t": t, "anchor_t": closed[bb["i"]][0]}


def track(tr, candles, expiry):
    """Theo dõi lệnh theo nến (mô phỏng): TP1 chốt 50% rồi dời SL về entry, TP2 chốt phần còn lại.
    Nếu một nến chạm cả SL và TP thì tính SL (thận trọng). Trả về danh sách sự kiện mới."""
    evs = []
    if tr["status"] == "closed":
        return evs
    lg = tr["side"] == "long"
    e, sl, tp1, tp2, rr1, rr2, risk = tr["entry"], tr["sl"], tr["tp1"], tr["tp2"], tr["rr1"], tr["rr2"], tr["risk"]
    state = tr["status"]

    def close(res, price, t, r):
        tr.update(status="closed", result=res, exit_price=price, exit_t=t, r=round(r, 2) + 0.0, closed_at=int(time.time()))
        evs.append(("close", price, t))

    for t, o, h, l, cl, _ in candles:
        if state == "open":
            if t <= tr["entry_t"]:
                continue
            if (l <= sl) if lg else (h >= sl):
                close("SL", sl, t, -1.0)
                return evs
            if (h >= tp1) if lg else (l <= tp1):
                state, tr["status"], tr["tp1_t"] = "tp1", "tp1", t
                evs.append(("tp1", tp1, t))
                if (h >= tp2) if lg else (l <= tp2):
                    close("TP2", tp2, t, 0.5 * rr1 + 0.5 * rr2)
                    return evs
        else:
            if t < tr["tp1_t"]:
                continue
            if t > tr["tp1_t"] and ((l <= e) if lg else (h >= e)):
                close("BE", e, t, 0.5 * rr1)
                return evs
            if (h >= tp2) if lg else (l <= tp2):
                close("TP2", tp2, t, 0.5 * rr1 + 0.5 * rr2)
                return evs
    bars = sum(1 for c in candles if c[0] > tr["entry_t"])
    if bars > expiry:
        mtm = (candles[-1][4] - e) / risk * (1 if lg else -1)
        close("EXPIRED", candles[-1][4], candles[-1][0], (0.5 * rr1 + 0.5 * mtm) if state == "tp1" else mtm)
    return evs


def stats(trades):
    cl = [t for t in trades if t["status"] == "closed"]
    return {"total": len(trades), "open": len(trades) - len(cl),
            "win": sum(1 for t in cl if t["r"] > 0.05), "loss": sum(1 for t in cl if t["r"] < -0.05),
            "be": sum(1 for t in cl if -0.05 <= t["r"] <= 0.05), "r": round(sum(t["r"] for t in cl), 2)}


# ====================================================================
# Định dạng tin nhắn Telegram (HTML)
# ====================================================================
VN_TZ = timezone(timedelta(hours=7))
TF_LABEL = {"1m": "1m", "5m": "5m", "15m": "15m", "30m": "30m", "1h": "1H", "4h": "4H", "1d": "1D", "1w": "1W", "1M": "1M"}
VENUE = {"forex": "Forex", "gold": "Vàng / hàng hoá", "us": "Cổ phiếu Mỹ", "vn": "Cổ phiếu Việt Nam"}
LINE = "━━━━━━━━━━━━━━━"


def fp(x):
    ax = abs(x)
    if ax >= 1000:
        return f"{x:,.2f}"
    if ax >= 1:
        return f"{x:,.4f}".rstrip("0").rstrip(".")
    return f"{x:.6g}"


def esc(t):
    return str(t).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def vt(t):
    return datetime.fromtimestamp(t, VN_TZ).strftime("%H:%M %d/%m/%Y")


def sym_key(it):
    return ("crypto:" + canon_crypto(it["sym"])) if it["cat"] == "crypto" else f"{it['cat']}:{canon(it['sym'])}"


def display(it):
    if it["cat"] == "crypto" and it.get("ex"):
        return canon_crypto(it["sym"]), ("Binance" if it["ex"] == "binance" else "OKX") + (" Futures" if it.get("mk") == "perp" else " Spot")
    return (canon(it["sym"]) if it["cat"] in ("forex", "gold") else it["sym"].upper()), VENUE.get(it["cat"], it["cat"])


def pc(a, b):
    return (b - a) / a * 100


def stars(score, mx=10):
    k = max(1, min(5, round(score / max(1, mx) * 5)))
    return "★" * k + "☆" * (5 - k)


def tagname(name):
    return "$" + esc(name)                      # dạng $XAUUSD để tìm kiếm trong Telegram


def emas_text(snap):
    return " · ".join(f"EMA{k} <code>{fp(snap[k])}</code>" for k in (10, 20, 50, 100, 200) if snap.get(k) is not None)


def msg_cross(name, venue, tf, e, snap, trend):
    up = e["dir"] == "up"
    if e["kind"] == "price":
        head = f"Giá đóng cửa {'vượt lên trên' if up else 'xuống dưới'} <b>EMA{e['n']}</b>"
        ev = snap.get(e["n"])
        extra = f"\n📐 EMA{e['n']}: <code>{fp(ev)}</code> (giá cách {pc(ev, snap['close']):+.2f}%)" if ev else ""
        title = f"GIÁ CẮT EMA{e['n']}"
    else:
        f_, s_ = e["f"], e["s"]
        nm = (" (golden cross)" if up else " (death cross)") if (f_, s_) == (50, 200) else ""
        head = f"<b>EMA{f_}</b> cắt {'lên' if up else 'xuống'} <b>EMA{s_}</b>{nm}"
        extra = ""
        title = f"EMA{f_} CẮT EMA{s_}"
    return (f"{'🟢' if up else '🔴'} <b>{tagname(name)}</b> · CẢNH BÁO {title}\n"
            f"{esc(venue)} · khung <b>{TF_LABEL.get(tf, tf)}</b>\n{head}\n{LINE}\n"
            f"🕒 Nến đóng {vt(e['t'] + SEC[tf])} (GMT+7)\n"
            f"💰 Giá đóng cửa: <code>{fp(snap['close'])}</code>{extra}\n"
            f"📊 {emas_text(snap)}\n📈 Xu hướng khung này: {esc(trend)}")


def msg_new(tr, st):
    lg = tr["side"] == "long"
    e, mx = tr["entry"], tr.get("max_score", 10)
    return (f"{'🟢' if lg else '🔴'} <b>{tagname(tr['name'])}</b> · LỆNH MỚI <b>#{tr['id']}</b> · <b>{'LONG' if lg else 'SHORT'}</b>\n"
            f"{esc(tr['venue'])} · khung <b>{TF_LABEL.get(tr['tf'], tr['tf'])}</b>\n"
            f"🕒 {vt(tr['entry_t'] + SEC[tr['tf']])} (GMT+7)\n{LINE}\n"
            f"📍 <b>Entry</b>  <code>{fp(e)}</code>\n"
            f"🛑 <b>SL</b>  <code>{fp(tr['sl'])}</code>  ({pc(e, tr['sl']):+.2f}%)\n"
            f"🎯 <b>TP1</b>  <code>{fp(tr['tp1'])}</code>  ({pc(e, tr['tp1']):+.2f}% · {tr['rr1']:.1f}R)\n"
            f"🎯 <b>TP2</b>  <code>{fp(tr['tp2'])}</code>  ({pc(e, tr['tp2']):+.2f}% · {tr['rr2']:.1f}R)\n{LINE}\n"
            f"⭐ Độ tin cậy: {stars(tr['score'], mx)} ({tr['score']}/{mx})\n"
            f"📈 Xu hướng: {esc(tr['trend'])}\n🧠 <b>Lý do vào lệnh</b>\n"
            + "\n".join("• " + esc(w) for w in tr["reasons"]) +
            f"\n{LINE}\n♻️ Quản lý: chốt 50% tại TP1 rồi dời SL về Entry; phần còn lại chốt tại TP2.\n"
            f"📊 Tổng hợp: {st['total']} lệnh · đang mở {st['open']} · thắng {st['win']} · thua {st['loss']} · hoà {st['be']} · {st['r']:+.2f}R\n"
            f"⚠️ Tín hiệu tham khảo, không phải lời khuyên đầu tư.")


def head_line(tr):
    return (f"<b>{tagname(tr['name'])}</b> · #{tr['id']} · {'LONG' if tr['side'] == 'long' else 'SHORT'} · "
            f"khung {TF_LABEL.get(tr['tf'], tr['tf'])}")


def msg_tp1(tr):
    return (f"🎯 {head_line(tr)} · <b>ĐẠT TP1</b>\n{LINE}\n"
            f"Entry <code>{fp(tr['entry'])}</code> → TP1 <code>{fp(tr['tp1'])}</code> ({pc(tr['entry'], tr['tp1']):+.2f}%)\n"
            f"✅ Chốt 50% (+{0.5 * tr['rr1']:.2f}R), dời SL về Entry <code>{fp(tr['entry'])}</code>\n"
            f"🎯 Còn lại hướng tới TP2 <code>{fp(tr['tp2'])}</code>")


def msg_close(tr, st):
    res = tr["result"]
    icon, label = {"TP2": ("✅", "ĐẠT TP2"), "SL": ("❌", "CHẠM SL"), "BE": ("➖", "HOÀ VỐN SAU TP1"),
                   "EXPIRED": ("⌛", "HẾT HẠN THEO DÕI")}[res]
    hold = max(0, (tr["exit_t"] - tr["entry_t"]) / 3600)
    hs = f"{hold:.1f} giờ" if hold < 48 else f"{hold / 24:.1f} ngày"
    return (f"{icon} {head_line(tr)} · <b>ĐÓNG LỆNH · {label}</b>\n{LINE}\n"
            f"📍 Entry <code>{fp(tr['entry'])}</code> → thoát <code>{fp(tr['exit_price'])}</code>\n"
            f"💵 Kết quả: <b>{tr['r']:+.2f}R</b> ({pc(tr['entry'], tr['exit_price']) * (1 if tr['side'] == 'long' else -1):+.2f}% giá)\n"
            f"🕒 Vào {vt(tr['entry_t'] + SEC[tr['tf']])} · thoát {vt(tr['exit_t'])} · giữ ~{hs}\n{LINE}\n"
            f"📊 Tổng hợp: {st['total']} lệnh · đang mở {st['open']} · thắng {st['win']} · thua {st['loss']} · hoà {st['be']} · <b>{st['r']:+.2f}R</b>")


OUTBOX = []                                     # tin chưa gửi được, lưu vào state để lượt sau gửi lại


def _tg_request(text, html):
    body = {"chat_id": TG_CHAT, "text": text, "disable_web_page_preview": True}
    if html:
        body["parse_mode"] = "HTML"
    req = urllib.request.Request(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


def send_telegram(text, ts=None):
    """Gửi có thử lại (429, lỗi mạng, lỗi định dạng HTML). Thất bại tạm thời thì xếp vào OUTBOX."""
    if not TG_TOKEN or not TG_CHAT:
        print("[chưa cấu hình Telegram]\n" + text + "\n")
        return True
    html, permanent = True, False
    for attempt in range(4):
        try:
            _tg_request(text, html)
            time.sleep(0.5)                     # tránh vượt giới hạn tốc độ của Telegram
            return True
        except urllib.error.HTTPError as e:
            try:
                info = json.loads(e.read().decode())
            except Exception:  # noqa: BLE001
                info = {}
            desc = str(info.get("description", ""))
            if e.code == 429:
                time.sleep(min(30, int((info.get("parameters") or {}).get("retry_after", 5)) + 1))
                continue
            if e.code == 400 and html and "parse" in desc.lower():
                text, html = re.sub(r"<[^>]+>", "", text), False      # lỗi định dạng: gửi lại dạng văn bản thường
                continue
            print(f"Telegram lỗi {e.code}: {desc}", file=sys.stderr)
            if e.code in (400, 401, 403, 404):
                permanent = True                # sai token / chat ID / bot bị chặn: gửi lại cũng vô ích
                break
        except Exception as e:  # noqa: BLE001
            print("Telegram lỗi mạng:", e, file=sys.stderr)
        time.sleep(2 * (attempt + 1))
    if not permanent:
        OUTBOX.append({"text": text, "ts": ts or int(time.time())})
    return False


# ====================================================================
# Cảnh báo EMA
# ====================================================================
def snapshot(closed, em, i):
    s = {"close": closed[i][4]}
    for k in (10, 20, 50, 100, 200):
        s[k] = em[k][i]
    return s


def ema_events(closed, em, tf, price_ok):
    """Sự kiện cắt ở 2 nến đã đóng gần nhất."""
    res, n = [], len(closed)
    closes = [c[4] for c in closed]
    for f, s in PAIRS:
        for i in range(max(1, n - 2), n):
            a0, a1, b0, b1 = em[f][i - 1], em[f][i], em[s][i - 1], em[s][i]
            if None in (a0, a1, b0, b1):
                continue
            d0, d1 = a0 - b0, a1 - b1
            if d0 <= 0 < d1:
                res.append({"kind": "ema", "f": f, "s": s, "dir": "up", "i": i, "t": closed[i][0], "tag": f"{f}/{s}"})
            elif d0 >= 0 > d1:
                res.append({"kind": "ema", "f": f, "s": s, "dir": "down", "i": i, "t": closed[i][0], "tag": f"{f}/{s}"})
    if price_ok:
        for k in CFG["price_emas"]:
            if k not in em:
                continue
            for i in range(max(1, n - 2), n):
                if em[k][i] is None or em[k][i - 1] is None:
                    continue
                d0, d1 = closes[i - 1] - em[k][i - 1], closes[i] - em[k][i]
                if d0 <= 0 < d1:
                    res.append({"kind": "price", "n": k, "dir": "up", "i": i, "t": closed[i][0], "tag": f"P{k}"})
                elif d0 >= 0 > d1:
                    res.append({"kind": "price", "n": k, "dir": "down", "i": i, "t": closed[i][0], "tag": f"P{k}"})
    return res


# ====================================================================
# Chạy
# ====================================================================
def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:  # noqa: BLE001
        return default


def save_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, separators=(",", ":"), ensure_ascii=False)


def boundary(tf, now):
    return int(now // (SEC[tf] if SEC[tf] <= 14400 else 86400))


def run_data(items):
    tfs = [t.strip() for t in os.environ.get("TFS", "15m,1h,4h,1d,1w").split(",") if t.strip()]
    now_iso = datetime.now(timezone.utc).isoformat()
    failed = 0
    for it in items:
        if is_live(it):
            continue
        key = item_key(it)
        for tf in tfs:
            try:
                candles, src = fetch(it, tf)
                candles = sorted({c[0]: c for c in candles}.values())
                if len(candles) < 2:
                    raise ValueError("quá ít nến")
                save_json(os.path.join(OUT, f"{key}_{tf}.json"), {"updated": now_iso, "source": src, "candles": candles})
                print(f"ok   {key} {tf} {len(candles)} nến ({src})")
            except Exception as e:  # noqa: BLE001
                failed += 1
                print(f"lỗi  {key} {tf}: {e}", file=sys.stderr)
            time.sleep(0.2)
    print(f"xong, {failed} lỗi")


def run_signals(items):
    now = time.time()
    state_path = os.path.join(OUT, "alerts_fast.json")
    trades_path = os.path.join(OUT, "trades.json")
    state = load_json(state_path, {})
    seen, sigseen, ev_state = set(state.get("seen", [])), set(state.get("sig", [])), dict(state.get("eval", {}))
    doc = load_json(trades_path, {"seq": 0, "trades": []})
    trades = doc["trades"]
    before = json.dumps(trades, sort_keys=True)
    tcfg = CFG["trade"]
    min_price_sec = SEC.get(CFG.get("price_min_tf", "15m"), 900)
    # gửi lại các tin còn tồn từ lượt trước (bỏ tin quá 6 giờ)
    pending, OUTBOX[:] = [m for m in state.get("outbox", []) if now - m["ts"] <= 21600], []
    for m in pending:
        send_telegram(m["text"], m["ts"])
    uniq = {}
    for it in items:                                    # cùng một mã trên nhiều sàn: chỉ quét một nguồn
        uniq.setdefault(sym_key(it), it)
    for sk, it in uniq.items():
        name, venue = display(it)
        tfs = list(dict.fromkeys(list(CFG["tfs"]) + (list(tcfg["tfs"]) if tcfg.get("on") else [])))
        for tf in tfs:
            if tf not in SEC:
                continue
            open_tr = [t for t in trades if t["status"] != "closed" and t["sym_key"] == sk and t["tf"] == tf]
            k, bd = f"{sk}|{tf}", boundary(tf, now)
            if not open_tr and ev_state.get(k, 0) >= bd:
                continue
            try:
                raw, src = fetch(it, tf)
            except Exception as e:  # noqa: BLE001
                print(f"lỗi  {k}: {e}", file=sys.stderr)
                continue
            candles = sorted({c[0]: c for c in raw}.values())
            ev_state[k] = bd
            # ---- theo dõi lệnh đang mở ----
            for tr in open_tr:
                for kind, price, t in track(tr, candles, tcfg.get("expiry_candles", 80)):
                    send_telegram(msg_tp1(tr) if kind == "tp1" else msg_close(tr, stats(trades)))
            closed = candles[:-1]
            if len(closed) < 30:
                continue
            closes = [c[4] for c in closed]
            em = {k_: ema(closes, k_) for k_ in (10, 20, 50, 100, 200)}
            # ---- cảnh báo EMA ----
            if tf in CFG["tfs"]:
                trend = trend_label(trend_score(closes, em, zigzag(closed))) if len(closed) >= 60 else "chưa đủ dữ liệu"
                for e in ema_events(closed, em, tf, SEC[tf] >= min_price_sec and bool(CFG["price_emas"])):
                    if e["kind"] == "ema" and (e["f"], e["s"]) not in PAIRS:
                        continue
                    sk_ = f"{sk}|{tf}|{e['tag']}|{e['dir']}|{e['t']}"
                    if sk_ in seen:
                        continue
                    seen.add(sk_)
                    if e["t"] >= now - 3 * SEC[tf]:
                        send_telegram(msg_cross(name, venue, tf, e, snapshot(closed, em, e["i"]), trend))
            # ---- tín hiệu lệnh mới (xét nến đóng cuối và nến liền trước, phòng khi lượt quét bị trễ) ----
            still_open = any(t["status"] != "closed" and t["sym_key"] == sk and t["tf"] == tf for t in trades)
            if tcfg.get("on") and tf in tcfg["tfs"] and not still_open:
                for cut in (0, 1):
                    sig = analyze(closed[:len(closed) - cut], tcfg)
                    if not sig:
                        continue
                    kd = f"{sk}|{tf}|{sig['side']}|{sig['anchor_t']}"
                    if kd in sigseen:
                        continue
                    sigseen.add(kd)
                    tr = {"sym_key": sk, "key": item_key(it), "name": name, "venue": venue, "tf": tf,
                          "side": sig["side"], "entry": sig["entry"], "sl": sig["sl"], "tp1": sig["tp1"], "tp2": sig["tp2"],
                          "rr1": sig["rr1"], "rr2": sig["rr2"], "risk": sig["risk"], "score": sig["score"],
                          "max_score": sig["max_score"], "reasons": sig["reasons"], "trend": sig["trend"], "fib": sig["fib"],
                          "vp": sig["vp"], "entry_t": sig["candle_t"], "created": int(now), "status": "open",
                          "result": None, "r": None}
                    track(tr, candles, tcfg.get("expiry_candles", 80))
                    if tr["status"] != "open":
                        print(f"bỏ qua tín hiệu {k}: giá đã chạm mức trước khi báo")
                        break
                    doc["seq"] += 1
                    tr["id"] = f"{doc['seq']:04d}"
                    trades.append(tr)
                    send_telegram(msg_new(tr, stats(trades)))
                    break
            time.sleep(0.2)
    # giữ file gọn: lệnh mở + 200 lệnh đóng gần nhất
    closed_tr = sorted([t for t in trades if t["status"] == "closed"], key=lambda t: t.get("closed_at", 0))[-200:]
    doc["trades"] = sorted([t for t in trades if t["status"] != "closed"] + closed_tr, key=lambda t: t["id"])
    if json.dumps(doc["trades"], sort_keys=True) != before:          # chỉ ghi khi lệnh thay đổi, tránh commit thừa
        doc["updated"] = datetime.now(timezone.utc).isoformat()
        doc["stats"] = stats(doc["trades"])
        save_json(trades_path, doc)
    new_state = {"seen": list(seen)[-1500:], "sig": list(sigseen)[-500:], "eval": ev_state, "outbox": OUTBOX[-50:]}
    if new_state != state:
        save_json(state_path, new_state)
    print(f"xong: {len(uniq)} mã, tồn tin chưa gửi: {len(OUTBOX)}, {stats(doc['trades'])}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["data", "signals"], default="signals")
    ap.add_argument("--cats", default="")
    args = ap.parse_args()
    cats = {c.strip() for c in args.cats.split(",") if c.strip()}
    items = [it for it in load_json(os.path.join(ROOT, "watchlist.json"), []) if not cats or it["cat"] in cats]
    if not items:
        print("watchlist.json trống, không có gì để quét")
        return
    run_data(items) if args.mode == "data" else run_signals(items)


if __name__ == "__main__":
    main()
