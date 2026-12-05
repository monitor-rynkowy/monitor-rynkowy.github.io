#!/usr/bin/env python3
"""Pobiera publiczne dane rynkowe i zapisuje data/data.json.

Tylko biblioteka standardowa Pythona (3.9+). Każde źródło jest pobierane
osobno; gdy źródło nie odpowiada, odpowiednie pole dostaje null, a w
sekcji "sources" zostaje czas ostatniej udanej aktualizacji.
Żadnych danych przykładowych ani zmyślonych liczb.
"""
import csv
import gzip
import html
import io
import json
import math
import os
import re
import sys
import time
import traceback
import urllib.parse
import urllib.request
import http.cookiejar
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone, date
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "data", "data.json")
CAPEX = os.path.join(ROOT, "scripts", "capex_2026.json")
TERMINY = os.path.join(ROOT, "scripts", "terminy_usa.json")
NY = ZoneInfo("America/New_York")

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
# SEC wymaga User-Agenta z kontaktem. Można nadpisać zmienną SEC_USER_AGENT.
SEC_UA = os.environ.get("SEC_USER_AGENT") or "dashboard-rynkowy (GitHub Actions) contact@example.com"
CAL_END = date(2027, 2, 28)

NOW = datetime.now(timezone.utc)
TODAY = NOW.date()

_cj = http.cookiejar.CookieJar()
_opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(_cj))


def iso(dt=None):
    return (dt or datetime.now(timezone.utc)).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def http_get(url, headers=None, timeout=25, retries=2):
    h = {"User-Agent": UA, "Accept": "*/*", "Accept-Language": "en-US,en;q=0.9",
         "Accept-Encoding": "gzip"}
    if headers:
        h.update(headers)
    # Yahoo odpowiada 429 na pełny UA przeglądarki; krótki "Mozilla/5.0" działa.
    if "yahoo.com" in urllib.parse.urlsplit(url).netloc:
        h["User-Agent"] = "Mozilla/5.0"
    last = None
    for i in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=h)
            with _opener.open(req, timeout=timeout) as r:
                data = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    data = gzip.decompress(data)
                return data.decode("utf-8", "replace")
        except Exception as e:  # noqa
            last = e
            code = getattr(e, "code", None)
            if code in (401, 403, 404):
                break
            time.sleep(1.5 * (i + 1))
    raise RuntimeError(f"{url[:90]}: {last}")


def get_json(url, headers=None, **kw):
    h = {"Accept": "application/json"}
    if headers:
        h.update(headers)
    return json.loads(http_get(url, h, **kw))


def rnd(x, n=2):
    if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
        return None
    return round(float(x), n)


def pct(a, b):
    if a is None or b in (None, 0):
        return None
    return (a / b - 1) * 100


# ----------------------------------------------------------------- statusy
PREV = {}
if os.path.exists(OUT):
    try:
        with open(OUT, encoding="utf-8") as f:
            PREV = json.load(f)
    except Exception:
        PREV = {}
SOURCES = {}


def run(key, name, url, fn):
    """Uruchamia pobieranie jednego źródła i zapisuje jego status."""
    prev = (PREV.get("sources") or {}).get(key) or {}
    t0 = time.time()
    try:
        res = fn()
        if res is None:
            raise RuntimeError("pusta odpowiedź")
        SOURCES[key] = {"name": name, "url": url, "ok": True, "updated": iso(), "last_ok": iso(), "error": None}
        print(f"[ok]   {key} ({time.time()-t0:.1f}s)")
        return res
    except Exception as e:
        SOURCES[key] = {"name": name, "url": url, "ok": False, "updated": iso(),
                        "last_ok": prev.get("last_ok"), "error": str(e)[:200]}
        print(f"[FAIL] {key}: {e}", file=sys.stderr)
        if os.environ.get("DEBUG"):
            traceback.print_exc()
        return None


# ----------------------------------------------------------------- Yahoo
def yahoo_chart(symbol, rng="2y", interval="1d"):
    s = urllib.parse.quote(symbol)
    err = None
    for host in ("query1", "query2"):
        try:
            # przy range=max Yahoo samo zmienia interwał (np. 1mo -> 3mo), więc podajemy jawny okres
            span = f"period1=0&period2={int(time.time())}" if rng == "max" else f"range={rng}"
            j = get_json(f"https://{host}.finance.yahoo.com/v8/finance/chart/{s}?{span}&interval={interval}&includePrePost=false")
            r = j["chart"]["result"][0]
            ts = r.get("timestamp") or []
            q = r["indicators"]["quote"][0]
            closes = q.get("close") or []
            rows = [(datetime.fromtimestamp(t, timezone.utc).date(), c,
                     (q.get("high") or [None] * len(ts))[i], (q.get("low") or [None] * len(ts))[i],
                     (q.get("volume") or [None] * len(ts))[i])
                    for i, (t, c) in enumerate(zip(ts, closes)) if c is not None]
            if not rows:
                raise RuntimeError("brak notowań")
            if len(rows) > 24:  # kontrola interwału: lepiej "brak danych" niż błędne statystyki
                gaps = sorted((b[0] - a[0]).days for a, b in zip(rows[:-1], rows[1:]))
                med = gaps[len(gaps) // 2]
                limit = {"1d": 5, "1wk": 10, "1mo": 45}.get(interval)
                if limit and med > limit:
                    raise RuntimeError(f"Yahoo {symbol}: zły interwał danych (mediana {med} dni)")
            return r["meta"], rows
        except Exception as e:
            err = e
    raise RuntimeError(f"Yahoo {symbol}: {err}")


_crumb = None


def yahoo_crumb():
    global _crumb
    if _crumb:
        return _crumb
    try:
        http_get("https://fc.yahoo.com", retries=0)
    except Exception:
        pass  # zwraca 404, ale ustawia cookie
    _crumb = http_get("https://query1.finance.yahoo.com/v1/test/getcrumb").strip()
    if not _crumb or "<" in _crumb:
        raise RuntimeError("brak crumb Yahoo")
    return _crumb


def yahoo_summary(symbol, modules):
    c = urllib.parse.quote(yahoo_crumb())
    j = get_json(f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{symbol}?modules={modules}&crumb={c}")
    return j["quoteSummary"]["result"][0]


def raw(x):
    if isinstance(x, dict):
        return x.get("raw")
    return x


def sma(vals, n):
    if len(vals) < n:
        return None
    return sum(vals[-n:]) / n


def rsi(vals, n=14):
    if len(vals) < n + 1:
        return None
    gains, losses = [], []
    for a, b in zip(vals[:-1], vals[1:]):
        d = b - a
        gains.append(max(d, 0))
        losses.append(max(-d, 0))
    ag = sum(gains[:n]) / n
    al = sum(losses[:n]) / n
    for g, l in zip(gains[n:], losses[n:]):
        ag = (ag * (n - 1) + g) / n
        al = (al * (n - 1) + l) / n
    if al == 0:
        return 100.0
    return 100 - 100 / (1 + ag / al)


def weekly(rows):
    """Ostatnie zamknięcie każdego tygodnia ISO: [(data, close)]."""
    out = {}
    for d, c, *_ in rows:
        out[d.isocalendar()[:2]] = (d, c)
    return [out[k] for k in sorted(out)]


INSTR = [
    ("NVDA", "NVIDIA", "akcje"), ("GOOGL", "Alphabet", "akcje"), ("META", "Meta Platforms", "akcje"),
    ("AMZN", "Amazon", "akcje"), ("BTC-USD", "Bitcoin", "krypto"), ("SI=F", "Srebro (kontrakt)", "surowiec"),
    ("GC=F", "Złoto (kontrakt)", "surowiec"),
]
CHARTS = {}


def instrument(sym, name, kind):
    meta, rows = yahoo_chart(sym, "2y", "1d")
    CHARTS[sym] = rows
    closes = [r[1] for r in rows]
    last_d, price = rows[-1][0], meta.get("regularMarketPrice") or closes[-1]
    prev = closes[-2] if len(closes) > 1 else None
    if meta.get("chartPreviousClose") and len(rows) < 2:
        prev = meta["chartPreviousClose"]
    yr = [r for r in rows if r[0] >= last_d - timedelta(days=365)]
    hi = max((r[2] or r[1]) for r in yr)
    lo = min((r[3] or r[1]) for r in yr)
    wk = weekly(rows)
    spark = [[d.isoformat(), rnd(c, 4)] for d, c in wk if d >= last_d - timedelta(days=365)]
    t = meta.get("regularMarketTime")
    return {
        "symbol": sym, "name": name, "kind": kind, "currency": meta.get("currency", "USD"),
        "price": rnd(price, 4), "change_pct": rnd(pct(price, prev)),
        "high52": rnd(hi, 4), "low52": rnd(lo, 4),
        "sma50": rnd(sma(closes, 50), 4), "sma200": rnd(sma(closes, 200), 4),
        "from_high_pct": rnd(pct(price, hi)),
        "rsi_weekly": rnd(rsi([c for _, c in wk]), 1),
        "spark": spark,
        "as_of": iso(datetime.fromtimestamp(t, timezone.utc)) if t else last_d.isoformat(),
    }


# ----------------------------------------------------------------- FRED / ECB
_FRED_DOWN = False


def fred(series_id, start="2015-01-01"):
    global _FRED_DOWN
    if _FRED_DOWN:
        raise RuntimeError("FRED niedostępny (timeout wcześniej w tym przebiegu)")
    # FRED przetrzymuje (timeout) zapytania z UA przeglądarki bez reszty jej nagłówków; jawny UA skryptu działa.
    try:
        txt = http_get(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}&cosd={start}",
                       {"User-Agent": "dashboard-rynkowy/1.0 (python-urllib)"}, timeout=20, retries=0)
    except Exception:
        _FRED_DOWN = True
        raise
    out = []
    for row in csv.reader(io.StringIO(txt)):
        if len(row) < 2 or not re.match(r"\d{4}-\d{2}-\d{2}", row[0]):
            continue
        try:
            out.append((row[0], float(row[1])))
        except ValueError:
            continue
    if not out:
        raise RuntimeError(f"FRED {series_id}: brak danych")
    return out


def macro_fed():
    lo, hi = fred("DFEDTARL", "2024-01-01"), fred("DFEDTARU", "2024-01-01")
    eff = fred("FEDFUNDS", "2024-01-01")
    return {"lower": lo[-1][1], "upper": hi[-1][1], "date": hi[-1][0],
            "effective": eff[-1][1], "effective_month": eff[-1][0]}


def macro_10y():
    s = fred("DGS10", "2025-01-01")
    v, p = s[-1], s[-2]
    return {"value": v[1], "change_bp": rnd((v[1] - p[1]) * 100, 1), "date": v[0],
            "history": [[d, x] for d, x in s[-260:]], "source": "FRED DGS10"}


def macro_10y_yahoo():
    meta, rows = yahoo_chart("^TNX", "1y", "1d")
    v, p = rows[-1], rows[-2]
    return {"value": rnd(v[1], 3), "change_bp": rnd((v[1] - p[1]) * 100, 1), "date": v[0].isoformat(),
            "history": [[d.isoformat(), rnd(c, 3)] for d, c, *_ in rows], "source": "Yahoo ^TNX"}


def macro_fed_nyfed():
    """Zapas: NY Fed Markets API (EFFR + przedział docelowy Fed), bez klucza."""
    j = get_json("https://markets.newyorkfed.org/api/rates/unsecured/effr/last/1.json")
    r = j["refRates"][0]
    return {"lower": float(r["targetRateFrom"]), "upper": float(r["targetRateTo"]), "date": r["effectiveDate"],
            "effective": float(r["percentRate"]), "effective_month": r["effectiveDate"][:7], "source": "NY Fed (EFFR)"}


def macro_10y_treasury():
    """Zapas: oficjalne dzienne rentowności Departamentu Skarbu USA (CSV)."""
    rows = []
    for y in (TODAY.year - 1, TODAY.year):
        url = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/"
               f"{y}/all?type=daily_treasury_yield_curve&field_tdr_date_value={y}&page&_format=csv")
        for r in csv.DictReader(io.StringIO(http_get(url, {"User-Agent": "dashboard-rynkowy/1.0"}))):
            if r.get("10 Yr"):
                m, d, yy = r["Date"].split("/")
                rows.append((f"{yy}-{m}-{d}", float(r["10 Yr"])))
    rows.sort()
    if len(rows) < 2:
        raise RuntimeError("Treasury: brak danych")
    v, p = rows[-1], rows[-2]
    return {"value": v[1], "change_bp": rnd((v[1] - p[1]) * 100, 1), "date": v[0],
            "history": [[d, x] for d, x in rows[-260:]], "source": "US Treasury"}


