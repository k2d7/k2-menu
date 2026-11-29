"""Duroob (دروب) — local desktop server.

Runs on 127.0.0.1 only, serves the web UI from ./web and a small JSON API that
talks to the price sources in providers.py. On Windows it opens the UI in an
Edge app window; it exits by itself a little while after the window is closed.
"""
from __future__ import annotations

import calendar
import datetime as dt
import hashlib
import hmac
import json
import mimetypes
import os
import re
import signal
import socket
import sqlite3
import statistics
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import providers as P

APP = "Duroob"
PORT = 8642
FROZEN = getattr(sys, "frozen", False)
BASE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(BASE, "web")

if os.name == "nt":
    DATA = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), APP)
else:
    DATA = os.path.join(os.path.expanduser("~"), ".duroob")
os.makedirs(DATA, exist_ok=True)
CONFIG = os.path.join(DATA, "config.json")
STORE_NAMES = {"favorites", "watches", "history", "groups", "prefs", "seasons", "baggage", "trips", "holidays"}

with open(os.path.join(WEB, "data", "cities.json"), encoding="utf-8") as f:
    CITIES = {c["id"]: c for c in json.load(f)}
with open(os.path.join(WEB, "data", "airports.json"), encoding="utf-8") as f:
    AIRPORTS = json.load(f)
with open(os.path.join(WEB, "data", "airport_geo.json"), encoding="utf-8") as f:
    AIRPORT_GEO = json.load(f)  # real airport positions (airports.json has the city's position for some codes)
BACKGROUND = "--background" in sys.argv
# Website mode: the same app served to browsers on the internet (keys come from env vars,
# each visitor's data stays in their own browser).
# Website mode: asked for with --web, or detected on Render (it sets RENDER=true), so a missing flag can't hang a deploy.
WEBSITE = "--web" in sys.argv or os.environ.get("DUROOB_WEB") == "1" or os.environ.get("RENDER") == "true"

_lock = threading.Lock()
_last_ping = time.time()


# ---------------------------------------------------------------- config + store
_req = threading.local()  # website: keys the visitor saved in their own browser, sent with each request
KEY_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")


def load_config():
    try:
        with open(CONFIG, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        cfg = {}
    if WEBSITE:
        env = lambda k: os.environ.get(k, "").strip()  # pasted keys often carry a stray space or newline
        cfg.update({"tp_token": env("TP_TOKEN"), "serp_key": env("SERP_KEY"), "tp_marker": env("TP_MARKER")})
        for k, v in (getattr(_req, "keys", None) or {}).items():
            if v:
                cfg[k] = v
    if not cfg.get("tp_marker"):
        cfg["tp_marker"] = TP_MARKER_DEFAULT
    return cfg


TP_MARKER_DEFAULT = "812806"  # the owner's Travelpayouts partner id: Aviasales links carry it so bookings earn commission


def save_config(cfg):
    with _lock:
        tmp = CONFIG + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=1)
        os.replace(tmp, CONFIG)


def store_path(name):
    return os.path.join(DATA, f"{name}.json")