def _cpi_from(points):
    """points: [(YYYY-MM, wartość)] rosnąco."""
    v = points[-1]
    yoy = next((x for d, x in points if d == f"{int(v[0][:4])-1}{v[0][4:]}"), None)
    return {"index": v[1], "month": v[0] + "-01", "mom_pct": rnd(pct(v[1], points[-2][1])),
            "yoy_pct": rnd(pct(v[1], yoy)) if yoy else None,
            "yoy_note": None if yoy else "brak odczytu sprzed roku (BLS nie opublikował danych za ten miesiąc)"}


def macro_cpi_bls():
    """Zapas: publiczne API BLS v1 (bez klucza, limit 25 zapytań/dzień), CPI-U SA = CPIAUCSL."""
    j = get_json(f"https://api.bls.gov/publicAPI/v1/timeseries/data/CUSR0000SA0?startyear={TODAY.year-2}&endyear={TODAY.year}",
                 {"User-Agent": "dashboard-rynkowy/1.0"})
    if j.get("status") != "REQUEST_SUCCEEDED":
        raise RuntimeError(f"BLS API: {j.get('status')} {j.get('message')}")
    pts = sorted((f"{x['year']}-{x['period'][1:]}", float(x["value"])) for x in j["Results"]["series"][0]["data"]
                 if x["period"].startswith("M") and x["period"] != "M13" and x["value"] not in ("-", ""))
    return dict(_cpi_from(pts), source="BLS API")


def macro_cpi_dbnomics():
    """Zapas 2: DBnomics (kopia serii BLS CUSR0000SA0), bez klucza."""
    j = get_json("https://api.db.nomics.world/v22/series/BLS/cu/CUSR0000SA0?observations=1&format=json")
    doc = j["series"]["docs"][0]
    pts = [(p[:7], float(v)) for p, v in zip(doc["period"], doc["value"]) if isinstance(v, (int, float))]
    return dict(_cpi_from(pts), source="DBnomics (BLS)")


def macro_cpi():
    s = fred("CPIAUCSL", "2023-01-01")
    v = s[-1]
    yoy = next((x for d, x in s if d == f"{int(v[0][:4])-1}{v[0][4:]}"), None)
    return {"index": v[1], "month": v[0], "mom_pct": rnd(pct(v[1], s[-2][1])),
            "yoy_pct": rnd(pct(v[1], yoy)) if yoy else None,
            "yoy_note": None if yoy else "brak odczytu sprzed roku (BLS nie opublikował danych za ten miesiąc)"}


def macro_eurusd():
    txt = http_get("https://data-api.ecb.europa.eu/service/data/EXR/D.USD.EUR.SP00.A?lastNObservations=5&format=csvdata")
    rd = list(csv.DictReader(io.StringIO(txt)))
    rd = [r for r in rd if r.get("OBS_VALUE")]
    v, p = rd[-1], rd[-2]
    return {"value": float(v["OBS_VALUE"]), "change_pct": rnd(pct(float(v["OBS_VALUE"]), float(p["OBS_VALUE"])), 3),
            "date": v["TIME_PERIOD"], "source": "EBC (kurs referencyjny)"}


def macro_eurusd_yahoo():
    meta, rows = yahoo_chart("EURUSD=X", "5d", "1d")
    return {"value": rnd(rows[-1][1], 4), "change_pct": rnd(pct(rows[-1][1], rows[-2][1]), 3),
            "date": rows[-1][0].isoformat(), "source": "Yahoo EURUSD=X"}


# ----------------------------------------------------------------- Fear & Greed
def fg_label_pl(v):
    if v is None:
        return None
    if v < 25:
        return "skrajny strach"
    if v < 45:
        return "strach"
    if v <= 55:
        return "neutralnie"
    if v <= 75:
        return "chciwość"
    return "skrajna chciwość"


def fg_cnn():
    j = get_json("https://production.dataviz.cnn.io/index/fearandgreed/graphdata",
                 {"Referer": "https://edition.cnn.com/", "Origin": "https://edition.cnn.com"})
    fg = j["fear_and_greed"]
    hist = (j.get("fear_and_greed_historical") or {}).get("data") or []
    h = [[datetime.fromtimestamp(p["x"] / 1000, timezone.utc).date().isoformat(), round(p["y"])] for p in hist]
    return {"value": round(fg["score"]), "label": fg_label_pl(fg["score"]),
            "prev_close": rnd(fg.get("previous_close"), 0), "week_ago": rnd(fg.get("previous_1_week"), 0),
            "month_ago": rnd(fg.get("previous_1_month"), 0), "as_of": fg.get("timestamp"),
            "history": h[-90:]}


FNG_ALL = []


def fg_crypto():
    j = get_json("https://api.alternative.me/fng/?limit=0&format=json")
    data = sorted(j["data"], key=lambda d: int(d["timestamp"]))
    for d in data:
        FNG_ALL.append((datetime.fromtimestamp(int(d["timestamp"]), timezone.utc).date(), int(d["value"])))
    last = FNG_ALL[-1]
    return {"value": last[1], "label": fg_label_pl(last[1]), "date": last[0].isoformat(),
            "prev": FNG_ALL[-2][1], "week_ago": FNG_ALL[-8][1] if len(FNG_ALL) > 8 else None,
            "history": [[d.isoformat(), v] for d, v in FNG_ALL[-90:]]}


# ----------------------------------------------------------------- wyniki
WATCH = {
    "NVDA": ["Przychody segmentu Data Center", "Marża brutto (GAAP i non-GAAP)", "Prognoza przychodów na kolejny kwartał"],
    "GOOGL": ["Przychody i marża operacyjna Google Cloud", "Przychody z wyszukiwarki i YouTube Ads", "Nakłady inwestycyjne (CAPEX)"],
    "META": ["Przychody z reklam i liczba wyświetleń reklam", "Liczba dziennych użytkowników (DAP)", "Koszty i CAPEX na AI, wynik Reality Labs"],
    "AMZN": ["Wzrost przychodów i marża operacyjna AWS", "Marża operacyjna w e-commerce", "Przepływy pieniężne i CAPEX"],
}
NAMES = {"NVDA": "NVIDIA", "GOOGL": "Alphabet", "META": "Meta Platforms", "AMZN": "Amazon"}


def ts_series(sym, types):
    p2 = int(time.time())
    url = (f"https://query1.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/{sym}"
           f"?symbol={sym}&type={','.join(types)}&period1=1577836800&period2={p2}")
    j = get_json(url)
    out = {}
    for r in j["timeseries"]["result"]:
        t = r["meta"]["type"][0]
        vals = [(x["asOfDate"], x["reportedValue"]["raw"]) for x in (r.get(t) or []) if x and x.get("reportedValue")]
        out[t] = sorted(vals)
    return out


def earnings_one(sym):
    res = {"symbol": sym, "name": NAMES[sym], "watch": WATCH[sym], "last": None, "next_date": None}
    s = yahoo_summary(sym, "earningsHistory,calendarEvents,earningsTrend")
    hist = (s.get("earningsHistory") or {}).get("history") or []
    hist = [h for h in hist if raw(h.get("epsActual")) is not None]
    last = {}
    if hist:
        h = sorted(hist, key=lambda x: raw(x.get("quarter")) or 0)[-1]
        q = raw(h.get("quarter"))
        last.update({
            "quarter_end": datetime.fromtimestamp(q, timezone.utc).date().isoformat() if q else None,
            "eps_actual": rnd(raw(h.get("epsActual")), 2), "eps_estimate": rnd(raw(h.get("epsEstimate")), 2),
            "eps_surprise_pct": rnd((raw(h.get("surprisePercent")) or 0) * 100, 1) if raw(h.get("surprisePercent")) is not None else None,
        })
    ed = ((s.get("calendarEvents") or {}).get("earnings") or {}).get("earningsDate") or []
    nd = [raw(x) for x in ed if raw(x)]
    if nd:
        d = datetime.fromtimestamp(min(nd), timezone.utc).date()
        res["next_date"] = d.isoformat()
        res["next_date_estimated"] = bool(((s.get("calendarEvents") or {}).get("earnings") or {}).get("isEarningsDateEstimate"))
    for t in ((s.get("earningsTrend") or {}).get("trend") or []):
        if t.get("period") == "0q":
            res["next_q_consensus"] = {
                "revenue": raw((t.get("revenueEstimate") or {}).get("avg")),
                "eps": rnd(raw((t.get("earningsEstimate") or {}).get("avg")), 2),
                "quarter_end": t.get("endDate")}
    try:
        ts = ts_series(sym, ["quarterlyTotalRevenue", "quarterlyDilutedEPS"])
        rev = ts.get("quarterlyTotalRevenue") or []
        eps = ts.get("quarterlyDilutedEPS") or []
        if rev:
            d, v = rev[-1]
            last["revenue"] = v
            last["revenue_quarter_end"] = d
            prev = [x for dd, x in rev if dd[:4] == str(int(d[:4]) - 1) and abs(int(dd[5:7]) - int(d[5:7])) <= 1]
            last["revenue_yoy_pct"] = rnd(pct(v, prev[-1])) if prev else None
        if eps:
            d, v = eps[-1]
            prev = [x for dd, x in eps if dd[:4] == str(int(d[:4]) - 1) and abs(int(dd[5:7]) - int(d[5:7])) <= 1]
            last["eps_gaap"] = rnd(v, 2)
            last["eps_gaap_yoy_pct"] = rnd(pct(v, prev[-1])) if prev and prev[-1] > 0 else None
    except Exception as e:
        print(f"  timeseries {sym}: {e}", file=sys.stderr)
    res["last"] = last or None
    return res


def earnings_all():
    out = []
    for sym in NAMES:
        try:
            out.append(earnings_one(sym))
        except Exception as e:
            print(f"  earnings {sym}: {e}", file=sys.stderr)
            out.append({"symbol": sym, "name": NAMES[sym], "watch": WATCH[sym], "last": None, "next_date": None})
    if not any(x["last"] or x["next_date"] for x in out):
        raise RuntimeError("brak danych o wynikach")
    return out


# ----------------------------------------------------------------- SEC Form 4
CIK = {"NVDA": 1045810, "GOOGL": 1652044, "META": 1326801, "AMZN": 1018724}
TX_PL = {"P": "kupno", "S": "sprzedaż", "M": "wykonanie opcji", "F": "podatek (akcje)", "A": "przyznanie",
         "G": "darowizna", "C": "konwersja", "X": "wykonanie opcji", "D": "zbycie do emitenta", "J": "inne"}


def _t(el, path):
    x = el.find(path)
    return x.text.strip() if x is not None and x.text else None


def form4(cik, acc, doc):
    base = doc.split("/")[-1]
    url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/{base}"
    root = ET.fromstring(http_get(url, {"User-Agent": SEC_UA}))
    owner = _t(root, "reportingOwner/reportingOwnerId/rptOwnerName") or "?"
    rel = root.find("reportingOwner/reportingOwnerRelationship")
    role = []
    if rel is not None:
        if (_t(rel, "isDirector") or "") in ("1", "true"):
            role.append("członek rady dyr.")
        if (_t(rel, "isOfficer") or "") in ("1", "true"):
            role.append(_t(rel, "officerTitle") or "członek zarządu")
        if (_t(rel, "isTenPercentOwner") or "") in ("1", "true"):
            role.append("akcjonariusz >10%")
    plan = (_t(root, "aff10b5One") or "") in ("1", "true")
    agg = {}
    for tx in root.findall("nonDerivativeTable/nonDerivativeTransaction"):
        code = _t(tx, "transactionCoding/transactionCode")
        d = _t(tx, "transactionDate/value")
        try:
            sh = float(_t(tx, "transactionAmounts/transactionShares/value") or 0)
            pr = float(_t(tx, "transactionAmounts/transactionPricePerShare/value") or 0)
        except ValueError:
            continue
        k = (code, d)
        a = agg.setdefault(k, {"shares": 0.0, "value": 0.0})
        a["shares"] += sh
        a["value"] += sh * pr
    rows = []
    for (code, d), a in agg.items():
        rows.append({"date": d, "insider": owner.title(), "role": ", ".join(role) or None, "code": code,
                     "type": TX_PL.get(code, code), "shares": round(a["shares"]),
                     "avg_price": rnd(a["value"] / a["shares"], 2) if a["shares"] and a["value"] else None,
                     "value": round(a["value"]) if a["value"] else None, "plan_10b5_1": plan,
                     "url": url.replace(base, doc)})
    return rows


def insiders():
    out = {}
    cutoff = TODAY - timedelta(days=90)
    for sym, cik in CIK.items():
        j = get_json(f"https://data.sec.gov/submissions/CIK{cik:010d}.json", {"User-Agent": SEC_UA})
        r = j["filings"]["recent"]
        rows = []
        n = 0
        for form, fd, acc, doc in zip(r["form"], r["filingDate"], r["accessionNumber"], r["primaryDocument"]):
            if form != "4" or fd < cutoff.isoformat():
                continue
            if n >= 60:
                break
            n += 1
            try:
                rows += form4(cik, acc, doc)
            except Exception as e:
                print(f"  form4 {sym} {acc}: {e}", file=sys.stderr)
            time.sleep(0.15)  # limit SEC: 10 zapytań/s
        rows = [x for x in rows if x["date"] and x["date"] >= cutoff.isoformat()]
        rows.sort(key=lambda x: x["date"], reverse=True)
        buys = [x for x in rows if x["code"] == "P"]
        sells = [x for x in rows if x["code"] == "S"]
        out[sym] = {
            "filings": n,
            "open_market_buys": len(buys), "open_market_sells": len(sells),
            "sell_value": sum(x["value"] or 0 for x in sells), "buy_value": sum(x["value"] or 0 for x in buys),
            "rows": rows[:40],
        }
    return out


OI_CODE = {"P": "P", "S": "S", "A": "A", "D": "D", "G": "G", "F": "F", "M": "M", "X": "X", "C": "C"}


def _cell(x):
    return html.unescape(re.sub(r"<[^>]+>", "", x)).replace("\xa0", " ").strip()


def _num(x):
    x = re.sub(r"[^0-9.\-]", "", x.replace("+", ""))
    try:
        return float(x)
    except ValueError:
        return None


def insiders_openinsider():
    """Zapas: OpenInsider (dane z SEC Form 4, tabela HTML, bez klucza)."""
    out = {}
    cutoff = (TODAY - timedelta(days=90)).isoformat()
    for sym in CIK:
        url = (f"http://openinsider.com/screener?s={sym}&fd=90&td=0&xp=1&xs=1&xa=1&xd=1&xg=1&xf=1&xm=1&xx=1&xc=1&xw=1"
               "&sortcol=0&cnt=100&page=1")
        page = http_get(url, {"Accept": "text/html"})
        m = re.search(r'<table[^>]*class="tinytable"[^>]*>(.*?)</table>', page, re.S)
        if not m:
            raise RuntimeError(f"OpenInsider {sym}: brak tabeli")
        rows = []
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", m.group(1), re.S):
            tds = [_cell(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)]
            if len(tds) < 12:
                continue
            # X | Filing Date | Trade Date | Ticker | Insider | Title | Trade Type | Price | Qty | Owned | dOwn | Value
            trade_date, insider, title, ttype = tds[2][:10], tds[4], tds[5], tds[6]
            if trade_date < cutoff:
                continue
            code = ttype[:1].upper()
            link = re.search(r'href="(https?://www\.sec\.gov/Archives/[^"]+)"', tr)
            qty, val = _num(tds[8]), _num(tds[11])
            rows.append({"date": trade_date, "insider": insider, "role": title or None, "code": code,
                         "type": TX_PL.get(code, ttype), "shares": abs(round(qty)) if qty is not None else None,
                         "avg_price": _num(tds[7]), "value": abs(round(val)) if val is not None else None,
                         "plan_10b5_1": False, "url": link.group(1).replace("http://", "https://") if link else url})
        rows.sort(key=lambda x: x["date"], reverse=True)
        buys = [x for x in rows if x["code"] == "P"]
        sells = [x for x in rows if x["code"] == "S"]
        out[sym] = {"filings": len(rows), "open_market_buys": len(buys), "open_market_sells": len(sells),
                    "sell_value": sum(x["value"] or 0 for x in sells), "buy_value": sum(x["value"] or 0 for x in buys),
                    "rows": rows[:40]}
        time.sleep(1)
    return out