def store_get(name, default=None):
    try:
        with open(store_path(name), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def store_put(name, value):
    with _lock:
        tmp = store_path(name) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(value, f, ensure_ascii=False)
        os.replace(tmp, store_path(name))


# ---------------------------------------------------------------- price history
DB = os.path.join(DATA, "prices.sqlite3")


def db():
    con = sqlite3.connect(DB, timeout=10)
    con.execute("CREATE TABLE IF NOT EXISTS obs(kind TEXT, key TEXT, day TEXT, price INTEGER, at INTEGER)")
    con.execute("CREATE INDEX IF NOT EXISTS obs_k ON obs(kind, key, day)")
    return con


def record(kind, key, day, price):
    if not price:
        return
    now = int(time.time())
    with _lock, db() as con:
        last = con.execute(
            "SELECT price, at FROM obs WHERE kind=? AND key=? AND day=? ORDER BY at DESC LIMIT 1",
            (kind, key, day)).fetchone()
        # one observation per hour per item is plenty
        if last and last[0] == int(price) and now - last[1] < 3600:
            return
        con.execute("INSERT INTO obs VALUES(?,?,?,?,?)", (kind, key, day, int(price), now))


def history(kind, key, day=None):
    with db() as con:
        if day:
            rows = con.execute("SELECT at, price FROM obs WHERE kind=? AND key=? AND day=? ORDER BY at",
                               (kind, key, day)).fetchall()
        else:
            rows = con.execute("SELECT at, price FROM obs WHERE kind=? AND key=? ORDER BY at",
                               (kind, key)).fetchall()
    return verdict([{"at": a, "price": p} for a, p in rows])


def verdict(points):
    prices = [p["price"] for p in points]
    if not prices:
        return {"points": [], "verdict": None}
    cur = prices[-1]
    med = statistics.median(prices)
    res = {"points": points[-200:], "min": min(prices), "max": max(prices), "median": round(med), "current": cur}
    if len(prices) < 3:
        res["verdict"] = "few"
    elif cur <= min(prices) * 1.02:
        res["verdict"] = "lowest"
    elif cur < med * 0.95:
        res["verdict"] = "good"
    elif cur > med * 1.08:
        res["verdict"] = "high"
    else:
        res["verdict"] = "normal"
    return res


# ---------------------------------------------------------------- helpers
def months_ahead(n=12):
    today = dt.date.today()
    out = []
    y, m = today.year, today.month
    for _ in range(n):
        out.append(f"{y:04d}-{m:02d}")
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return out


def add_days(day, n):
    return (dt.date.fromisoformat(day) + dt.timedelta(days=n)).isoformat()


def nights_between(a, b):
    return (dt.date.fromisoformat(b) - dt.date.fromisoformat(a)).days


def ages(v):
    return [int(x) for x in str(v or "").split(",") if x.strip().isdigit()]


def room_query(adults, child_ages, rooms):
    """Occupants per room to ask the hotel source for (infants under 2 don't need a bed)."""
    beds = adults + len([a for a in child_ages if a >= 2])
    rooms = max(1, rooms or 1)
    return max(1, min(4, -(-beds // rooms))), rooms


def city(cid):
    c = CITIES.get(cid)
    if not c:
        raise P.SourceError("المدينة هذي مو موجودة في قائمة الفنادق.")
    return c


# ---------------------------------------------------------------- API handlers
def api_settings(q, body):
    cfg = load_config()
    if body is not None and not WEBSITE:
        for k in ("tp_token", "tp_marker", "serp_key"):
            if k in body:
                cfg[k] = str(body[k] or "").strip()
        for k in ("home", "use_serp_hotels", "use_serp_flights", "alerts_on", "ntfy_topic"):
            if k in body:
                cfg[k] = body[k]
        save_config(cfg)
    return {
        "has_tp": bool(cfg.get("tp_token")),
        "has_serp": bool(cfg.get("serp_key")),
        "tp_marker": cfg.get("tp_marker", ""),
        "home": cfg.get("home") or "RUH",
        "use_serp_hotels": cfg.get("use_serp_hotels", True),
        "use_serp_flights": cfg.get("use_serp_flights", False),
        "data_dir": None if WEBSITE else DATA,
        "alerts_on": bool(cfg.get("alerts_on")),
        "ntfy_topic": cfg.get("ntfy_topic", ""),
        "autostart": autostart_status(),
        "can_autostart": os.name == "nt" and FROZEN and not WEBSITE,
        "web": WEBSITE,
        "suggest_wa": suggest_number(cfg),
    }


# «اقتراحك» goes to the owner's WhatsApp: number from SUGGEST_WA (website) or config.json "suggest_wa" (desktop).
SUGGEST_WA_DEFAULT = "966554255631"  # international digits, no "+". Empty = button hidden.


def suggest_number(cfg):
    v = re.sub(r"\D", "", os.environ.get("SUGGEST_WA") or str(cfg.get("suggest_wa") or "") or SUGGEST_WA_DEFAULT)
    return v if 8 <= len(v) <= 15 else ""


def _marker(link, cfg):
    if link and "aviasales" in link and cfg.get("tp_marker") and "marker=" not in link:
        link += ("&" if "?" in link else "?") + "marker=" + urllib.parse.quote(cfg["tp_marker"])
    return link


def api_places(q, body):
    return P.places(q.get("term", ""), "en" if q.get("locale") == "en" else "ar")


def api_fx(q, body):
    """Units of each currency per 1 SAR, refreshed twice a day (pegged Gulf rates if offline)."""
    want = ["SAR", "AED", "KWD", "QAR", "BHD", "OMR", "USD", "EUR", "GBP", "EGP", "TRY", "MYR"]
    try:
        d = P.http_json("https://open.er-api.com/v6/latest/USD", ttl=43200, timeout=15)
        usd = d.get("rates") or {}
        if usd.get("SAR"):
            return {"rates": {c: usd[c] / usd["SAR"] for c in want if usd.get(c)}, "live": True}
    except P.SourceError:
        pass
    return {"rates": None, "live": False}


def _avia_link(o, d, dep, ret, adults=1):
    dm = lambda x: x[8:10] + x[5:7] if x else ""
    return f"https://www.aviasales.com/search/{o}{dm(dep)}{d}{dm(ret)}{adults}"


def _nearby_dates(cfg, o, d, depart, ret, direct):
    """No cached ticket for the exact dates: pair two one-ways, or show the closest cached days (±3)."""
    tok = cfg.get("tp_token")
    out = []
    if ret:
        outs = P.tp_search(tok, o, d, depart, None, direct, limit=30)[:5]
        backs = P.tp_search(tok, d, o, ret, None, direct, limit=30)[:3]
        for a in outs:
            for b in backs:
                out.append(dict(a, price=a["price"] + b["price"], return_at=b["departure_at"], return_transfers=b.get("transfers"),
                                duration_back=b.get("duration_to"), combo=True,
                                link=_marker(_avia_link(o, d, depart, ret), cfg), back_link=_marker(b["link"], cfg)))
    if not out:
        month = P.tp_search(tok, o, d, depart[:7], ret[:7] if ret else None, direct, limit=1000)
        day0 = dt.date.fromisoformat(depart)
        for t in month:
            try:
                gap = abs((dt.date.fromisoformat((t["departure_at"] or "")[:10]) - day0).days)
            except ValueError:
                continue
            if gap <= 3:
                out.append(dict(t, near_date=True, link=_marker(t["link"], cfg)))
    return sorted(out, key=lambda t: t["price"])[:20]


def api_flights_search(q, body):
    cfg = load_config()
    o, d = q["origin"].upper(), q["destination"].upper()
    depart, ret = q["depart"], q.get("return") or None
    direct = q.get("direct") == "1"
    adults, children, infants = int(q.get("adults", 1)), int(q.get("children", 0)), int(q.get("infants", 0))
    insights = None
    use_serp = cfg.get("serp_key") and cfg.get("use_serp_flights") and len(depart) == 10
    if use_serp:
        tickets, insights = P.serp_flights(cfg["serp_key"], o, d, depart, ret, adults, children, infants,
                                           int(q.get("cls", 1)), 1 if direct else 0)
    else:
        tickets = P.tp_search(cfg.get("tp_token"), o, d, depart, ret, direct)
        for t in tickets:
            t["link"] = _marker(t["link"], cfg)
        if not tickets and len(depart) == 10:
            tickets = _nearby_dates(cfg, o, d, depart, ret, direct)
        # The free cache has no prices for some routes (Riyadh, for one): use live Google results if a key exists.
        if not tickets and cfg.get("serp_key") and len(depart) == 10:
            try:
                tickets, insights = P.serp_flights(cfg["serp_key"], o, d, depart, ret, adults, children, infants,
                                                   int(q.get("cls", 1)), 1 if direct else 0)
            except P.SourceError:
                tickets = []
    if tickets:
        best = min(tickets, key=lambda t: t["price"])
        day = (best["departure_at"] or depart)[:10] if len(depart) == 10 else depart
        record("flight", f"{o}-{d}{'-RT' if ret else ''}", day, best["price"])
    return {"tickets": tickets, "insights": insights, "no_cache": not tickets}


def _google_month(cfg, o, d, month, one_way, nights, direct):
    """One Google Flights calendar search for a month, when the free cache has nothing (Riyadh, for one)."""
    y, m = map(int, month.split("-"))
    start = max(dt.date(y, m, 1), dt.date.today())
    end = dt.date(y, m, calendar.monthrange(y, m)[1])
    if start > end or start > dt.date.today() + dt.timedelta(days=330):
        return {}
    try:
        return P.serp_calendar(cfg["serp_key"], o, d, start.isoformat(), end.isoformat(), one_way, nights, direct)
    except P.SourceError:
        return {}


def _google_range(cfg, o, d, start, end, one_way=True, nights=None):
    """Google Flights calendar between two dates (one search covers up to ~110 days)."""
    today = dt.date.today()
    s0 = max(dt.date.fromisoformat(start), today)
    e0 = min(dt.date.fromisoformat(end), s0 + dt.timedelta(days=109), today + dt.timedelta(days=330))
    if s0 > e0:
        return {}
    try:
        return P.serp_calendar(cfg["serp_key"], o, d, s0.isoformat(), e0.isoformat(), one_way, nights)
    except P.SourceError:
        return {}


def _cal(cfg, o, d, month, one_way=True, nights=None, direct=False):
    """Month calendar: the free cache first, Google Flights when it has nothing (one search)."""
    try:
        days = P.tp_month_calendar(cfg.get("tp_token"), o, d, month, one_way, direct, nights)
    except P.SourceError as e:
        if not cfg.get("serp_key") or "مفتاح" in str(e):
            raise
        days = {}
    if not days and cfg.get("serp_key"):
        days = _google_month(cfg, o, d, month, one_way, nights, direct)
    return days


def _google_year(cfg, o, d, one_way, nights, direct):
    """Cheapest day of each coming month from Google Flights: three searches of 110 days each."""
    today = dt.date.today()
    days = {}
    for i in range(3):
        start, end = today + dt.timedelta(days=110 * i), today + dt.timedelta(days=min(110 * i + 109, 325))
        try:
            days.update(P.serp_calendar(cfg["serp_key"], o, d, start.isoformat(), end.isoformat(), one_way, nights, direct))
        except P.SourceError:
            break
    months = {}
    for day, t in days.items():
        m = day[:7]
        if m not in months or t["price"] < months[m]["price"]:
            months[m] = t
    return months


def api_flights_calendar(q, body):
    cfg = load_config()
    o, d = q["origin"].upper(), q["destination"].upper()
    one_way = q.get("one_way", "1") == "1"
    direct = q.get("direct") == "1"
    key = f"{o}-{d}{'' if one_way else '-RT'}"
    nights = int(q["nights"]) if q.get("nights") else None
    if q.get("year") == "1":
        res = P.tp_year_calendar(cfg.get("tp_token"), o, d, months_ahead(12), one_way, direct)
        google = False
        if not any(res.values()) and cfg.get("serp_key"):
            res, google = _google_year(cfg, o, d, one_way, nights, direct), True
        out = {}
        for m, t in res.items():
            if t:
                t["link"] = _marker(t["link"], cfg)
                record("flight-month", key, m, t["price"])
            out[m] = t
        return {"months": out, "google": google and any(out.values())}
    days = P.tp_month_calendar(cfg.get("tp_token"), o, d, q["month"], one_way, direct, nights)
    google = False
    if not days and cfg.get("serp_key"):
        days, google = _google_month(cfg, o, d, q["month"], one_way, nights, direct), True
    for day, t in days.items():
        t["link"] = _marker(t["link"], cfg)
        record("flight", key, day, t["price"])
    return {"days": days, "google": google and bool(days)}


def _anywhere(cfg, o, month, one_way):
    """Cheapest destinations: the free cache first, then Google Travel Explore (one search) when it's empty."""
    cands = sorted({c["iata"] for c in CITIES.values() if c.get("iata")})
    tickets = P.tp_anywhere(cfg.get("tp_token"), o, month, cands, one_way)
    google = False
    in_range = month <= months_ahead(6)[-1]
    if not tickets and cfg.get("serp_key") and in_range:
        try:
            tickets, google = P.serp_explore(cfg["serp_key"], o, month, one_way), True
        except P.SourceError:
            tickets = []
    for t in tickets:
        t["link"] = _marker(t["link"], cfg)
    return tickets, google and bool(tickets)


def api_flights_anywhere(q, body):
    cfg = load_config()
    tickets, google = _anywhere(cfg, q["origin"].upper(), q["month"], q.get("one_way", "1") == "1")
    return {"tickets": tickets, "google": google}


def api_hotels_search(q, body):
    cfg = load_config()
    c = city(q["city"])
    chk_in, chk_out = q["checkin"], q["checkout"]
    adults = int(q.get("adults", 2))
    kids = ages(q.get("children"))
    rooms = int(q.get("rooms", 1))
    per_room, rooms = room_query(adults, kids, rooms)
    hotels = None
    if cfg.get("serp_key") and cfg.get("use_serp_hotels", True):
        query = q.get("near") or f"hotels in {c['en']}"
        try:
            hotels = P.serp_hotels(cfg["serp_key"], query, chk_in, chk_out, adults, kids,
                                   free_cancel=q.get("free_cancel") == "1")
        except P.SourceError:
            hotels = None  # monthly Google quota used up or Google busy: fall back to the free source
    if not hotels:
        hotels = P.xo_search(c["id"], chk_in, chk_out, per_room, rooms)
    google = bool(hotels) and hotels[0].get("source") == "Google Hotels"
    if not google:  # Google's list shows "from" prices; its real price is recorded when the hotel is opened
        for h in hotels:
            record("hotel", h["id"], chk_in, h["night"])
        if hotels:
            record("hotel-city", c["id"], chk_in, min(h["night"] for h in hotels))
    return {"hotels": hotels, "nights": nights_between(chk_in, chk_out), "per_room": per_room, "rooms": rooms,
            "source": hotels[0]["source"] if hotels else None}


def api_hotels_rates(q, body):
    cfg = load_config()
    adults = int(q.get("adults", 2))
    kids = ages(q.get("children"))
    rates = None
    if q.get("token") and cfg.get("serp_key"):
        try:
            rates = P.serp_hotel_detail(cfg["serp_key"], q["token"], q.get("query") or q.get("name", ""),
                                        q["checkin"], q["checkout"], adults, kids)
        except P.SourceError:
            rates = []
        if not rates:
            return {"rates": []}
    else:
        per_room, rooms = room_query(adults, kids, int(q.get("rooms", 1)))
        rates = P.xo_rates(q["id"], q["checkin"], q["checkout"], per_room, 1)
    if rates:
        record("hotel", q["id"], q["checkin"], rates[0]["night"])
    return {"rates": rates}


def _top_hotels(cid, n):
    return P.xo_list(cid, limit=n, sort="popularity")[:n]


def api_hotels_calendar(q, body):
    c = city(q["city"])
    hotels = _top_hotels(c["id"], 6)
    if not hotels:
        return {"days": {}, "months": {}}

    def night_price(day):
        prices = []
        for h in hotels[:4]:
            try:
                r = P.xo_rates(h["id"], day, add_days(day, 1), 2, 1)
                if r:
                    prices.append(r[0]["night"])
            except P.SourceError:
                pass
            if len(prices) >= 3:
                break
        return day, (round(statistics.median(prices)) if prices else None)

    if q.get("year") == "1":
        samples = []
        today = dt.date.today()
        for m in months_ahead(12):
            y, mo = map(int, m.split("-"))
            day = dt.date(y, mo, 15)
            if day <= today:
                day = today + dt.timedelta(days=3)
            samples.append(day.isoformat())
        with ThreadPoolExecutor(6) as ex:
            res = dict(ex.map(night_price, samples))
        months = {}
        for day, price in res.items():
            months[day[:7]] = {"price": price, "sample": day}
            if price:
                record("hotel-city-month", c["id"], day[:7], price)
        return {"months": months, "hotels": [h["name"] for h in hotels[:4]]}

    y, mo = map(int, q["month"].split("-"))
    last = calendar.monthrange(y, mo)[1]
    today = dt.date.today()
    all_days = [dt.date(y, mo, d) for d in range(1, last + 1)]
    days_future = [d for d in all_days if d >= today]
    levels: dict[str, list[str]] = {}
    for h in hotels[:3]:
        try:
            for d, lv in P.xo_heatmap(h["id"], dt.date(y, mo, last).isoformat()).items():
                levels.setdefault(d, []).append(lv)
        except P.SourceError:
            pass
    sample_days = [d.isoformat() for d in days_future[::3]]
    with ThreadPoolExecutor(6) as ex:
        prices = dict(ex.map(night_price, sample_days))
    out = {}
    for d in days_future:
        k = d.isoformat()
        lv = levels.get(k)
        level = max(set(lv), key=lv.count) if lv else None
        out[k] = {"price": prices.get(k), "level": level}
        if prices.get(k):
            record("hotel-city", c["id"], k, prices[k])
    return {"days": out, "hotels": [h["name"] for h in hotels[:3]]}


def api_trip(q, body):
    """Cheapest flight + hotel windows for a destination over some months."""
    cfg = load_config()
    c = city(q["city"])
    o = q["origin"].upper()
    d = (q.get("destination") or c["iata"]).upper()
    nights = max(1, int(q.get("nights", 5)))
    months = [m for m in q.get("months", "").split(",") if re.fullmatch(r"\d{4}-\d{2}", m)] or months_ahead(1)
    adults = int(q.get("adults", 2))
    kids = ages(q.get("children"))
    per_room, rooms = room_query(adults, kids, int(q.get("rooms", 1)))

    cands = []
    for m in months[:6]:
        try:
            days = _cal(cfg, o, d, m, False, nights)
        except P.SourceError as e:
            if "مفتاح" in str(e) or "NO_TP" in str(e):
                raise
            days = {}
        for day, t in days.items():
            if dt.date.fromisoformat(day) > dt.date.today():
                t["link"] = _marker(t["link"], cfg)
                cands.append((day, t))
    cands.sort(key=lambda x: x[1]["price"])
    cands = cands[:6]
    hotels = _top_hotels(c["id"], 10)

    def window(item):
        day, t = item
        ret = (t.get("return_at") or "")[:10] or add_days(day, nights)
        n = max(1, nights_between(day, ret))
        best = None
        for h in hotels:
            try:
                r = P.xo_rates(h["id"], day, ret, per_room, 1)
            except P.SourceError:
                continue
            if r and (best is None or r[0]["night"] < best["night"]):
                best = {"id": h["id"], "name": h["name"], "rating": h["rating"], "night": r[0]["night"],
                        "site": r[0]["site"], "lat": h["lat"], "lng": h["lng"]}
        return {"depart": day, "return": ret, "nights": n, "flight": t, "hotel": best, "rooms": rooms}

    with ThreadPoolExecutor(3) as ex:
        res = [w for w in ex.map(window, cands) if w["hotel"]]
    return {"windows": res}


# ---------------------------------------------------------------- smarter flights
HUBS = ["DXB", "SHJ", "AUH", "DOH", "BAH", "KWI", "MCT", "IST", "CAI", "AMM", "RUH", "JED", "DMM"]


def _km(a, b):
    A, B = AIRPORTS.get(a), AIRPORTS.get(b)
    if not A or not B:
        return None
    r = 3.141592653589793 / 180
    import math
    x = math.sin((B["lat"] - A["lat"]) * r / 2) ** 2 + math.cos(A["lat"] * r) * math.cos(B["lat"] * r) * math.sin((B["lng"] - A["lng"]) * r / 2) ** 2
    return 12742 * math.asin(math.sqrt(x))


def nearby(code, radius):
    out = []
    for k in AIRPORTS:
        if k != code:
            d = _km(code, k)
            if d is not None and d <= radius:
                out.append((d, k))
    return [k for _, k in sorted(out)][:4]


def _cheapest(token, o, d, day, ret=None, direct=False):
    try:
        t = P.tp_search(token, o, d, day, ret, direct, limit=30)
    except P.SourceError as e:
        if "مفتاح" in str(e) or "NO_TP" in str(e):
            raise
        return []
    return sorted(t, key=lambda x: x["price"])


def _arrival(t):
    try:
        dep = dt.datetime.fromisoformat(t["departure_at"])
        return dep + dt.timedelta(minutes=int(t.get("duration_to") or t.get("duration") or 0))
    except (TypeError, ValueError):
        return None


def api_flights_smart(q, body):
    """Cheaper ways to make the same trip: two one-ways, self-transfer via a hub, nearby airports."""
    cfg = load_config()
    tok = cfg.get("tp_token")
    o, d, dep = q["origin"].upper(), q["destination"].upper(), q["depart"]
    ret = q.get("return") or None
    out = {"base": None, "mixed": None, "split": [], "nearby": []}
    jobs = {"base": (o, d, dep, ret), "out": (o, d, dep, None)}
    if ret:
        jobs["back"] = (d, o, ret, None)
    for h in HUBS:
        if h in (o, d):
            continue
        jobs[f"h1:{h}"] = (o, h, dep, None)
        jobs[f"h2:{h}"] = (h, d, dep, None)
        jobs[f"h2n:{h}"] = (h, d, add_days(dep, 1), None)
    alt_o = nearby(o, 450)
    alt_d = nearby(d, 260)
    for a in alt_o:
        jobs[f"no:{a}"] = (a, d, dep, None)
        if ret:
            jobs[f"nob:{a}"] = (d, a, ret, None)
    for a in alt_d:
        jobs[f"nd:{a}"] = (o, a, dep, None)
        if ret:
            jobs[f"ndb:{a}"] = (a, o, ret, None)
    with ThreadPoolExecutor(8) as ex:
        res = dict(zip(jobs, ex.map(lambda a: _cheapest(tok, *a), jobs.values())))
    first = lambda k: (res.get(k) or [None])[0]
    base = first("base")
    out["base"] = base
    if ret and first("out") and first("back"):
        a, b = first("out"), first("back")
        out["mixed"] = {"out": a, "back": b, "total": a["price"] + b["price"]}
    one_way_ref = first("out")
    for h in HUBS:
        legs1 = res.get(f"h1:{h}") or []
        legs2 = (res.get(f"h2:{h}") or []) + (res.get(f"h2n:{h}") or [])
        best = None
        for l1 in legs1[:8]:
            arr = _arrival(l1)
            for l2 in legs2[:10]:
                try:
                    dep2 = dt.datetime.fromisoformat(l2["departure_at"])
                except (TypeError, ValueError):
                    continue
                if arr is None:
                    continue
                gap = (dep2 - arr).total_seconds() / 3600
                if 3 <= gap <= 24 and (best is None or l1["price"] + l2["price"] < best["total"]):
                    best = {"hub": h, "leg1": l1, "leg2": l2, "total": l1["price"] + l2["price"], "gap_hours": round(gap, 1)}
        if best and (one_way_ref is None or best["total"] < one_way_ref["price"]):
            out["split"].append(best)
    out["split"].sort(key=lambda x: x["total"])
    out["split"] = out["split"][:4]
    for a in alt_o:
        go, back = first(f"no:{a}"), first(f"nob:{a}") if ret else None
        if go and (back or not ret):
            out["nearby"].append({"kind": "origin", "airport": a, "km": round(_km(o, a) or 0), "out": go, "back": back,
                                  "total": go["price"] + (back["price"] if back else 0)})
    for a in alt_d:
        go, back = first(f"nd:{a}"), first(f"ndb:{a}") if ret else None
        if go and (back or not ret):
            out["nearby"].append({"kind": "destination", "airport": a, "km": round(_km(d, a) or 0), "out": go, "back": back,
                                  "total": go["price"] + (back["price"] if back else 0)})
    out["nearby"].sort(key=lambda x: x["total"])
    for x in [out["base"], out["mixed"] and out["mixed"]["out"], out["mixed"] and out["mixed"]["back"]]:
        if x:
            x["link"] = _marker(x["link"], cfg)
    return out


def api_flights_matrix(q, body):
    """Round-trip price grid: departure ±3 days × return ±3 days."""
    cfg = load_config()
    o, d, dep, ret = q["origin"].upper(), q["destination"].upper(), q["depart"], q["return"]
    deps = [add_days(dep, i) for i in range(-3, 4)]
    rets = [add_days(ret, i) for i in range(-3, 4)]
    pairs = sorted({(a[:7], b[:7]) for a in deps for b in rets})
    grid = {}
    for dm, rm in pairs:
        try:
            tickets = P.tp_search(cfg.get("tp_token"), o, d, dm, rm, False, limit=1000)
        except P.SourceError as e:
            if "مفتاح" in str(e) or "NO_TP" in str(e):
                raise
            continue
        for t in tickets:
            k = f"{(t['departure_at'] or '')[:10]}|{(t['return_at'] or '')[:10]}"
            if k not in grid or t["price"] < grid[k]["price"]:
                grid[k] = {"price": t["price"], "airline": t["airline"], "link": _marker(t["link"], cfg)}
    cells = {f"{a}|{b}": grid.get(f"{a}|{b}") for a in deps for b in rets if b > a}
    return {"deps": deps, "rets": rets, "cells": cells}


def api_multicity(q, body):
    """Multi-city trip. With optimize=1 the middle cities are reordered to the cheapest order."""
    import itertools
    cfg = load_config()
    tok = cfg.get("tp_token")
    origin = q["origin"].upper()
    cities = [c.upper() for c in q["cities"].split(",") if c.strip()][:5]
    nights = [max(1, int(n)) for n in (q.get("nights") or "").split(",") if n.strip().isdigit()]
    nights += [3] * (len(cities) - len(nights))
    start = q["start"]
    back_home = q.get("return", "1") == "1"
    orders = [tuple(cities)]
    estimates = []
    if q.get("optimize") == "1" and 2 <= len(cities) <= 4:
        month = start[:7]
        pts = [origin] + cities
        pairs = {(a, b) for a in pts for b in pts if a != b}

        def est(p):
            t = _cheapest(tok, p[0], p[1], month)
            return p, (t[0]["price"] if t else None)
        with ThreadPoolExecutor(8) as ex:
            price = dict(ex.map(est, pairs))
        # Legs from home with no free prices (Riyadh): one Google Explore search fills them (and the way back, roughly).
        if cfg.get("serp_key") and any(price.get((origin, c)) is None for c in cities):
            try:
                g = {t["destination"]: t["price"] for t in P.serp_explore(cfg["serp_key"], origin, month, True)}
            except P.SourceError:
                g = {}
            for c in cities:
                if price.get((origin, c)) is None and c in g:
                    price[(origin, c)] = g[c]
                if price.get((c, origin)) is None and c in g:
                    price[(c, origin)] = g[c]
        for perm in itertools.permutations(cities):
            seq = [origin, *perm] + ([origin] if back_home else [])
            legs = [price.get((seq[i], seq[i + 1])) for i in range(len(seq) - 1)]
            if all(legs):
                estimates.append({"order": list(perm), "estimate": sum(legs)})
        estimates.sort(key=lambda x: x["estimate"])
        if estimates:
            orders = [tuple(estimates[0]["order"])]
    seq = [origin, *orders[0]] + ([origin] if back_home else [])
    stay = dict(zip(cities, nights))
    legs, day = [], start
    for i in range(len(seq) - 1):
        legs.append({"from": seq[i], "to": seq[i + 1], "date": day})
        if i < len(seq) - 2 or not back_home:
            day = add_days(day, stay.get(seq[i + 1], 3))

    def price_leg(leg):
        t = _cheapest(tok, leg["from"], leg["to"], leg["date"])
        if not t:  # nothing cached that day: show the cheapest that month as a guide
            t = _cheapest(tok, leg["from"], leg["to"], leg["date"][:7])
            leg["month_guide"] = bool(t)
        if not t and cfg.get("serp_key"):  # nothing free at all (Riyadh): Google's price for that day
            g = _google_month(cfg, leg["from"], leg["to"], leg["date"][:7], True, None, False)
            if g.get(leg["date"]):
                t = [g[leg["date"]]]
            elif g:
                t = [min(g.values(), key=lambda x: x["price"])]
                leg["month_guide"] = True
        leg["ticket"] = t[0] if t else None
        if leg["ticket"]:
            leg["ticket"]["link"] = _marker(leg["ticket"]["link"], cfg)
        return leg
    with ThreadPoolExecutor(6) as ex:
        legs = list(ex.map(price_leg, legs))
    total = sum(l["ticket"]["price"] for l in legs if l["ticket"])
    return {"legs": legs, "total": total, "complete": all(l["ticket"] for l in legs),
            "orders": estimates[:6], "optimized": bool(estimates)}


# ---------------------------------------------------------------- umrah planner
MAKKAH, MADINAH = "g293993", "g298551"
HARAM = (21.4225, 39.8262)
NABAWI = (24.4672, 39.6111)
TRAIN_SAR = 160  # Haramain train, economy, one way (approximate)


def _near_hotels(cid, center, n=8):
    import math
    hs = P.xo_list(cid, limit=60, sort="popularity") or []
    def dist(h):
        if h["lat"] is None:
            return 99
        r = math.pi / 180
        x = math.sin((h["lat"] - center[0]) * r / 2) ** 2 + math.cos(center[0] * r) * math.cos(h["lat"] * r) * math.sin((h["lng"] - center[1]) * r / 2) ** 2
        return 12742 * math.asin(math.sqrt(x))
    for h in hs:
        h["km"] = round(dist(h), 2)
    return sorted([h for h in hs if h["km"] <= 1.5], key=lambda h: -(h["rating"] or 0))[:n]


def api_umrah(q, body):
    cfg = load_config()
    tok = cfg.get("tp_token")
    origin = q["origin"].upper()
    month = q["month"]
    nm, nd = max(1, int(q.get("makkah", 4))), max(0, int(q.get("madinah", 3)))
    adults = int(q.get("adults", 2))
    kids = ages(q.get("children"))
    per_room, rooms = room_query(adults, kids, int(q.get("rooms", 1)))
    first = q.get("first", "makkah")
    total_n = nm + nd
    starts = [d for d in _month_days(month) if dt.date.fromisoformat(d) > dt.date.today()]
    if not starts:
        return {"windows": []}
    # inbound/outbound airports depend on the order of the visit
    in_ap, out_ap = ("JED", "MED") if first == "makkah" else ("MED", "JED")
    if nd == 0:
        in_ap = out_ap = "JED"
    domestic = AIRPORTS.get(origin, {}).get("cc") == "SA"
    cal, no_tp = {}, False
    for key, (a, b, m) in {"in": (origin, in_ap, month), "out": (out_ap, origin, month),
                           "out2": (out_ap, origin, add_days(starts[-1], total_n)[:7])}.items():
        try:
            cal[key] = P.tp_month_calendar(tok, a, b, m, True) if a != b else {}
        except P.SourceError as e:
            if "مفتاح" in str(e):
                raise
            no_tp = no_tp or "NO_TP" in str(e)
            cal[key] = {}
    # No free prices (Riyadh): Google's calendar, one search each way.
    if cfg.get("serp_key"):
        if not cal["in"] and origin != in_ap:
            cal["in"] = _google_month(cfg, origin, in_ap, month, True, None, False)
        if not cal["out"] and not cal["out2"] and out_ap != origin:
            cal["out"] = _google_range(cfg, out_ap, origin, add_days(starts[0], total_n), add_days(starts[-1], total_n))
        no_tp = no_tp and not (cal["in"] or cal["out"])
    outs = {**cal.get("out", {}), **cal.get("out2", {})}
    cands = []
    for s in starts:
        e = add_days(s, total_n)
        fi, fo = cal["in"].get(s), outs.get(e)
        price = (fi["price"] if fi else None), (fo["price"] if fo else None)
        cands.append({"start": s, "end": e, "in": fi, "out": fo, "flights": sum(p for p in price if p) if all(price) else None,
                      "crowd": crowd(s, e)})
    ranked = sorted([c for c in cands if c["flights"]], key=lambda c: (c["flights"] * (1 + 0.15 * c["crowd"]["level"])))[:3]
    if not ranked:
        ranked = sorted(cands, key=lambda c: c["crowd"]["level"])[:3]
    mk = _near_hotels(MAKKAH, HARAM)
    md = _near_hotels(MADINAH, NABAWI) if nd else []

    def best_hotel(hotels, ci, co):
        def rate(h):
            try:
                r = P.xo_rates(h["id"], ci, co, per_room, 1)
            except P.SourceError:
                return None
            return {"id": h["id"], "name": h["name"], "km": h["km"], "rating": h["rating"], "night": r[0]["night"],
                    "site": r[0]["site"], "lat": h["lat"], "lng": h["lng"]} if r else None
        with ThreadPoolExecutor(8) as ex:
            found = [x for x in ex.map(rate, hotels) if x]
        return min(found, key=lambda x: x["night"]) if found else None

    def plan(c):
        s = c["start"]
        if first == "makkah":
            mk_in, mk_out, md_in, md_out = s, add_days(s, nm), add_days(s, nm), add_days(s, nm + nd)
        else:
            md_in, md_out, mk_in, mk_out = s, add_days(s, nd), add_days(s, nd), add_days(s, nd + nm)
        c["makkah"] = best_hotel(mk, mk_in, mk_out)
        c["madinah"] = best_hotel(md, md_in, md_out) if nd else None
        c["train"] = TRAIN_SAR if nd else 0
        c["in_airport"], c["out_airport"] = in_ap, out_ap
        return c
    with ThreadPoolExecutor(3) as ex:
        windows = list(ex.map(plan, ranked))
    return {"windows": windows, "nights": {"makkah": nm, "madinah": nd}, "rooms": rooms, "per_room": per_room,
            "domestic": domestic, "no_flights": no_tp, "crowd_days": {c["start"]: c["crowd"] for c in cands}}


def _month_days(month):
    y, m = map(int, month.split("-"))
    return [dt.date(y, m, d).isoformat() for d in range(1, calendar.monthrange(y, m)[1] + 1)]


def crowd(start, end):
    """Rough crowd level at the Haram for a stay: 0 light .. 3 very heavy (seasons are editable in the UI)."""
    seasons = store_get("seasons") or DEFAULT_SEASONS
    level, why = 0, []
    d = dt.date.fromisoformat(start)
    while d.isoformat() < end:
        k = d.isoformat()
        for s in seasons:
            if s["from"] <= k <= s["to"]:
                if s["kind"] == "ramadan":
                    last10 = k >= (dt.date.fromisoformat(s["to"]) - dt.timedelta(days=9)).isoformat()
                    lv = 3 if last10 else 2
                    level = max(level, lv)
                    why.append("العشر الأواخر" if last10 else "رمضان")
                elif s["kind"] == "hajj":
                    level = max(level, 3); why.append("موسم الحج")
                elif s["kind"] == "holiday":
                    level = max(level, 2); why.append(s["name"])
                elif s["kind"] == "high":
                    level = max(level, 1); why.append(s["name"])
        if d.weekday() in (3, 4):  # Thursday, Friday
            level = max(level, 1)
        d += dt.timedelta(days=1)
    return {"level": level, "why": sorted(set(why))}


DEFAULT_SEASONS = [
    {"name": "رمضان", "from": "2027-02-08", "to": "2027-03-09", "kind": "ramadan"},
    {"name": "عيد الفطر", "from": "2027-03-10", "to": "2027-03-16", "kind": "holiday"},
    {"name": "موسم الحج", "from": "2027-05-08", "to": "2027-05-21", "kind": "hajj"},
    {"name": "إجازة الصيف", "from": "2027-06-24", "to": "2027-08-28", "kind": "high"},
]


# ---------------------------------------------------------------- alerts + background
def api_notify_test(q, body):
    cfg = load_config()
    topic = (body or {}).get("topic") or cfg.get("ntfy_topic")
    P.ntfy_send(topic, "دروب", "تمام! التنبيهات واصلة لجوالك. بنعلمك إذا نزل سعر شي تراقبه.", tags=["camel", "star"])
    return {"ok": True}


AUTOSTART_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def autostart_status():
    if os.name != "nt":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_KEY) as k:
            winreg.QueryValueEx(k, "Duroob")
            return True
    except OSError:
        return False


def api_autostart(q, body):
    if os.name != "nt" or not FROZEN:
        raise P.SourceError("التشغيل مع ويندوز يشتغل في نسخة الويندوز بس.")
    import winreg
    on = bool((body or {}).get("on"))
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, "Duroob", 0, winreg.REG_SZ, f'"{sys.executable}" --background')
        else:
            try:
                winreg.DeleteValue(k, "Duroob")
            except OSError:
                pass
    return {"autostart": autostart_status()}


def alert_for(w, r):
    """Decide whether a watch result deserves a phone alert, and say why."""
    price, prev = r.get("price"), r.get("prev")
    if not price:
        return None
    if w.get("booked") and price < w["booked"] * 0.97:
        if not w.get("cancel_by") or dt.date.today().isoformat() <= w["cancel_by"]:
            return f"نزل عن سعر حجزك بـ {w['booked'] - price:,} ر.س. تقدر تلغي وتحجز من جديد."
    if w.get("kind") == "trip" and prev and price < prev * 0.97:
        return f"رحلتك نزلت {prev - price:,} ر.س، صارت {price:,} ر.س (طيران وفندق). هذا وقت الحجز."
    if w.get("target") and price <= w["target"]:
        return f"وصل للسعر اللي تبيه: {price:,} ر.س"
    if prev and price < prev * 0.97:
        return f"نزل من {prev:,} إلى {price:,} ر.س"
    return None


def background_loop():
    time.sleep(60)
    while True:
        cfg = load_config()
        last = cfg.get("last_bg_check", 0)
        if cfg.get("alerts_on") and cfg.get("ntfy_topic") and time.time() - last > 3 * 3600:
            try:
                api_watch_check({}, {})
            except Exception:  # never let the background checker die
                pass
            cfg = load_config()
            cfg["last_bg_check"] = int(time.time())
            save_config(cfg)
        try:
            check_reminders()
        except Exception:
            pass
        time.sleep(600)


def api_budget(q, body):
    """Whole trips (flight + hotel) to the cheapest destinations; the page adds spending and filters by budget."""
    cfg = load_config()
    o = q["origin"].upper()
    month = q["month"]
    nights = max(1, int(q.get("nights", 5)))
    adults = int(q.get("adults", 2))
    kids = ages(q.get("children"))
    per_room, rooms = room_query(adults, kids, int(q.get("rooms", 1)))
    by_iata = {}
    for c in CITIES.values():
        if c.get("iata") and c["id"] != "g293993" and c["iata"] not in by_iata:
            by_iata[c["iata"]] = c
    budget = float(q.get("budget") or 0)
    # «من مدينتي أو أقرب مطار كبير»: someone in Qassim may fly from Riyadh if it's cheaper.
    alt = budget_hub(o) if q.get("alt") == "1" else None
    origins = [o] + ([alt["code"]] if alt else [])

    def fares(frm):
        tickets, google = _anywhere(cfg, frm, month, False)
        # The free cache knows few far-away routes months ahead (Jeddah–Paris in February: nothing), so with a
        # budget also ask Google Travel Explore once (cached 12h) and keep the cheaper price for each place.
        if budget and not google and cfg.get("serp_key") and month <= months_ahead(6)[-1]:
            try:
                have = {t["destination"]: t for t in tickets}
                for t in P.serp_explore(cfg["serp_key"], frm, month, False):
                    if t["destination"] not in have or t["price"] < have[t["destination"]]["price"]:
                        have[t["destination"]] = t
                tickets = list(have.values())
            except P.SourceError:
                pass
        return [dict(t, origin=frm) for t in tickets]
    with ThreadPoolExecutor(len(origins)) as ex:
        merged = {}
        for tickets in ex.map(fares, origins):
            for t in tickets:
                d = t["destination"]
                if d not in origins and (d not in merged or t["price"] < merged[d]["price"]):
                    merged[d] = t
    tickets = list(merged.values())
    home_cc = (by_iata.get(o) or {}).get("country") or (AIRPORTS.get(o) or {}).get("cc") or "SA"
    cands = sorted((t for t in tickets if t["destination"] in by_iata and t["destination"] != o), key=lambda t: t["price"])
    if budget:
        # The point is "how far can my money take me": keep what fits, then the furthest-reaching first
        # (two cities a country at most, so it isn't all one place), plus a few close to home for comparison.
        heads = adults + 0.75 * len([a for a in kids if a >= 2])
        fit = [t for t in cands if t["price"] * heads <= budget * 0.6]
        seen, per_cc, wide = set(), {}, []
        for t in sorted(fit, key=lambda t: -t["price"]):
            cc = by_iata[t["destination"]]["country"]
            if t["destination"] in seen or per_cc.get(cc, 0) >= 2:
                continue
            seen.add(t["destination"]); per_cc[cc] = per_cc.get(cc, 0) + 1; wide.append(t)
        abroad = [t for t in wide if by_iata[t["destination"]]["country"] != home_cc]
        picks = abroad[:14] + [t for t in wide if by_iata[t["destination"]]["country"] == home_cc][:2]
        # and a couple just above the budget, to show what a little more would buy
        picks += [t for t in cands if t not in fit and by_iata[t["destination"]]["country"] != home_cc][:2]
    else:
        picks = cands[:10]

    def hotel_rate(h, dep, ret):
        try:
            r = P.xo_rates(h["id"], dep, ret, per_room, 1)
        except P.SourceError:
            return None
        return {"id": h["id"], "name": h["name"], "rating": h["rating"], "night": r[0]["night"], "site": r[0]["site"], "image": h.get("image")} if r else None

    def exact_flight(t, dep, ret):
        """The fare found is for that route's own dates; look for the exact trip (these dates, this many nights)."""
        if (t.get("departure_at") or "")[:10] == dep and (t.get("return_at") or "")[:10] == ret:
            return dict(t, exact=True)
        if not t.get("google") and cfg.get("tp_token"):
            try:
                same = P.tp_search(cfg["tp_token"], t["origin"], t["destination"], dep, ret, limit=10)
            except P.SourceError:
                same = []
            if same:
                return dict(min(same, key=lambda x: x["price"]), origin=t["origin"], exact=True)
        return dict(t, exact=False)

    def plan(t):
        c = by_iata[t["destination"]]
        dep = (t.get("departure_at") or "")[:10] or f"{month}-15"
        if dep <= dt.date.today().isoformat():
            dep = add_days(dt.date.today().isoformat(), 7)
        ret = add_days(dep, nights)
        try:
            hotels = P.xo_list(c["id"], limit=6, sort="popularity")[:4]
        except P.SourceError:
            hotels = []
        with ThreadPoolExecutor(len(hotels) + 1) as ex:  # the city's hotels and the exact flight at the same time
            fl_job = ex.submit(exact_flight, t, dep, ret)
            rates = [r for r in ex.map(lambda h: hotel_rate(h, dep, ret), hotels) if r]
            flight = fl_job.result()
        best = min(rates, key=lambda r: r["night"]) if rates else None
        flight["link"] = _marker(flight.get("link") or "", cfg)
        return {"city": c["id"], "flight": flight, "hotel": best, "depart": dep, "return": ret, "nights": nights, "rooms": rooms}
    with ThreadPoolExecutor(max(1, len(picks))) as ex:  # every city at once: ~10s instead of ~40s
        res = [x for x in ex.map(plan, picks) if x["hotel"]]
    return {"options": res, "origin": o, "alt": alt}


SA_HUBS = ("RUH", "JED", "DMM", "MED")


def budget_hub(code):
    """The nearest big Saudi airport to a small one (Qassim -> Riyadh), with the distance by road, roughly."""
    if code in SA_HUBS or (AIRPORTS.get(code) or {}).get("cc") != "SA":
        return None
    near = sorted((d, h) for h in SA_HUBS if (d := _km(code, h)) is not None)
    if not near or near[0][0] > 700:
        return None
    return {"code": near[0][1], "km": int(round(near[0][0] * 1.2 / 10) * 10)}


def api_nearby(q, body):
    return {"places": P.overpass_nearby(float(q["lat"]), float(q["lng"]), int(q.get("radius", 1500)))}


def api_history(q, body):
    return history(q["kind"], q["key"], q.get("day"))


def api_watch_check(q, body):
    cfg = load_config()
    if WEBSITE or (body and isinstance(body.get("watches"), list)):
        watches = (body or {}).get("watches") or []
        cfg["ntfy_topic"] = (body or {}).get("ntfy_topic") or ""
        cfg["alerts_on"] = bool(cfg["ntfy_topic"])
    else:
        watches = store_get("watches", []) or []
    out = []
    for w in watches:
        try:
            p = w.get("params") or {}
            price = None
            if w.get("kind") == "flight-month":
                ow, nn = p.get("one_way", "1") == "1", int(p["nights"]) if p.get("nights") else None
                days = P.tp_month_calendar(cfg.get("tp_token"), p["origin"], p["destination"], p["month"], ow, False, nn)
                # No free prices (Riyadh): Google's calendar, once a day to save the monthly searches.
                if not days and cfg.get("serp_key") and time.time() - (w.get("g_checked") or 0) >= 20 * 3600:
                    days = _google_month(cfg, p["origin"], p["destination"], p["month"], ow, nn, False)
                    w["g_checked"] = int(time.time())
                best = min(days.items(), key=lambda kv: kv[1]["price"]) if days else None
                price = best[1]["price"] if best else None
                w["best_day"] = best[0] if best else None
                key, day, kind = f"{p['origin']}-{p['destination']}-M", p["month"], "flight-month"
            elif w.get("kind") == "trip":
                key, day, kind = p.get("key") or w["id"], p["depart"], "trip"
                if p["depart"] <= dt.date.today().isoformat() or time.time() - (w.get("checked") or 0) < 20 * 3600:
                    out.append({"id": w["id"], "price": w.get("last"), "prev": w.get("last"), "skipped": True,
                                "dropped": False, "below_target": False, "below_booked": False, "history": history(kind, key, day)})
                    continue
                price = _trip_price(cfg, p)
            elif w.get("kind") == "flight":
                t = P.tp_search(cfg.get("tp_token"), p["origin"], p["destination"], p["depart"], p.get("return"),
                                p.get("direct") == "1", limit=30)
                price = min((x["price"] for x in t), default=None)
                key, day = f"{p['origin']}-{p['destination']}{'-RT' if p.get('return') else ''}", p["depart"]
                kind = "flight"
            elif p.get("token"):
                # Google Hotels watch: each check spends one of the ~250 monthly searches, so once a day is enough.
                key, day, kind = p["id"], p["checkin"], "hotel"
                if not cfg.get("serp_key") or time.time() - (w.get("checked") or 0) < 20 * 3600:
                    out.append({"id": w["id"], "price": w.get("last"), "prev": w.get("last"), "skipped": True,
                                "dropped": False, "below_target": False, "below_booked": False, "history": history(kind, key, day)})
                    continue
                r = P.serp_hotel_detail(cfg["serp_key"], p["token"], p.get("query", ""), p["checkin"], p["checkout"],
                                        int(p.get("adults", 2)), ages(p.get("children")))
                price = r[0]["night"] if r else None
            else:
                r = P.xo_rates(p["id"], p["checkin"], p["checkout"], int(p.get("per_room", 2)), 1)
                price = r[0]["night"] if r else None
                key, day, kind = p["id"], p["checkin"], "hotel"
            if price:
                record(kind, key, day, price)
            prev = w.get("last")
            w["last"] = price or prev
            w["checked"] = int(time.time())
            h = history(kind, key, day)
            r = {"id": w["id"], "price": price, "prev": prev, "dropped": bool(price and prev and price < prev),
                 "below_target": bool(price and w.get("target") and price <= w["target"]),
                 "below_booked": bool(price and w.get("booked") and price < w["booked"] * 0.97), "history": h}
            why = alert_for(w, r)
            r["alert"] = why
            if why and cfg.get("alerts_on") and cfg.get("ntfy_topic") and w.get("notified") != price:
                try:
                    P.ntfy_send(cfg["ntfy_topic"], "دروب · " + str(w.get("label", ""))[:80], why, tags=["chart_with_downwards_trend"])
                    w["notified"] = price
                except P.SourceError:
                    pass
            out.append(r)
        except (P.SourceError, KeyError, ValueError) as e:
            out.append({"id": w.get("id"), "error": str(e)})
    if not WEBSITE and not (body and isinstance(body.get("watches"), list)):
        store_put("watches", watches)
    return {"results": out, "watches": watches}


def check_reminders():
    """Send trip reminders (passport, visa, check-in...) to the phone on their day."""
    cfg = load_config()
    if not (cfg.get("alerts_on") and cfg.get("ntfy_topic")):
        return
    trips = store_get("trips", []) or []
    today = dt.date.today().isoformat()
    changed = False
    for t in trips:
        for r in t.get("reminders") or []:
            if r.get("date") and r["date"] <= today and not r.get("sent") and not r.get("done"):
                try:
                    P.ntfy_send(cfg["ntfy_topic"], "دروب · " + str(t.get("name", ""))[:60], r.get("text", ""), tags=["bell"])
                    r["sent"] = True
                    changed = True
                except P.SourceError:
                    return
    if changed:
        store_put("trips", trips)


# ---------------------------------------------------------------- ready trip ("one sentence, one trip")
def _geo_km(lat1, lng1, lat2, lng2):
    import math
    r = math.pi / 180
    x = math.sin((lat2 - lat1) * r / 2) ** 2 + math.cos(lat1 * r) * math.cos(lat2 * r) * math.sin((lng2 - lng1) * r / 2) ** 2
    return 12742 * math.asin(math.sqrt(x))


def _flight_score(t, style):
    stops = t.get("transfers") or 0
    mins = t.get("duration") or t.get("duration_to") or 0
    if style == "cheap":
        return t["price"]
    long_ = max(0, mins - 240) / 600
    if style == "comfort":
        return t["price"] * (1 + 0.6 * stops + long_)
    return t["price"] * (1 + 0.15 * stops + 0.5 * long_)


def _hotel_pool(hotels, style, lm):
    for h in hotels:
        h["km"] = round(_geo_km(lm["lat"], lm["lng"], h["lat"], h["lng"]), 1) if lm and h.get("lat") is not None else None
    pool = [h for h in hotels if h.get("night")]

    def good(h, rating, reviews, km=None):
        return ((h.get("rating") or 0) >= rating and (h.get("reviews") or 0) >= reviews
                and (km is None or h["km"] is None or h["km"] <= km))
    not_hostel = lambda h: not re.search(r"hostel|capsule", h.get("name") or "", re.I)  # dorm-bed prices mislead for a group
    if style == "cheap":
        cand = [h for h in pool if good(h, 3.8, 50, 8) and not_hostel(h)] or [h for h in pool if good(h, 3.8, 50, 8)] or pool
        key = lambda h: h["night"]
    elif style == "comfort":
        cand = ([h for h in pool if good(h, 4.4, 200, 4) and (h.get("stars") or 4) >= 4]
                or [h for h in pool if good(h, 4.2, 100, 6)] or pool)
        key = lambda h: -(h.get("rating") or 0) * 1000 + h["night"] / 10
    else:
        hotel_like = lambda h: (h.get("stars") or 0) >= 3 and not re.search(r"hostel|guest ?house|capsule", h.get("name") or "", re.I)
        cand = ([h for h in pool if good(h, 4.1, 150, 5) and hotel_like(h)] or [h for h in pool if good(h, 4.1, 150, 5)]
                or [h for h in pool if good(h, 3.9, 50)] or pool)
        key = lambda h: h["night"] / max(2.5, h.get("rating") or 3.5) ** 2.2 * (1 + 0.04 * (h["km"] or 0))
    return sorted(cand, key=key)


def _trip_price(cfg, p):
    """Today's price of a watched trip: the cheapest flight on its dates (for everyone) plus its hotel."""
    adults, kids = int(p.get("adults") or 1), ages(p.get("children"))
    infants = len([a for a in kids if a < 2])
    children = len(kids) - infants
    fr = api_flights_search({"origin": p["origin"], "destination": p["destination"], "depart": p["depart"], "return": p["return"],
                             "adults": adults, "children": children, "infants": infants, "direct": p.get("direct") or ""}, None)
    tickets = fr.get("tickets") or []
    if not tickets:
        return None
    t = min(tickets, key=lambda x: x["price"])
    flight = t["price"] if t.get("total_price") else round(t["price"] * (adults + 0.75 * children + 0.1 * infants))
    n = nights_between(p["depart"], p["return"])
    hotel = None
    if p.get("token") and cfg.get("serp_key"):
        r = P.serp_hotel_detail(cfg["serp_key"], p["token"], p.get("query", ""), p["depart"], p["return"], adults, kids)
        hotel = r[0]["night"] * n if r else None
    elif p.get("hotel_id"):
        r = P.xo_rates(p["hotel_id"], p["depart"], p["return"], int(p.get("per_room") or 2), 1)
        hotel = r[0]["night"] * n * int(p.get("rooms") or 1) if r else None
    return flight + hotel if hotel else None


def api_ready(q, body):
    """One sentence in, one complete trip out: flight, hotel, getting from the airport, and the total."""
    cfg = load_config()
    o = q["origin"].upper()
    style = q.get("style") if q.get("style") in ("cheap", "comfort") else "best"
    nights = max(1, min(30, int(q.get("nights") or 5)))
    adults = max(1, int(q.get("adults") or 1))
    kids = ages(q.get("children"))
    month = q.get("month") or (q.get("depart") or "")[:7] or months_ahead(2)[1]
    direct = q.get("direct") == "1"  # «طيران مباشر بس»
    near = q.get("near") == "1"      # «أبي فندق قريب»: within walking reach of the city's main landmark
    alt = budget_hub(o) if q.get("alt") == "1" else None  # from Qassim, also look at Riyadh's flights
    origins = [o] + ([alt["code"]] if alt else [])
    note = []

    def each_origin(fn):  # run fn(origin) for home and the nearby big airport at the same time
        with ThreadPoolExecutor(len(origins)) as ex:
            return list(zip(origins, ex.map(fn, origins)))

    # 1. destination: the one asked for, or the best value from home that month
    c = CITIES.get(q.get("city") or "")
    auto = False
    if not c:
        by_iata = {}
        for x in CITIES.values():
            if x.get("iata") and x["country"] != "SA" and x["iata"] not in by_iata:
                by_iata[x["iata"]] = x
        best_fare = {}
        for frm, (found, _) in each_origin(lambda frm: _anywhere(cfg, frm, month, False)):
            for t in found:
                if t["destination"] not in best_fare or t["price"] < best_fare[t["destination"]]["price"]:
                    best_fare[t["destination"]] = t
        tickets = sorted(best_fare.values(), key=lambda t: t["price"])
        picks = [t for t in tickets if t["destination"] in by_iata]
        budget = float(q.get("budget") or 0)
        if budget:
            per_head = budget / (adults + 0.75 * len(kids))
            fit = [t for t in picks if t["price"] <= per_head * 0.45]
            picks = fit or picks
        if not picks:
            return {"error": "no_dest"}
        c, auto = by_iata[picks[0]["destination"]], True
    d = c["iata"]

    # 2. dates: the day asked for, or the cheapest day that month
    dep = q.get("depart") if re.fullmatch(r"\d{4}-\d{2}-\d{2}", q.get("depart") or "") else None
    if dep and dep <= dt.date.today().isoformat():
        dep = None
    cal_ticket = None
    if not dep:
        def cal_from(frm):
            try:
                return _cal(cfg, frm, d, month, False, nights, direct)
            except P.SourceError:
                return {}
        soon = (dt.date.today() + dt.timedelta(days=3)).isoformat()
        days = {}
        for frm, found in each_origin(cal_from):
            for k, v in found.items():
                if k >= soon and (k not in days or v["price"] < days[k]["price"]):
                    days[k] = dict(v, **{"from": frm})
        if days:
            dep, cal_ticket = min(days.items(), key=lambda kv: kv[1]["price"])
        else:
            dep = max(f"{month}-10", (dt.date.today() + dt.timedelta(days=14)).isoformat())
            note.append("no_calendar")
    ret = add_days(dep, nights)

    # 3. flight and hotel at the same time
    infants = len([a for a in kids if a < 2])
    children = len(kids) - infants

    def find_hotels():
        lm = (c.get("landmarks") or [None])[0]
        hotels, google, rooms = [], False, 1
        if cfg.get("serp_key") and cfg.get("use_serp_hotels", True):
            try:
                hotels, google = P.serp_hotels(cfg["serp_key"], f"hotels in {c['en']}", dep, ret, adults, kids), True
            except P.SourceError:
                hotels = []
        if not hotels:
            per_room, rooms = room_query(adults, kids, 1)
            try:
                hotels, google = P.xo_search(c["id"], dep, ret, per_room, rooms), False
                for h in hotels:
                    h["per_room"] = per_room
            except P.SourceError:
                hotels = []
        pool = _hotel_pool(hotels, style, lm)
        if near:
            placed = [h for h in pool if h.get("km") is not None]
            pool = [h for h in placed if h["km"] <= 2] or sorted(placed, key=lambda h: h["km"])[:5] or pool
        if not pool:
            return None
        pick = pool[0]
        if google and pick.get("token"):  # Google's list shows "from" prices: get the real one for this group
            for h in pool[:2]:
                try:
                    rates = P.serp_hotel_detail(cfg["serp_key"], h["token"], f"{h['name']} {c['en']}", dep, ret, adults, kids)
                except P.SourceError:
                    rates = []
                if rates:
                    h["list_night"], h["night"], h["site"], h["link"], h["checked"] = h["night"], rates[0]["night"], rates[0]["site"], rates[0].get("link"), True
                    h["rates"] = rates[:4]
                    pick = h
                    break
        pick["group_price"] = google  # Google prices cover everyone; the free source prices one room
        pick["rooms"] = 1 if google else rooms
        pick["lm"] = lm
        return pick

    def flights_from(frm):
        try:
            fr = api_flights_search({"origin": frm, "destination": d, "depart": dep, "return": ret, "adults": adults,
                                     "children": children, "infants": infants, "direct": "1" if direct else ""}, None)
            return [dict(t, **{"from": frm}) for t in fr.get("tickets") or []]
        except P.SourceError:
            return []
    with ThreadPoolExecutor(1) as ex:
        hotel_job = ex.submit(find_hotels)
        tickets = [t for _, found in each_origin(flights_from) for t in found]
        if direct:
            tickets = [t for t in tickets if not t.get("transfers")]
            if cal_ticket and cal_ticket.get("transfers"):
                cal_ticket = None
        hotel = hotel_job.result()
    # Compare fares for the whole group: Google's are already for everyone, the free cache's are per person.
    group = lambda t: t["price"] if t.get("total_price") else round(t["price"] * (adults + 0.75 * children + 0.1 * infants))
    score = lambda t: _flight_score(dict(t, price=group(t)), style)
    flight = min(tickets, key=score) if tickets else cal_ticket
    if flight is cal_ticket and flight:
        note.append("flight_estimate")
    # When the trip leaves from the nearby big airport, say what flying from home would have cost (same dates, everyone).
    home_price = None
    if alt and flight and flight.get("from") == alt["code"]:
        home = [t for t in tickets if t.get("from") == o]
        home_price = group(min(home, key=score)) if home else None

    # 4. from the airport to the hotel
    arrival = None
    ap_code = (flight or {}).get("destination_airport") or P.g_code(d)
    ap = AIRPORT_GEO.get(ap_code) or AIRPORT_GEO.get(P.g_code(d))
    if ap and hotel and hotel.get("lat") is not None:
        ap = {"lat": ap[0], "lng": ap[1]}
        km = _geo_km(ap["lat"], ap["lng"], hotel["lat"], hotel["lng"]) * 1.25
        arrival = {"airport": ap_code, "km": round(km), "minutes": int(round((km / 50 * 60 + 10) / 5) * 5),
                   "maps": "https://www.google.com/maps/dir/?api=1&origin=" + urllib.parse.quote(f"{ap['lat']},{ap['lng']}")
                           + "&destination=" + urllib.parse.quote(f"{hotel['lat']},{hotel['lng']}") + "&travelmode=driving"}
    return {"city": {k: c.get(k) for k in ("id", "ar", "en", "iata", "country", "lat", "lng")}, "auto_city": auto,
            "origin": o, "from": (flight or {}).get("from") or o, "alt": alt, "home_price": home_price,
            "depart": dep, "return": ret, "nights": nights, "style": style,
            "flight": flight, "hotel": hotel, "arrival": arrival, "note": note}


def api_serp_usage(q, body):
    cfg = load_config()
    if not cfg.get("serp_key"):
        return {"has": False}
    return dict(P.serp_account(cfg["serp_key"]), has=True)


# ---------------------------------------------------------------- usage counter (anonymous)
# Counts people (a random id each browser makes, hashed again here) and a few clicks. No names, IPs or trips.
# Desktop: saved in DATA/stats.json. Website: Render's free disk is wiped on restart, so with STATS_TOKEN
# (a GitHub token that can only touch gists) the counts live in one secret gist; without it they're temporary.
STATS_EVENTS = ("ready", "book", "watch", "tweak", "compare")
STATS_FILE = os.path.join(DATA, "stats.json")
STATS_TOKEN = os.environ.get("STATS_TOKEN", "").strip()
OWNER_KEY = os.environ.get("OWNER_KEY", "").strip()
GH_API = os.environ.get("STATS_API", "https://api.github.com").rstrip("/")
GIST_FILE = "duroob-stats.json"
UID_RE = re.compile(r"^[a-z0-9]{8,32}$")
_stats_lock = threading.Lock()
_stats = {"since": dt.date.today().isoformat(), "users": {}, "totals": {}, "days": {}}
_stats_st = {"loaded": False, "dirty": False, "gist": None, "error": ""}


def _stats_merge(src):
    """Add saved counts into the live ones (hits that came in before loading finished are kept)."""
    with _stats_lock:
        _stats["since"] = min(_stats["since"], src.get("since") or _stats["since"])
        for h, (a, b) in (src.get("users") or {}).items():
            cur = _stats["users"].get(h)
            _stats["users"][h] = [min(a, cur[0]), max(b, cur[1])] if cur else [a, b]
        for k, n in (src.get("totals") or {}).items():
            _stats["totals"][k] = _stats["totals"].get(k, 0) + int(n)
        for d, ev in (src.get("days") or {}).items():
            day = _stats["days"].setdefault(d, {})
            for k, n in ev.items():
                day[k] = day.get(k, 0) + int(n)


def _gh(method, path, data=None, raw=False):
    req = urllib.request.Request(
        path if path.startswith("http") else GH_API + path, method=method,
        data=None if data is None else json.dumps(data).encode("utf-8"),
        headers={"Authorization": "Bearer " + STATS_TOKEN, "Accept": "application/vnd.github+json",
                 "User-Agent": "duroob", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        body = r.read()
    return body.decode("utf-8") if raw else json.loads(body or b"null")


def stats_load():
    if not STATS_TOKEN:
        try:
            with open(STATS_FILE, encoding="utf-8") as f:
                _stats_merge(json.load(f))
        except (OSError, ValueError):
            pass
        _stats_st["loaded"] = True
        return
    while not _stats_st["loaded"]:
        try:
            gist = next((g for g in _gh("GET", "/gists?per_page=100") if GIST_FILE in (g.get("files") or {})), None)
            if gist:
                f = _gh("GET", "/gists/" + gist["id"])["files"][GIST_FILE]
                text = _gh("GET", f["raw_url"], raw=True) if f.get("truncated") else f["content"]
                _stats_merge(json.loads(text or "{}"))
            else:
                gist = _gh("POST", "/gists", {"description": "Duroob usage counter (anonymous)", "public": False,
                                              "files": {GIST_FILE: {"content": "{}"}}})
                _stats_st["dirty"] = True
            _stats_st.update(gist=gist["id"], loaded=True, error="")
        except Exception as e:  # GitHub down or bad token: keep counting in memory, try again
            _stats_st["error"] = str(e)[:200]
            time.sleep(60)


def stats_save():
    if not (_stats_st["loaded"] and _stats_st["dirty"]):
        return
    with _stats_lock:
        _stats_st["dirty"] = False
        cut = (dt.date.today() - dt.timedelta(days=400)).isoformat()
        _stats["days"] = {d: v for d, v in _stats["days"].items() if d >= cut}
        text = json.dumps(_stats, ensure_ascii=False, separators=(",", ":"))
    try:
        if STATS_TOKEN:
            _gh("PATCH", "/gists/" + _stats_st["gist"], {"files": {GIST_FILE: {"content": text}}})
        else:
            with open(STATS_FILE + ".tmp", "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(STATS_FILE + ".tmp", STATS_FILE)
        _stats_st["error"] = ""
    except Exception as e:
        _stats_st.update(dirty=True, error=str(e)[:200])


def stats_loop():
    stats_load()
    while True:
        time.sleep(120)
        stats_save()


def api_stats_hit(q, body):
    e, u = str((body or {}).get("e") or ""), str((body or {}).get("u") or "")
    if (e != "open" and e not in STATS_EVENTS) or not UID_RE.match(u):
        raise ValueError("event")
    h = hashlib.sha256(("duroob:" + u).encode()).hexdigest()[:16]
    d = dt.date.today().isoformat()
    with _stats_lock:
        cur = _stats["users"].get(h)
        if cur:
            cur[1] = d
        elif len(_stats["users"]) < 50000:
            _stats["users"][h] = [d, d]
        if e != "open":
            _stats["totals"][e] = _stats["totals"].get(e, 0) + 1
            day = _stats["days"].setdefault(d, {})
            day[e] = day.get(e, 0) + 1
        _stats_st["dirty"] = True
    return {"ok": True}


def api_stats(q, body):
    week = (dt.date.today() - dt.timedelta(days=6)).isoformat()
    with _stats_lock:
        users = list(_stats["users"].values())
        res = {"since": _stats["since"], "users": len(users),
               "users_new_7": sum(1 for a, _ in users if a >= week), "users_active_7": sum(1 for _, b in users if b >= week)}
        for e in STATS_EVENTS:
            res[e] = _stats["totals"].get(e, 0)
            res[e + "_7"] = sum(v.get(e, 0) for d, v in _stats["days"].items() if d >= week)
    res["store"] = "gist" if STATS_TOKEN else "temp" if WEBSITE else "local"
    res["ok"] = _stats_st["loaded"] and not _stats_st["error"]
    return res


ROUTES = {
    "serp/usage": api_serp_usage,
    "stats/hit": api_stats_hit,
    "stats": api_stats,
    "ready": api_ready,
    "settings": api_settings,
    "places": api_places,
    "fx": api_fx,
    "flights/search": api_flights_search,
    "flights/calendar": api_flights_calendar,
    "flights/anywhere": api_flights_anywhere,
    "hotels/search": api_hotels_search,
    "hotels/rates": api_hotels_rates,
    "hotels/calendar": api_hotels_calendar,
    "trip": api_trip,
    "history": api_history,
    "watch/check": api_watch_check,
    "flights/smart": api_flights_smart,
    "flights/matrix": api_flights_matrix,
    "multicity": api_multicity,
    "umrah": api_umrah,
    "notify/test": api_notify_test,
    "autostart": api_autostart,
    "budget": api_budget,
    "nearby": api_nearby,
}
WEB_BLOCKED = {"autostart"}
_hits: dict[str, list[float]] = {}


# ---------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    server_version = "Duroob/1.0"

    def log_message(self, fmt, *args):
        if not FROZEN:
            sys.stderr.write("%s\n" % (fmt % args))

    def _send(self, code, payload, ctype="application/json; charset=utf-8"):
        data = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _host_ok(self):
        if WEBSITE:
            return True
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost")

    def _rate_ok(self):
        if not WEBSITE:
            return True
        ip = (self.headers.get("X-Forwarded-For") or self.client_address[0]).split(",")[0].strip()
        now = time.time()
        hits = [t for t in _hits.get(ip, []) if now - t < 60]
        hits.append(now)
        _hits[ip] = hits
        return len(hits) <= 90

    def do_GET(self):
        self.handle_any(None)

    def do_POST(self):
        self.handle_any(self._body())

    def do_PUT(self):
        self.handle_any(self._body())

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 5_000_000:
            return {}
        raw = self.rfile.read(n) if n else b"{}"
        try:
            return json.loads(raw.decode("utf-8") or "{}")
        except ValueError:
            return {}

    def handle_any(self, body):
        global _last_ping
        if not self._host_ok():
            return self._send(403, {"error": "forbidden"})
        url = urllib.parse.urlparse(self.path)
        path = url.path
        if path.startswith("/api/"):
            if body is not None and self.headers.get("X-Duroob") != "1":
                return self._send(403, {"error": "forbidden"})
            _last_ping = time.time()
            if WEBSITE:
                hk = {"tp_token": self.headers.get("X-TP-Token", ""), "serp_key": self.headers.get("X-Serp-Key", "")}
                _req.keys = {k: v.strip() for k, v in hk.items() if KEY_RE.match(v.strip())}
            name = path[5:].strip("/")
            q = {k: v[-1] for k, v in urllib.parse.parse_qs(url.query).items()}
            if name == "ping":
                return self._send(200, {"app": "duroob", "web": WEBSITE})
            if not self._rate_ok():
                return self._send(429, {"error": "طلبات كثيرة، انتظر دقيقة وجرب.", "code": "rate"})
            if WEBSITE and (name.startswith("store/") or name in WEB_BLOCKED):
                return self._send(404, {"error": "not available on the website"})
            if WEBSITE and name == "stats" and not (OWNER_KEY and hmac.compare_digest(
                    self.headers.get("X-Owner-Key", "").strip().encode(), OWNER_KEY.encode())):
                return self._send(403, {"error": "owner only", "code": "owner"})
            if name.startswith("store/"):
                sname = name[6:]
                if sname not in STORE_NAMES:
                    return self._send(404, {"error": "unknown store"})
                if body is not None:
                    store_put(sname, body.get("value"))
                return self._send(200, {"value": store_get(sname)})
            fn = ROUTES.get(name)
            if not fn:
                return self._send(404, {"error": "not found"})
            try:
                return self._send(200, fn(q, body))
            except P.SourceError as e:
                msg = str(e)
                code = "no_tp" if msg == "NO_TP_TOKEN" else "no_serp" if msg == "NO_SERP_KEY" else "source"
                return self._send(502, {"error": msg, "code": code})
            except (KeyError, ValueError) as e:
                return self._send(400, {"error": f"طلب ناقص: {e}", "code": "bad_request"})
        # static files
        rel = "index.html" if path in ("/", "") else path.lstrip("/")
        full = os.path.normpath(os.path.join(WEB, rel))
        if not full.startswith(os.path.normpath(WEB)) or not os.path.isfile(full):
            return self._send(404, b"not found", "text/plain")
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        with open(full, "rb") as f:
            self._send(200, f.read(), ctype)


def already_running(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1) as s:
            s.sendall(b"GET /api/ping HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n")
            return b"duroob" in s.recv(2048)
    except OSError:
        return False


def open_window(url):
    if os.name == "nt":
        for exe in (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
            if os.path.exists(exe):
                profile = os.path.join(DATA, "window")
                subprocess.Popen([exe, f"--app={url}", f"--user-data-dir={profile}",
                                  "--window-size=1320,860", "--no-first-run"])
                return
    webbrowser.open(url)


def watchdog():
    # Exit after the window has been closed for a while (only for the packaged app).
    while True:
        time.sleep(15)
        if time.time() - _last_ping > 120:
            cfg = load_config()
            if cfg.get("alerts_on") and autostart_status():
                continue  # keep watching prices in the background
            stats_save()
            os._exit(0)


def main_web():
    port = int(os.environ.get("PORT", 10000))
    srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    srv.daemon_threads = True
    threading.Thread(target=stats_loop, daemon=True).start()

    def bye(*_):  # Render stops a sleeping/redeployed service with SIGTERM: save the counter first
        stats_save()
        os._exit(0)
    signal.signal(signal.SIGTERM, bye)
    print(f"Duroob website on port {port}", flush=True)
    srv.serve_forever()


def main():
    if WEBSITE:
        return main_web()
    first = int(os.environ.get("DUROOB_PORT", PORT))
    srv = None
    for port in range(first, first + 10):
        url = f"http://127.0.0.1:{port}/"
        if already_running(port):
            if not BACKGROUND:
                open_window(url)
            return
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue  # port taken by another program
    if srv is None:
        sys.exit("No free port for Duroob")
    srv.daemon_threads = True
    if "--no-window" not in sys.argv and not BACKGROUND:
        threading.Timer(0.6, open_window, [url]).start()
    if FROZEN and not BACKGROUND:
        threading.Thread(target=watchdog, daemon=True).start()
    threading.Thread(target=background_loop, daemon=True).start()
    threading.Thread(target=stats_loop, daemon=True).start()
    print(f"Duroob running at {url}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    stats_save()


if __name__ == "__main__":
    main()