# ----------------------------------------------------------------- newsy
FEEDS = [
    ("CNBC", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114", "rynek"),
    ("MarketWatch", "https://feeds.content.dowjones.io/public/rss/mw_topstories", "rynek"),
    ("Bloomberg", "https://feeds.bloomberg.com/markets/news.rss", "rynek"),
    ("Yahoo Finance", "https://feeds.finance.yahoo.com/rss/2.0/headline?s=%5EGSPC&region=US&lang=en-US", "rynek"),
    ("Fed", "https://www.federalreserve.gov/feeds/press_all.xml", "rynek"),
    ("Decrypt", "https://decrypt.co/feed", "krypto"),
    ("Cointelegraph", "https://cointelegraph.com/rss", "krypto"),
]


def parse_date(s):
    if not s:
        return None
    from email.utils import parsedate_to_datetime
    try:
        d = parsedate_to_datetime(s)
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d
    except Exception:
        pass
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        return None


def rss(name, url, per=8):
    txt = http_get(url, {"Accept": "application/rss+xml, application/xml, text/xml"})
    root = ET.fromstring(txt.encode("utf-8"))
    items = root.findall(".//item") or root.findall(".//{http://www.w3.org/2005/Atom}entry")
    out = []
    for it in items[:per]:
        title = it.findtext("title") or it.findtext("{http://www.w3.org/2005/Atom}title") or ""
        link = it.findtext("link") or ""
        if not link:
            l = it.find("{http://www.w3.org/2005/Atom}link")
            link = l.get("href") if l is not None else ""
        d = parse_date(it.findtext("pubDate") or it.findtext("{http://www.w3.org/2005/Atom}updated"))
        title = html.unescape(re.sub(r"<[^>]+>", "", title)).strip()
        if title and link:
            out.append({"title_en": title, "url": link.strip(), "source": name,
                        "date": iso(d.astimezone(timezone.utc)) if d else None})
    if not out:
        raise RuntimeError("pusty kanał")
    return out


def translate(texts):
    """Darmowy, nieoficjalny endpoint Google Translate (bez klucza). Przy błędzie: None."""
    out = [None] * len(texts)
    for i in range(0, len(texts), 12):
        chunk = texts[i:i + 12]
        q = "\n".join(t.replace("\n", " ") for t in chunk)
        try:
            url = ("https://translate.googleapis.com/translate_a/single?client=gtx&sl=en&tl=pl&dt=t&q="
                   + urllib.parse.quote(q))
            j = json.loads(http_get(url, retries=1))
            joined = "".join(seg[0] for seg in j[0] if seg and seg[0])
            parts = [p.strip() for p in joined.split("\n")]
            if len(parts) == len(chunk):
                out[i:i + len(chunk)] = parts
        except Exception as e:
            print(f"  tłumaczenie: {e}", file=sys.stderr)
        time.sleep(0.5)
    return out


def news_all():
    market, crypto = [], []
    for name, url, cat in FEEDS:
        items = run(f"rss_{name.lower().replace(' ', '_')}", f"RSS {name}", url, lambda n=name, u=url: rss(n, u))
        if items:
            (crypto if cat == "krypto" else market).extend(items)
    if not market and not crypto:
        raise RuntimeError("żaden kanał RSS nie odpowiedział")
    key = lambda x: x["date"] or ""
    market = sorted(market, key=key, reverse=True)[:30]
    crypto = sorted(crypto, key=key, reverse=True)[:15]
    allx = market + crypto
    tr = translate([x["title_en"] for x in allx])
    for x, t in zip(allx, tr):
        x["title_pl"] = t
        x["translated"] = bool(t)
    return {"market": market, "crypto": crypto}


# ----------------------------------------------------------------- kalendarz
MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july",
                                       "august", "september", "october", "november", "december"], 1)}
MON3 = {k[:3]: v for k, v in MONTHS.items()}


def fomc():
    txt = http_get("https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm")
    out = []
    parts = re.split(r"(\d{4}) FOMC Meetings", txt)
    for i in range(1, len(parts) - 1, 2):
        year = int(parts[i])
        body = parts[i + 1]
        for mon, days in re.findall(r'fomc-meeting__month[^>]*>\s*<strong>([^<]+)</strong>.*?fomc-meeting__date[^>]*>([^<]+)<', body, re.S):
            mon = mon.strip().lower()
            days = days.strip()
            mnames = [m for m in re.split(r"[/-]", mon) if m]
            dd = re.findall(r"\d+", days)
            if not dd or not mnames:
                continue
            m_end = MONTHS.get(mnames[-1]) or MON3.get(mnames[-1][:3])
            if not m_end:
                continue
            try:
                d = date(year, m_end, int(dd[-1]))
            except ValueError:
                continue
            out.append({"date": d.isoformat(), "type": "fed", "title": "Decyzja FOMC (stopy procentowe Fed)",
                        "note": "z projekcjami (SEP)" if "*" in days else None})
    if not out:
        raise RuntimeError("nie znaleziono terminów FOMC")
    return sorted({x["date"]: x for x in out}.values(), key=lambda x: x["date"])


def bls_schedule():
    out = []
    hdr = {"Accept": "text/calendar,text/html,*/*", "Referer": "https://www.bls.gov/schedule/"}
    try:
        ics = http_get("https://www.bls.gov/schedule/news_release/bls.ics", hdr)
        for ev in ics.split("BEGIN:VEVENT")[1:]:
            summ = re.search(r"SUMMARY[^:]*:(.*)", ev)
            ds = re.search(r"DTSTART[^:]*:(\d{8})", ev)
            if not summ or not ds:
                continue
            s = summ.group(1).strip()
            d = datetime.strptime(ds.group(1), "%Y%m%d").date().isoformat()
            if "Consumer Price Index" in s:
                out.append({"date": d, "type": "cpi", "title": "Publikacja CPI (inflacja USA)"})
            elif "Employment Situation" in s:
                out.append({"date": d, "type": "jobs", "title": "Raport z rynku pracy (NFP)"})
            elif "Job Openings" in s:
                out.append({"date": d, "type": "jobs", "title": "JOLTS (wakaty)"})
    except Exception as e:
        print(f"  bls.ics: {e}; próbuję stron HTML", file=sys.stderr)
        for page, typ, title in (("cpi", "cpi", "Publikacja CPI (inflacja USA)"),
                                 ("empsit", "jobs", "Raport z rynku pracy (NFP)")):
            h = http_get(f"https://www.bls.gov/schedule/news_release/{page}.htm", hdr)
            for mo, dy, yr in re.findall(r"<td>\s*([A-Z][a-z]{2})\.?[a-z]*\s+(\d{1,2}),\s+(\d{4})\s*</td>", h):
                m = MON3.get(mo.lower())
                if m:
                    out.append({"date": date(int(yr), m, int(dy)).isoformat(), "type": typ, "title": title})
    if not out:
        raise RuntimeError("brak terminów BLS")
    return out


# ----------------------------------------------------------------- BTC
def btc_onchain():
    res = {}
    errs = []
    try:
        g = get_json("https://api.coingecko.com/api/v3/global")["data"]
        res["dominance_pct"] = rnd(g["market_cap_percentage"]["btc"], 2)
        res["total_mcap_usd"] = g["total_market_cap"]["usd"]
        res["mcap_change_24h_pct"] = rnd(g.get("market_cap_change_percentage_24h_usd"), 2)
    except Exception as e:
        errs.append(f"CoinGecko global: {e}")
    try:
        m = get_json("https://api.coingecko.com/api/v3/coins/markets?vs_currency=usd&ids=bitcoin")[0]
        res.update({"volume_24h_usd": m["total_volume"], "mcap_usd": m["market_cap"],
                    "ath_usd": m["ath"], "ath_change_pct": rnd(m["ath_change_percentage"], 2),
                    "ath_date": (m.get("ath_date") or "")[:10], "circulating": m.get("circulating_supply")})
    except Exception as e:
        errs.append(f"CoinGecko markets: {e}")
    try:
        h = get_json("https://mempool.space/api/v1/mining/hashrate/3m")
        res["hashrate_ehs"] = rnd(h["currentHashrate"] / 1e18, 1)
        res["difficulty_t"] = rnd(h["currentDifficulty"] / 1e12, 2)
        res["hashrate_history"] = [[datetime.fromtimestamp(p["timestamp"], timezone.utc).date().isoformat(),
                                    rnd(p["avgHashrate"] / 1e18, 1)] for p in h.get("hashrates", [])][-90:]
        res["hashrate_source"] = "mempool.space"
    except Exception as e:
        errs.append(f"mempool: {e}")
        try:
            hr = float(http_get("https://blockchain.info/q/hashrate"))  # GH/s
            res["hashrate_ehs"] = rnd(hr / 1e9, 1)
            res["hashrate_source"] = "blockchain.com"
        except Exception as e2:
            errs.append(f"blockchain.info: {e2}")
    try:
        f = get_json("https://mempool.space/api/v1/fees/recommended")
        res["fee_sat_vb"] = f.get("halfHourFee")
        res["block_height"] = int(http_get("https://mempool.space/api/blocks/tip/height"))
    except Exception as e:
        errs.append(f"mempool fees: {e}")
    if errs:
        res["errors"] = errs
    if len(res) <= 1:
        raise RuntimeError("; ".join(errs))
    return res


# ----------------------------------------------------------------- strach a zwroty
def fwd_stats(points, horizons, buckets):
    """points: [(date, price, fear)] posortowane; horizons: [(etykieta, dni)]."""
    dates = [p[0] for p in points]
    import bisect
    acc = {b[0]: {h[0]: [] for h in horizons} for b in buckets}
    for i, (d, px, f) in enumerate(points):
        b = next((b[0] for b in buckets if b[1] <= f < b[2]), None)
        if b is None:
            continue
        for lab, days in horizons:
            j = bisect.bisect_left(dates, d + timedelta(days=days))
            if j < len(points) and (points[j][0] - d).days <= days + 10:
                acc[b][lab].append(points[j][1] / px - 1)
    out = []
    for name, lo, hi in buckets:
        row = {"bucket": name, "range": [lo, hi], "n": len([p for p in points if lo <= p[2] < hi])}
        for lab, _ in horizons:
            v = acc[name][lab]
            row[lab] = {"avg_pct": rnd(sum(v) / len(v) * 100, 1) if v else None,
                        "median_pct": rnd(sorted(v)[len(v) // 2] * 100, 1) if v else None,
                        "pos_pct": rnd(sum(1 for x in v if x > 0) / len(v) * 100, 0) if v else None,
                        "n": len(v)}
        out.append(row)
    return out


def spx_vix():
    _, spx = yahoo_chart("^GSPC", "max", "1mo")
    _, vix = yahoo_chart("^VIX", "max", "1mo")
    vm = {(d.year, d.month): c for d, c, *_ in vix}
    pts = [(d, c, vm[(d.year, d.month)]) for d, c, *_ in spx if (d.year, d.month) in vm and d.year >= 1990]
    buckets = [("VIX < 15 (spokój)", 0, 15), ("VIX 15–20", 15, 20), ("VIX 20–30 (niepokój)", 20, 30),
               ("VIX ≥ 30 (silny strach)", 30, 1000)]
    hz = [("1m", 30), ("3m", 91), ("6m", 182), ("12m", 365)]
    return {"series": [[d.isoformat()[:7], rnd(p, 1), rnd(f, 1)] for d, p, f in pts],
            "stats": fwd_stats(pts, hz, buckets), "from": pts[0][0].isoformat()[:7],
            "note": "Zamknięcia miesięczne S&P 500 (^GSPC) i VIX (^VIX) od 1990 r., Yahoo Finance. Zwrot bez dywidend."}


def btc_fng():
    if not FNG_ALL:
        raise RuntimeError("brak historii Crypto Fear & Greed")
    _, rows = yahoo_chart("BTC-USD", "max", "1d")
    px = {d: c for d, c, *_ in rows}
    pts = [(d, px[d], v) for d, v in FNG_ALL if d in px]
    buckets = [("Skrajny strach (0–24)", 0, 25), ("Strach (25–44)", 25, 45), ("Neutralnie (45–55)", 45, 56),
               ("Chciwość (56–75)", 56, 76), ("Skrajna chciwość (76–100)", 76, 101)]
    hz = [("1m", 30), ("3m", 91), ("6m", 182), ("12m", 365)]
    wk = {}
    for d, p, f in pts:
        wk[d.isocalendar()[:2]] = (d, p, f)
    series = [[d.isoformat(), rnd(p, 0), f] for d, p, f in (wk[k] for k in sorted(wk))]
    return {"series": series, "stats": fwd_stats(pts, hz, buckets), "from": pts[0][0].isoformat(),
            "note": "Dzienne zamknięcia BTC-USD (Yahoo Finance) i indeks Crypto Fear & Greed (alternative.me) od 2018 r."}


# ----------------------------------------------------------------- dodatkowe sekcje
def quote(sym, name=None, rng="1y"):
    """Cena, zmiana dnia, 1 mies., od początku roku, 52 tyg. i wykres tygodniowy."""
    meta, rows = yahoo_chart(sym, rng, "1d")
    closes = [r[1] for r in rows]
    last_d = rows[-1][0]
    price = meta.get("regularMarketPrice") or closes[-1]

    def back(days):
        t = last_d - timedelta(days=days)
        c = [r[1] for r in rows if r[0] <= t]
        return c[-1] if c else None
    ytd_base = [r[1] for r in rows if r[0].year < last_d.year]
    yr = [r for r in rows if r[0] >= last_d - timedelta(days=365)]
    return {"symbol": sym, "name": name or sym, "price": rnd(price, 4),
            "change_pct": rnd(pct(price, closes[-2] if len(closes) > 1 else None)),
            "m1_pct": rnd(pct(price, back(30))), "ytd_pct": rnd(pct(price, ytd_base[-1])) if ytd_base else None,
            "high52": rnd(max((r[2] or r[1]) for r in yr), 4), "low52": rnd(min((r[3] or r[1]) for r in yr), 4),
            "spark": [[d.isoformat(), rnd(c, 4)] for d, c in weekly(rows)][-52:],
            "currency": meta.get("currency"), "date": last_d.isoformat(),
            **({"y1_pct": rnd(pct(price, back(365)), 1),
                "y3_cagr": rnd(((price / back(1095)) ** (1 / 3) - 1) * 100, 1) if back(1095) and rows[0][0] <= last_d - timedelta(days=1090) else None,
                "y5_cagr": rnd(((price / back(1825)) ** (1 / 5) - 1) * 100, 1) if back(1825) and rows[0][0] <= last_d - timedelta(days=1820) else None}
               if rng in ("5y", "10y", "max") else {})}


def quotes(items, rng="1y"):
    out = []
    for sym, name in items:
        try:
            out.append(quote(sym, name, rng))
        except Exception as e:
            print(f"  quote {sym}: {e}", file=sys.stderr)
            out.append({"symbol": sym, "name": name, "price": None})
        time.sleep(0.2)
    if not any(x.get("price") is not None for x in out):
        raise RuntimeError("brak notowań")
    return out


WORLD = [("^GSPC", "S&P 500"), ("^NDX", "Nasdaq 100"), ("^DJI", "Dow Jones"), ("^RUT", "Russell 2000"),
         ("^GDAXI", "DAX"), ("^FTSE", "FTSE 100"), ("^N225", "Nikkei 225"), ("^HSI", "Hang Seng")]
FUTURES = [("NQ=F", "Nasdaq 100 (NQ)"), ("ES=F", "S&P 500 (ES)"), ("YM=F", "Dow (YM)"), ("RTY=F", "Russell (RTY)")]
COMMOD = [("DX-Y.NYB", "Indeks dolara (DXY)"), ("CL=F", "Ropa WTI"), ("BZ=F", "Ropa Brent"),
          ("HG=F", "Miedź"), ("NG=F", "Gaz ziemny (USA)")]
SECTORS = [("XLK", "Technologia"), ("XLC", "Komunikacja"), ("XLY", "Dobra luksusowe"), ("XLF", "Finanse"),
           ("XLV", "Ochrona zdrowia"), ("XLI", "Przemysł"), ("XLE", "Energia"), ("XLP", "Dobra podstawowe"),
           ("XLB", "Materiały"), ("XLU", "Użyteczność publ."), ("XLRE", "Nieruchomości")]
VIXS = [("^VIX9D", "VIX 9 dni"), ("^VIX", "VIX 30 dni"), ("^VIX3M", "VIX 3 mies."), ("^VIX6M", "VIX 6 mies.")]


def poland():
    res = {"fx": quotes([("PLN=X", "USD/PLN"), ("EURPLN=X", "EUR/PLN"), ("CHFPLN=X", "CHF/PLN")])}
    wig = None
    for sym in ("WIG20.WA", "^WIG20"):
        try:
            wig = quote(sym, "WIG20")
            break
        except Exception as e:
            print(f"  {sym}: {e}", file=sys.stderr)
    if wig is None:
        try:
            txt = http_get("https://stooq.com/q/l/?s=wig20&f=sd2t2ohlcp&h&e=csv", {"User-Agent": "dashboard-rynkowy/1.0"})
            r = list(csv.DictReader(io.StringIO(txt)))[0]
            c = float(r["Close"])
            prev = float(r.get("Prev") or 0) or None
            wig = {"symbol": "WIG20", "name": "WIG20", "price": c, "change_pct": rnd(pct(c, prev)), "date": r.get("Date"),
                   "source": "Stooq"}
        except Exception as e:
            print(f"  stooq wig20: {e}", file=sys.stderr)
    res["wig20"] = wig
    try:
        xml = http_get("https://static.nbp.pl/dane/stopy/stopy_procentowe.xml", {"User-Agent": "dashboard-rynkowy/1.0"})
        root = ET.fromstring(xml.encode("utf-8") if xml.startswith("<?xml") is False else xml.encode("utf-8"))
        best = None
        for tab in root.iter():
            for poz in tab.findall("pozycja"):
                if poz.get("id") == "ref":
                    d = poz.get("obowiazuje_od") or tab.get("obowiazuje_od") or ""
                    if best is None or d > best[1]:
                        best = (float(poz.get("oprocentowanie").replace(",", ".")), d)
        if best:
            res["nbp_ref"] = {"value": best[0], "since": best[1]}
    except Exception as e:
        print(f"  NBP: {e}", file=sys.stderr)
    return res


def treasury_curve():
    rows = []
    for y in (TODAY.year - 1, TODAY.year):
        url = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/"
               f"{y}/all?type=daily_treasury_yield_curve&field_tdr_date_value={y}&page&_format=csv")
        for r in csv.DictReader(io.StringIO(http_get(url, {"User-Agent": "dashboard-rynkowy/1.0"}))):
            m, d, yy = r["Date"].split("/")
            rows.append((f"{yy}-{m}-{d}", r))
    rows.sort(key=lambda x: x[0])
    if not rows:
        raise RuntimeError("Treasury: brak danych")
    mats = ["1 Mo", "3 Mo", "6 Mo", "1 Yr", "2 Yr", "3 Yr", "5 Yr", "7 Yr", "10 Yr", "20 Yr", "30 Yr"]
    pl = {"1 Mo": "1M", "3 Mo": "3M", "6 Mo": "6M", "1 Yr": "1R", "2 Yr": "2L", "3 Yr": "3L", "5 Yr": "5L",
          "7 Yr": "7L", "10 Yr": "10L", "20 Yr": "20L", "30 Yr": "30L"}

    def curve(r):
        return [[pl[m], float(r[m])] for m in mats if r.get(m)]
    last_d, last = rows[-1]
    yago = [r for d, r in rows if d <= (date.fromisoformat(last_d) - timedelta(days=365)).isoformat()]
    spread = [[d, rnd((float(r["10 Yr"]) - float(r["2 Yr"])) * 100, 0)] for d, r in rows if r.get("10 Yr") and r.get("2 Yr")]
    s3m = [[d, rnd((float(r["10 Yr"]) - float(r["3 Mo"])) * 100, 0)] for d, r in rows if r.get("10 Yr") and r.get("3 Mo")]
    return {"date": last_d, "curve": curve(last), "curve_year_ago": curve(yago[-1]) if yago else None,
            "spread_2_10_bp": spread[-1][1] if spread else None, "spread_3m_10_bp": s3m[-1][1] if s3m else None,
            "spread_history": spread[-260:]}


def ndx_constituents():
    page = http_get("https://en.wikipedia.org/wiki/Nasdaq-100", {"User-Agent": "dashboard-rynkowy/1.0 (static market dashboard)"})
    tables = re.findall(r"<table[^>]*>(.*?)</table>", page, re.S)
    body = next((t for t in tables if re.search(r"<th[^>]*>\s*(Ticker|Symbol)", t)), None)
    if not body:
        raise RuntimeError("Wikipedia: brak tabeli")
    out = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", body, re.S):
        cells = [re.sub(r"<[^>]+>", "", c).strip() for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S)]
        if len(cells) >= 2:
            tick = next((c for c in cells[:2] if re.fullmatch(r"[A-Z]{1,5}", c)), None)
            name = cells[0] if cells[0] != tick else cells[1]
            if tick:
                out.append((tick, html.unescape(name)))
    if len(out) < 80:
        raise RuntimeError(f"Wikipedia: tylko {len(out)} spółek")
    return out


def ndx_movers():
    try:
        cons = ndx_constituents()
    except Exception as e:
        print(f"  Wikipedia: {e}; lista zapasowa", file=sys.stderr)
        with open(os.path.join(ROOT, "scripts", "ndx100_fallback.txt"), encoding="utf-8") as f:
            cons = [tuple(l.strip().split(" ", 1)) for l in f if l.strip() and not l.startswith("#")]
    names = dict(cons)
    res = []
    syms = [s for s, _ in cons]
    for i in range(0, len(syms), 20):
        chunk = syms[i:i + 20]
        try:
            j = get_json("https://query1.finance.yahoo.com/v8/finance/spark?symbols=" + ",".join(chunk) + "&range=5d&interval=1d")
            for s in chunk:
                v = j.get(s) or {}
                cl = [c for c in (v.get("close") or []) if c is not None]
                if len(cl) >= 2:
                    res.append({"symbol": s, "name": names[s], "price": rnd(cl[-1]), "change_pct": rnd(pct(cl[-1], cl[-2]))})
        except Exception as e:
            print(f"  spark {chunk[0]}…: {e}; pojedynczo", file=sys.stderr)
            for s in chunk:
                try:
                    _, rows = yahoo_chart(s, "5d", "1d")
                    res.append({"symbol": s, "name": names[s], "price": rnd(rows[-1][1]), "change_pct": rnd(pct(rows[-1][1], rows[-2][1]))})
                except Exception:
                    pass
                time.sleep(0.15)
    res = [r for r in res if r["change_pct"] is not None]
    if len(res) < 50:
        raise RuntimeError(f"za mało notowań ({len(res)})")
    res.sort(key=lambda r: r["change_pct"], reverse=True)
    adv = sum(1 for r in res if r["change_pct"] > 0)
    return {"gainers": res[:8], "losers": res[-8:][::-1], "advancers": adv, "decliners": len(res) - adv, "count": len(res)}


def seasonality():
    out = {}
    for sym, name in (("^GSPC", "S&P 500"), ("^NDX", "Nasdaq 100")):
        _, rows = yahoo_chart(sym, "max", "1mo")
        rows = [r for r in rows if r[0].day == 1 or True]
        months = {}
        for (d0, c0, *_), (d1, c1, *_) in zip(rows[:-1], rows[1:]):
            if d1.year == TODAY.year and d1.month == TODAY.month:
                continue  # bieżący, niezamknięty miesiąc
            months.setdefault(d1.month, []).append(c1 / c0 - 1)
        stats = []
        for m in range(1, 13):
            v = months.get(m, [])
            stats.append({"month": m, "avg_pct": rnd(sum(v) / len(v) * 100, 2) if v else None,
                          "pos_pct": rnd(sum(1 for x in v if x > 0) / len(v) * 100, 0) if v else None, "n": len(v)})
        out[sym] = {"name": name, "from": rows[0][0].isoformat()[:4], "months": stats}
    return out


def drawdowns():
    out = []
    for sym, name in (("^GSPC", "S&P 500"), ("^NDX", "Nasdaq 100"), ("^GDAXI", "DAX"), ("BTC-USD", "Bitcoin"), ("GC=F", "Złoto")):
        try:
            meta, rows = yahoo_chart(sym, "max", "1mo")
            _, drows = yahoo_chart(sym, "5d", "1d")
            price = meta.get("regularMarketPrice") or drows[-1][1]
            hi_row = max(rows + drows, key=lambda r: r[2] or r[1])
            ath = hi_row[2] or hi_row[1]
            out.append({"symbol": sym, "name": name, "price": rnd(price), "ath": rnd(ath), "ath_month": hi_row[0].isoformat()[:7],
                        "dd_pct": rnd(pct(price, ath), 1)})
        except Exception as e:
            print(f"  drawdown {sym}: {e}", file=sys.stderr)
    if not out:
        raise RuntimeError("brak danych")
    return out


def multpl(path):
    page = http_get(f"https://www.multpl.com/{path}", {"User-Agent": "Mozilla/5.0"})
    m = re.search(r'id="current".*?</b>\s*([0-9]+(?:\.[0-9]+)?)', page, re.S)
    if not m:
        raise RuntimeError("multpl: nie znaleziono wartości")
    return float(m.group(1))


def valuation():
    res = {}
    for key, path in (("pe", "s-p-500-pe-ratio"), ("cape", "shiller-pe"), ("div_yield", "s-p-500-dividend-yield"),
                      ("earnings_yield", "s-p-500-earnings-yield")):
        try:
            res[key] = multpl(path)
        except Exception as e:
            print(f"  multpl {path}: {e}", file=sys.stderr)
        time.sleep(0.5)
    if "pe" not in res:
        try:  # zapas: Yahoo – SPY (ETF na S&P 500), P/E i stopa dywidendy
            sd = yahoo_summary("SPY", "summaryDetail").get("summaryDetail") or {}
            if raw(sd.get("trailingPE")):
                res["pe"] = rnd(raw(sd["trailingPE"]), 1)
                res["earnings_yield"] = rnd(100 / raw(sd["trailingPE"]), 2)
                res["pe_source"] = "Yahoo (SPY)"
            if raw(sd.get("yield")) and "div_yield" not in res:
                res["div_yield"] = rnd(raw(sd["yield"]) * 100, 2)
        except Exception as e:
            print(f"  SPY P/E: {e}", file=sys.stderr)
    if not res:
        raise RuntimeError("multpl i Yahoo niedostępne")
    return res


def put_call():
    for i in range(0, 8):
        d = TODAY - timedelta(days=i)
        if d.weekday() >= 5:
            continue
        try:
            j = get_json(f"https://cdn.cboe.com/data/us/options/market_statistics/daily/{d.isoformat()}_daily_options")
        except Exception:
            continue
        out = {"date": d.isoformat()}
        for r in j.get("ratios") or []:
            n = (r.get("name") or "").upper()
            try:
                v = float(r.get("value"))
            except (TypeError, ValueError):
                continue
            if n.startswith("TOTAL"):
                out["total"] = v
            elif "EQUITY" in n:
                out["equity"] = v
            elif "INDEX" in n and "VIX" not in n and "SPX" not in n:
                out["index"] = v
        if len(out) > 1:
            return out
    raise RuntimeError("CBOE: brak danych z ostatnich dni")


def crypto_top():
    j = get_json("https://api.coingecko.com/api/v3/coins/markets?vs_currency=usd&order=market_cap_desc&per_page=15&page=1"
                 "&price_change_percentage=24h,7d,30d")
    stable = {"usdt", "usdc", "dai", "usde", "fdusd", "usds", "busd", "tusd", "pyusd", "steth", "wbtc", "wsteth", "weth"}
    out = []
    for c in j:
        if c["symbol"].lower() in stable:
            continue
        out.append({"symbol": c["symbol"].upper(), "name": c["name"], "price": c["current_price"], "mcap": c["market_cap"],
                    "ch24": rnd(c.get("price_change_percentage_24h_in_currency")),
                    "ch7": rnd(c.get("price_change_percentage_7d_in_currency")),
                    "ch30": rnd(c.get("price_change_percentage_30d_in_currency"))})
    res = {"coins": out[:10]}
    try:
        g = get_json("https://api.coingecko.com/api/v3/global")["data"]["market_cap_percentage"]
        res["btc_dom"] = rnd(g.get("btc"), 2)
        res["eth_dom"] = rnd(g.get("eth"), 2)
        res["alt_dom"] = rnd(100 - (g.get("btc") or 0), 2)
    except Exception as e:
        print(f"  global: {e}", file=sys.stderr)
    return res


MACRO_PL = [("CPI", "Inflacja CPI"), ("PPI", "Inflacja producencka PPI"), ("Non-Farm", "Zatrudnienie poza rolnictwem (NFP)"),
            ("Unemployment Rate", "Stopa bezrobocia"), ("Unemployment Claims", "Wnioski o zasiłek"),
            ("PCE", "Inflacja PCE"), ("GDP", "PKB"), ("Retail Sales", "Sprzedaż detaliczna"),
            ("ISM Manufacturing", "ISM przemysł"), ("ISM Services", "ISM usługi"), ("Flash Manufacturing PMI", "PMI przemysł (wstępny)"),
            ("Flash Services PMI", "PMI usługi (wstępny)"), ("JOLTS", "Wakaty JOLTS"), ("FOMC", "Fed / FOMC"),
            ("Fed Chair", "Wystąpienie szefa Fed"), ("Consumer Sentiment", "Nastroje konsumentów (UMich)"),
            ("Consumer Confidence", "Zaufanie konsumentów"), ("ADP", "Zatrudnienie ADP"), ("Durable Goods", "Zamówienia dóbr trwałych"),
            ("Federal Funds Rate", "Decyzja Fed ws. stóp"), ("Average Hourly Earnings", "Średnie płace godzinowe"),
            ("Pending Home Sales", "Sprzedaż domów w toku"), ("Existing Home Sales", "Sprzedaż domów (rynek wtórny)"),
            ("New Home Sales", "Sprzedaż nowych domów"), ("Industrial Production", "Produkcja przemysłowa"),
            ("Trade Balance", "Bilans handlowy"), ("Treasury", "Aukcja obligacji USA")]


def macro_week():
    events = []
    errs = []
    for wk in ("thisweek", "nextweek"):
        try:
            j = get_json(f"https://nfs.faireconomy.media/ff_calendar_{wk}.json", {"User-Agent": "dashboard-rynkowy/1.0"})
        except Exception as e:
            errs.append(f"{wk}: {e}")
            continue
        for e in j:
            if e.get("country") != "USD" or e.get("impact") not in ("High", "Medium"):
                continue
            t = e.get("title", "")
            pl = next((p for k, p in MACRO_PL if k.lower() in t.lower()), None)
            events.append({"when": e.get("date"), "title_en": t, "title_pl": pl, "impact": e["impact"],
                           "forecast": e.get("forecast") or None, "previous": e.get("previous") or None})
    if not events:
        raise RuntimeError("; ".join(errs) or "brak wydarzeń")
    events.sort(key=lambda x: x["when"] or "")
    return events


ETFS = [("SPY", "SPDR S&P 500 (USA)"), ("QQQ", "Invesco QQQ – Nasdaq 100 (USA)"), ("VT", "Vanguard Total World (USA)"),
        ("VWCE.DE", "Vanguard FTSE All-World Acc (UCITS)"), ("IWDA.AS", "iShares Core MSCI World (UCITS)"),
        ("CSPX.L", "iShares Core S&P 500 (UCITS)"), ("EIMI.L", "iShares Core MSCI EM IMI (UCITS)"),
        ("CNDX.L", "iShares Nasdaq 100 (UCITS)"), ("IGLN.L", "iShares Physical Gold (UCITS)"),
        ("TLT", "iShares 20+ Year Treasury (USA)")]


def big_charts():
    out = {}
    for sym, name in (("^GSPC", "S&P 500"), ("NQ=F", "Nasdaq 100 – kontrakt NQ"), ("^NDX", "Nasdaq 100")):
        try:
            _, rows = yahoo_chart(sym, "5y", "1d")
        except Exception as e:
            print(f"  big chart {sym}: {e}", file=sys.stderr)
            continue
        last = rows[-1][0]
        out[sym] = {"name": name,
                    "d": [[d.isoformat(), rnd(c, 2)] for d, c, *_ in rows if d >= last - timedelta(days=370)],
                    "w": [[d.isoformat(), rnd(c, 2)] for d, c in weekly(rows)]}
    if not out:
        raise RuntimeError("brak danych")
    return out


def site_url():
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if "/" not in repo:
        return None
    owner, name = repo.split("/", 1)
    return f"https://{owner.lower()}.github.io/" if name.lower() == f"{owner.lower()}.github.io" else f"https://{owner.lower()}.github.io/{name}/"


def discord_post(d):
    """Raz dziennie (pon–pt, po zamknięciu sesji USA) wysyła podsumowanie na Discord przez webhook.
    Adres webhooka tylko z sekretu DISCORD_WEBHOOK_URL – nigdy nie trafia do data.json."""
    hook = os.environ.get("DISCORD_WEBHOOK_URL")
    if not hook:
        return PREV.get("discord_last_post")
    force = os.environ.get("DISCORD_FORCE") == "1"
    now = datetime.now(timezone.utc)
    if not force and (now.weekday() >= 5 or now.hour < 21):
        return PREV.get("discord_last_post")
    if not force and PREV.get("discord_last_post") == TODAY.isoformat():
        return PREV.get("discord_last_post")
    m = d["macro"]
    fields = []

    def f(name, val):
        if val:
            fields.append({"name": name, "value": val, "inline": True})
    if m.get("spx"):
        f("S&P 500", f"{plf(m['spx']['price'], 2)} ({plf(m['spx']['change_pct'], 2, True)}%)")
    nq = next((x for x in d.get("futures") or [] if x.get("symbol") == "NQ=F" and x.get("price")), None)
    if nq:
        f("Nasdaq 100 (NQ)", f"{plf(nq['price'], 2)} ({plf(nq['change_pct'], 2, True)}%)")
    if m.get("us10y"):
        f("10Y USA", f"{plf(m['us10y']['value'], 2)}% ({plf(m['us10y']['change_bp'], 0, True)} pb)")
    if m.get("fg_stocks"):
        f("Fear & Greed akcje", f"{m['fg_stocks']['value']} – {m['fg_stocks']['label']}")
    if m.get("fg_crypto"):
        f("Fear & Greed krypto", f"{m['fg_crypto']['value']} – {m['fg_crypto']['label']}")
    btc = next((x for x in d.get("instruments") or [] if x.get("symbol") == "BTC-USD" and x.get("price")), None)
    if btc:
        f("Bitcoin", f"${plf(btc['price'], 0)} ({plf(btc['change_pct'], 2, True)}%)")
    fx = next((x for x in (d.get("poland") or {}).get("fx") or [] if x.get("symbol") == "PLN=X" and x.get("price")), None)
    if fx:
        f("USD/PLN", f"{plf(fx['price'], 4)} ({plf(fx['change_pct'], 2, True)}%)")
    notes = (d.get("summary") or {}).get("notes") or []
    url = site_url()
    payload = {"username": "Monitor rynkowy", "embeds": [{
        "title": f"Podsumowanie dnia – {TODAY.strftime('%d.%m.%Y')}",
        "url": url, "color": 0xFF4D5E,
        "description": "\n".join("• " + n for n in notes[:7]) or None,
        "fields": fields,
        "footer": {"text": "Dane informacyjne, nie porada inwestycyjna."},
        "timestamp": iso()}]}
    req = urllib.request.Request(hook, data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json", "User-Agent": "dashboard-rynkowy/1.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        if r.status >= 300:
            raise RuntimeError(f"Discord HTTP {r.status}")
    print("[ok]   discord: wysłano podsumowanie")
    return TODAY.isoformat()


# ----------------------------------------------------------------- podsumowanie
def plf(v, n=1, plus=False):
    t = f"{v:+.{n}f}" if plus else f"{v:.{n}f}"
    return t.replace(".", ",").replace("-", "−")


def market_status(d):
    """Czy sesja na Wall Street trwa (pon–pt 9:30–16:00 czasu NY) i z którego dnia są ostatnie notowania."""
    ny = NOW.astimezone(NY)
    last = (d["macro"].get("spx") or {}).get("date")
    open_ = (ny.weekday() < 5 and (9, 30) <= (ny.hour, ny.minute) < (16, 0)
             and last == ny.date().isoformat())
    return {"open": open_, "last_session": last}


DNI_MSC = ["poniedziałkowej", "wtorkowej", "środowej", "czwartkowej", "piątkowej", "sobotniej", "niedzielnej"]


def key_events(d):
    """Najbliższe CPI, NFP i FOMC z godziną (UTC), niezależnie od zakresu kalendarza."""
    with open(TERMINY, encoding="utf-8") as f:
        t = json.load(f)
    out = []
    for typ, title, dates, hh, mm in (("cpi", "CPI (inflacja USA)", t["cpi"], 8, 30),
                                      ("jobs", "NFP (rynek pracy USA)", t["nfp"], 8, 30),
                                      ("fed", "Decyzja FOMC", [e["date"] for e in fomc_dates(d)], 14, 0)):
        for ds in sorted(dates):
            at = datetime.combine(date.fromisoformat(ds), datetime.min.time()).replace(hour=hh, minute=mm, tzinfo=NY)
            if at.astimezone(timezone.utc) > NOW - timedelta(hours=2):
                out.append({"type": typ, "title": title, "date": ds, "at": at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")})
                break
    return sorted(out, key=lambda x: x["at"])


def fomc_dates(d):
    return [e for e in (d.get("calendar") or []) if e.get("type") == "fed"] or (fomc() or [])


def summary(d):
    m = d["macro"]
    tiles, notes = [], []
    st = d.get("market_status") or {}
    if st.get("open") or not st.get("last_session"):
        when = "w ciągu dnia"
    else:
        wd = date.fromisoformat(st["last_session"]).weekday()
        when = f"na {DNI_MSC[wd]} sesji ({date.fromisoformat(st['last_session']).strftime('%d.%m')})"
    spx = m.get("spx")
    if spx:
        tiles.append({"label": "S&P 500", "value": spx["price"], "change_pct": spx["change_pct"], "fmt": "num"})
        c = spx["change_pct"]
        if c is not None and abs(c) >= 1:
            verb = ("rośnie" if c > 0 else "spada") if st.get("open") else ("wzrósł" if c > 0 else "spadł")
            notes.append(f"S&P 500 {verb} o {plf(abs(c),1)}% {when}.")
    y = m.get("us10y")
    if y:
        tiles.append({"label": "10Y USA", "value": y["value"], "change_bp": y["change_bp"], "fmt": "pct"})
        if y["change_bp"] is not None and abs(y["change_bp"]) >= 5:
            notes.append(f"Rentowność 10Y {'rośnie' if y['change_bp'] > 0 else 'spada'} ({plf(y['change_bp'],0,True)} pb).")
    f = m.get("fg_stocks")
    if f:
        tiles.append({"label": "Fear & Greed akcje", "value": f["value"], "sub": f["label"], "fmt": "int"})
        notes.append(f"Fear & Greed (akcje): {f['value']} – {f['label']}.")
    c = m.get("fg_crypto")
    if c:
        tiles.append({"label": "Fear & Greed krypto", "value": c["value"], "sub": c["label"], "fmt": "int"})
        notes.append(f"Fear & Greed (krypto): {c['value']} – {c['label']}.")
    btc = next((x for x in d.get("instruments") or [] if x["symbol"] == "BTC-USD"), None)
    if btc and btc.get("price") is not None:
        tiles.append({"label": "Bitcoin", "value": btc["price"], "change_pct": btc["change_pct"], "fmt": "usd"})
        if btc["from_high_pct"] is not None and btc["from_high_pct"] <= -20:
            notes.append(f"BTC jest {plf(abs(btc['from_high_pct']),0)}% poniżej szczytu z 52 tygodni.")
    vix = m.get("vix")
    if vix and vix.get("value") is not None:
        if vix["value"] >= 25:
            notes.append(f"VIX na poziomie {plf(vix['value'],1)} – podwyższona zmienność.")
        elif vix["value"] < 14:
            notes.append(f"VIX na poziomie {plf(vix['value'],1)} – niska zmienność.")
    for x in d.get("instruments") or []:
        if x["kind"] == "akcje" and x.get("change_pct") is not None and abs(x["change_pct"]) >= 3:
            notes.append(f"{x['name']}: {plf(x['change_pct'],1,True)}% {when}.")
    yc = d.get("yield_curve") or {}
    if yc.get("spread_2_10_bp") is not None and yc["spread_2_10_bp"] < 0:
        notes.append(f"Krzywa rentowności odwrócona: 10L − 2L = {plf(yc['spread_2_10_bp'],0)} pb.")
    pl = (d.get("poland") or {}).get("fx") or []
    usdpln = next((x for x in pl if x.get("symbol") == "PLN=X" and x.get("change_pct") is not None), None)
    if usdpln and abs(usdpln["change_pct"]) >= 0.7:
        notes.append(f"USD/PLN {'rośnie' if usdpln['change_pct'] > 0 else 'spada'} o {plf(abs(usdpln['change_pct']),1)}%.")
    mv = d.get("ndx_movers") or {}
    if mv.get("count"):
        notes.append(f"Nasdaq 100: {mv['advancers']} spółek w górę, {mv['decliners']} w dół.")
    up = [e for e in (d.get("calendar") or []) if 0 <= (date.fromisoformat(e["date"]) - TODAY).days <= 7]
    for e in up[:3]:
        dd = (date.fromisoformat(e["date"]) - TODAY).days
        notes.append(f"{e['title']} {'dziś' if dd == 0 else 'jutro' if dd == 1 else f'za {dd} dni'}.")
    return {"tiles": tiles[:5], "notes": notes[:9]}


# ----------------------------------------------------------------- main
def main():
    d = {"generated": iso(), "timezone_display": "Europe/Warsaw", "macro": {}}
    m = d["macro"]
    m["fed"] = run("fred_fed", "FRED (DFEDTARL/DFEDTARU, FEDFUNDS)", "https://fred.stlouisfed.org/series/DFEDTARU", macro_fed) \
        or run("nyfed_effr", "NY Fed – EFFR i przedział docelowy (zapas)", "https://www.newyorkfed.org/markets/reference-rates/effr", macro_fed_nyfed)
    m["us10y"] = run("fred_dgs10", "FRED DGS10", "https://fred.stlouisfed.org/series/DGS10", macro_10y) \
        or run("treasury_10y", "US Treasury – rentowności (zapas)", "https://home.treasury.gov/resource-center/data-chart-center/interest-rates", macro_10y_treasury) \
        or run("yahoo_tnx", "Yahoo ^TNX (zapas)", "https://finance.yahoo.com/quote/%5ETNX", macro_10y_yahoo)
    m["cpi"] = run("fred_cpi", "FRED CPIAUCSL", "https://fred.stlouisfed.org/series/CPIAUCSL", macro_cpi) \
        or run("bls_api_cpi", "BLS API – CPI-U (zapas)", "https://www.bls.gov/cpi/", macro_cpi_bls) \
        or run("dbnomics_cpi", "DBnomics – CPI-U (zapas 2)", "https://db.nomics.world/BLS/cu/CUSR0000SA0", macro_cpi_dbnomics)
    m["eurusd"] = run("ecb_eurusd", "EBC kurs referencyjny", "https://data.ecb.europa.eu/", macro_eurusd) \
        or run("yahoo_eurusd", "Yahoo EURUSD=X (zapas)", "https://finance.yahoo.com/quote/EURUSD%3DX", macro_eurusd_yahoo)
    m["fg_stocks"] = run("cnn_fg", "CNN Fear & Greed", "https://edition.cnn.com/markets/fear-and-greed", fg_cnn)
    m["fg_crypto"] = run("altme_fng", "alternative.me Crypto Fear & Greed", "https://alternative.me/crypto/fear-and-greed-index/", fg_crypto)

    def spx():
        meta, rows = yahoo_chart("^GSPC", "5d", "1d")
        p = meta.get("regularMarketPrice") or rows[-1][1]
        return {"symbol": "^GSPC", "price": rnd(p), "change_pct": rnd(pct(p, rows[-2][1])), "date": rows[-1][0].isoformat()}

    def vix():
        meta, rows = yahoo_chart("^VIX", "5d", "1d")
        return {"value": rnd(meta.get("regularMarketPrice") or rows[-1][1]), "change": rnd(rows[-1][1] - rows[-2][1]),
                "date": rows[-1][0].isoformat()}
    m["spx"] = run("yahoo_spx", "Yahoo Finance ^GSPC", "https://finance.yahoo.com/quote/%5EGSPC", spx)
    m["vix"] = run("yahoo_vix", "Yahoo Finance ^VIX", "https://finance.yahoo.com/quote/%5EVIX", vix)

    instr = []
    for sym, name, kind in INSTR:
        r = run(f"yahoo_{sym}", f"Yahoo Finance {sym}", f"https://finance.yahoo.com/quote/{urllib.parse.quote(sym)}",
                lambda s=sym, n=name, k=kind: instrument(s, n, k))
        instr.append(r or {"symbol": sym, "name": name, "kind": kind, "price": None})
    d["instruments"] = instr
    g = next((x for x in instr if x["symbol"] == "GC=F"), {})
    s = next((x for x in instr if x["symbol"] == "SI=F"), {})
    if g.get("price") and s.get("price"):
        sd = dict(s.get("spark") or [])
        d["gold_silver"] = {"ratio": rnd(g["price"] / s["price"], 1),
                            "spark": [[dd, rnd(v / sd[dd], 2)] for dd, v in g.get("spark") or [] if sd.get(dd)]}
    else:
        d["gold_silver"] = None

    d["earnings"] = run("yahoo_earnings", "Yahoo Finance (wyniki, konsensus EPS, daty raportów)",
                        "https://finance.yahoo.com/calendar/earnings", earnings_all)
    with open(CAPEX, encoding="utf-8") as f:
        d["capex"] = json.load(f)
    d["insiders"] = (run("sec_form4", "SEC EDGAR (Form 4)", "https://www.sec.gov/edgar/search/", insiders)
                     if os.environ.get("SEC_USER_AGENT") else None) \
        or run("openinsider", "OpenInsider (Form 4, zapas)", "http://openinsider.com/", insiders_openinsider)
    d["news"] = run("news", "RSS (CNBC, MarketWatch, Bloomberg, Yahoo, Fed, Decrypt, Cointelegraph)", "", news_all)

    cal = []
    fo = run("fed_fomc", "Fed – kalendarz FOMC", "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm", fomc)
    cal += fo or []
    # BLS blokuje pobieranie z serwerów GitHuba (403); terminy CPI/NFP z kalendarza makro (Forex Factory)
    for e in d["earnings"] or []:
        if e.get("next_date"):
            cal.append({"date": e["next_date"], "type": "earnings",
                        "title": f"Wyniki {e['name']} ({e['symbol']})",
                        "note": "data szacunkowa" if e.get("next_date_estimated") else None})
    cal = [x for x in cal if TODAY.isoformat() <= x["date"] <= CAL_END.isoformat()]
    d["calendar"] = sorted({(x["date"], x["title"]): x for x in cal}.values(), key=lambda x: x["date"])

    d["btc"] = run("btc_onchain", "CoinGecko + mempool.space", "https://mempool.space/", btc_onchain)
    d["fear_returns"] = {
        "spx_vix": run("hist_spx_vix", "Yahoo Finance ^GSPC/^VIX (historia)", "https://finance.yahoo.com/quote/%5EVIX", spx_vix),
        "btc_fng": run("hist_btc_fng", "Yahoo BTC-USD + alternative.me (historia)", "https://alternative.me/crypto/fear-and-greed-index/", btc_fng),
    }
    Y = "https://finance.yahoo.com/"
    d["world"] = run("yahoo_world", "Yahoo Finance – indeksy świata", Y, lambda: quotes(WORLD))
    d["futures"] = run("yahoo_futures", "Yahoo Finance – kontrakty terminowe", Y, lambda: quotes(FUTURES))
    d["commodities"] = run("yahoo_commod", "Yahoo Finance – dolar i surowce", Y, lambda: quotes(COMMOD))
    d["sectors"] = run("yahoo_sectors", "Yahoo Finance – ETF-y sektorowe SPDR", Y, lambda: quotes(SECTORS))
    d["vix_term"] = run("yahoo_vixterm", "Yahoo Finance / Cboe – indeksy VIX", "https://www.cboe.com/tradable_products/vix/", lambda: quotes(VIXS, "3mo"))
    d["poland"] = run("poland", "Yahoo Finance (PLN, WIG20), NBP (stopa referencyjna)", "https://nbp.pl/polityka-pieniezna/decyzje-rpp/podstawowe-stopy-procentowe-nbp/", poland)
    d["yield_curve"] = run("treasury_curve", "US Treasury – krzywa rentowności", "https://home.treasury.gov/resource-center/data-chart-center/interest-rates", treasury_curve)
    d["ndx_movers"] = run("ndx_movers", "Yahoo Finance + lista spółek z Wikipedii", "https://en.wikipedia.org/wiki/Nasdaq-100", ndx_movers)
    d["seasonality"] = run("seasonality", "Yahoo Finance – historia miesięczna", Y, seasonality)
    d["drawdowns"] = run("drawdowns", "Yahoo Finance – szczyty historyczne", Y, drawdowns)
    d["valuation"] = run("multpl", "multpl.com (P/E, CAPE), zapas: Yahoo SPY", "https://www.multpl.com/", valuation)
    d["put_call"] = run("cboe_pc", "Cboe – statystyki opcji", "https://www.cboe.com/us/options/market_statistics/daily/", put_call)
    d["crypto_top"] = run("coingecko_top", "CoinGecko – top kryptowalut", "https://www.coingecko.com/", crypto_top)
    d["macro_week"] = run("ff_calendar", "Kalendarz makro (Forex Factory)", "https://www.forexfactory.com/calendar", macro_week)
    for e in d["macro_week"] or []:
        if e["impact"] == "High" and e.get("when"):
            dd = e["when"][:10]
            if TODAY.isoformat() <= dd <= CAL_END.isoformat():
                d["calendar"].append({"date": dd, "type": "macro", "title": e["title_pl"] or e["title_en"], "note": "wysoki wpływ (USA)"})
    d["calendar"] = sorted({(x["date"], x["title"]): x for x in d["calendar"]}.values(), key=lambda x: x["date"])
    d["etfs"] = run("yahoo_etfs", "Yahoo Finance – ETF-y", "https://finance.yahoo.com/", lambda: quotes(ETFS, "10y"))
    d["big_charts"] = run("yahoo_bigcharts", "Yahoo Finance – historia dzienna (5 lat)", "https://finance.yahoo.com/", big_charts)
    d["market_status"] = market_status(d)
    d["key_events"] = run("key_events", "BLS (terminy CPI i NFP) + Fed (FOMC)", "https://www.bls.gov/schedule/news_release/cpi.htm", lambda: key_events(d))
    d["summary"] = summary(d)
    try:
        d["discord_last_post"] = discord_post(d)
    except Exception as e:
        print(f"[FAIL] discord: {e}", file=sys.stderr)
        d["discord_last_post"] = PREV.get("discord_last_post")
    for prim, fbs in (("fred_fed", ["nyfed_effr"]), ("fred_dgs10", ["treasury_10y", "yahoo_tnx"]),
                      ("fred_cpi", ["bls_api_cpi", "dbnomics_cpi"]), ("ecb_eurusd", ["yahoo_eurusd"]),
                      ("sec_form4", ["openinsider"])):
        p = SOURCES.get(prim)
        ok_fb = next((f for f in fbs if (SOURCES.get(f) or {}).get("ok")), None)
        if p and not p["ok"] and ok_fb:
            p["replaced_by"] = ok_fb
    d["sources"] = SOURCES
    ok = sum(1 for s in SOURCES.values() if s["ok"])
    print(f"Źródła OK: {ok}/{len(SOURCES)}")
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, OUT)
    if ok == 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
