"""Telegram ichida ochiladigan boshqaruv paneli: ma'lumot yig'ish va kirishni tekshirish.

Sahifaning o'zida (dashboard.html) hech qanday ma'lumot yo'q. Ma'lumot faqat egasiga beriladi:
Telegram ichida Telegram imzosi bilan, brauzer va o'rnatilgan ilovada esa egasi qo'ygan parol bilan.
"""
import hashlib
import hmac
import json
import logging
import os
import secrets
import statistics
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

from app import CLOSED, REASONS, STAGES

log = logging.getLogger("lid")
PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dashboard.html")
PERIODS = {"today": (1, 0), "yesterday": (1, 1), "7": (7, 0), "30": (30, 0), "180": (180, 0)}
BAD_REASONS = ("mistake", "wrong", "silent")
# voronka: lid qaysi pog'onagacha yetgani (keyingisiga yetgan oldingilaridan ham o'tgan hisoblanadi)
RANK = {"contacted": 1, "sent": 2, "thinking": 2, "remind": 2, "willcome": 3, "came": 4, "deposit": 5, "sold": 6}
FUNNEL = ((0, "Lid tushdi"), (1, "Bog'lanildi"), (2, "Ma'lumot berildi"), (3, "Ofisga keladi"),
          (4, "Ofisga keldi"), (5, "Zaklad"), (6, "Sotildi"))
CACHE_SECONDS = 1800  # Meta so'rov chegarasiga urilmaslik uchun
SESSION_SECONDS = 365 * 86400
TRIES, LOCK_SECONDS, MIN_PASSWORD = 8, 600, 8
ICONS = ("icon-180.png", "icon-192.png", "icon-512.png")
MANIFEST = dict(name="Umra Ads OS", short_name="Umra Ads", start_url="/dashboard", scope="/", display="standalone",
                background_color="#0b1018", theme_color="#0b1018",
                icons=[dict(src=f"/icon-{n}.png?v=2", sizes=f"{n}x{n}", type="image/png") for n in (192, 512)])
_cache, _locks, _guard = {}, {}, threading.Lock()


def check_init_data(init_data, token, owner_id, now=None, max_age=86400):
    """Telegram Mini App imzosi: faqat egasiga True."""
    try:
        pairs = dict(urllib.parse.parse_qsl(init_data, strict_parsing=True))
        given = pairs.pop("hash")
        check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
        secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
        sign = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sign.encode(), given.encode()):
            return False
        if (now or time.time()) - int(pairs["auth_date"]) > max_age:
            return False
        return int(json.loads(pairs["user"])["id"]) == owner_id
    except (ValueError, KeyError, TypeError):
        return False


# ---------- brauzer va ilovadan kirish ----------
def password_hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 200_000).hex()


def set_password(app, password):
    if len(password) < MIN_PASSWORD:
        return False
    salt = secrets.token_hex(16)
    app.kv("dash_password", f"{salt}:{password_hash(password, salt)}")
    logout_all(app)  # yangi parol: eski kirishlar bekor
    app.kv("dash_fails", "0:0")
    return True


def sign_session(app, expires, epoch):
    key = hmac.new(app.cfg.tg_token.encode(), b"dashboard-session", hashlib.sha256).digest()
    return hmac.new(key, f"{expires}.{epoch}".encode(), hashlib.sha256).hexdigest()


def sign_in(app, password):
    """(http holat, javob). Ketma-ket xato urinishlar vaqtincha to'xtatiladi."""
    with _guard:
        salt, _, good = (app.kv("dash_password") or "").partition(":")
        if not good:
            return 409, {"error": "nopassword"}
        fails, since = (int(x) for x in (app.kv("dash_fails") or "0:0").split(":"))
        now = int(time.time())
        if now - since > LOCK_SECONDS:
            fails, since = 0, now
        if fails >= TRIES:
            return 429, {"error": "locked"}
        if not hmac.compare_digest(password_hash(str(password).strip(), salt), good):
            app.kv("dash_fails", f"{fails + 1}:{since}")
            return 403, {"error": "auth"}
        app.kv("dash_fails", "0:0")
    expires, epoch = int(time.time()) + SESSION_SECONDS, app.kv("dash_epoch") or "0"
    return 200, {"token": f"{expires}.{epoch}.{sign_session(app, expires, epoch)}"}


def check_session(app, header):
    try:
        expires, epoch, sign = header.removeprefix("Bearer ").split(".")
        good = sign_session(app, int(expires), epoch)
        return (hmac.compare_digest(sign.encode(), good.encode()) and time.time() < int(expires)
                and epoch == (app.kv("dash_epoch") or "0"))
    except ValueError:
        return False


def logout_all(app):
    app.kv("dash_epoch", int(app.kv("dash_epoch") or 0) + 1)


def period(app, key):
    days, back = PERIODS.get(key, PERIODS["7"])
    until = app.local().date() - timedelta(days=back)
    return until - timedelta(days=days - 1), until


def stamp(app, day):
    return datetime(day.year, day.month, day.day, tzinfo=app.cfg.tz).timestamp()


def div(a, b, scale=1):
    return round(a / b * scale, 4) if b else None


# ---------- Meta ----------
def action(row, field, kind=None):
    for a in row.get(field) or []:
        if kind is None or a.get("action_type") == kind:
            return float(a.get("value") or 0)
    return 0.0


def metrics(row):
    spend, shows = float(row.get("spend") or 0), int(row.get("impressions") or 0)
    reach, clicks = int(row.get("reach") or 0), int(row.get("inline_link_clicks") or 0)
    all_clicks, leads = int(row.get("clicks") or 0), int(action(row, "actions", "lead"))
    views = int(action(row, "actions", "video_view"))
    return dict(spend=round(spend, 2), impressions=shows, reach=reach, frequency=div(shows, reach),
                clicks=all_clicks, link_clicks=clicks, ctr=div(all_clicks, shows, 100),
                link_ctr=div(clicks, shows, 100), cpm=div(spend, shows, 1000), cpc=div(spend, clicks),
                leads=leads, cpl=div(spend, leads), click_to_lead=div(leads, clicks, 100),
                views3=views, hook=div(views, shows, 100))


def meta_data(app, since, until):
    """Meta hisobotlari. Bir qismi ishlamasa, qolgani baribir ko'rsatiladi."""
    api = app.ads.api
    out, errors = {}, []
    base = "spend,impressions,reach,clicks,inline_link_clicks,actions"
    span = {"since": str(since), "until": str(until)}
    length = (until - since).days + 1
    before = {"since": str(since - timedelta(days=length)), "until": str(since - timedelta(days=1))}

    def rows(**params):
        params.setdefault("time_range", span)
        params.setdefault("fields", base)
        return list(api.pages(f"{api.account}/insights", limit="500", **params))

    def part(name, fn, empty):
        try:
            out[name] = fn()
        except Exception as e:
            log.warning("dashboard %s: %s", name, str(e)[:200])
            errors.append(name)
            out[name] = empty

    def split(keys, **params):
        return [dict({k: r.get(k, "") for k in keys}, **metrics(r)) for r in rows(**params)]

    def ads():
        info = {a["id"]: a for a in api.pages(f"{api.account}/ads", limit="200",
                                              fields="name,effective_status,creative{thumbnail_url}")}
        fields = base + ",ad_id,ad_name,video_p25_watched_actions,video_p50_watched_actions," \
                        "video_p75_watched_actions,video_p100_watched_actions," \
                        "video_thruplay_watched_actions,video_avg_time_watched_actions"
        result = []
        for r in rows(level="ad", fields=fields):
            m, a = metrics(r), info.get(r.get("ad_id"), {})
            for key, field in (("p25", "video_p25_watched_actions"), ("p50", "video_p50_watched_actions"),
                               ("p75", "video_p75_watched_actions"), ("p100", "video_p100_watched_actions"),
                               ("thruplay", "video_thruplay_watched_actions"),
                               ("watch_seconds", "video_avg_time_watched_actions")):
                m[key] = action(r, field)
            m.update(id=r.get("ad_id"), name=r.get("ad_name"), status=a.get("effective_status", ""),
                     thumb=(a.get("creative") or {}).get("thumbnail_url", ""), hold=div(m["thruplay"], m["views3"], 100))
            result.append(m)
        return result

    def campaigns():
        return [dict(name=c.get("name"), status=c.get("effective_status"),
                     daily_budget=int(c.get("daily_budget") or 0) / 100)
                for c in api.pages(f"{api.account}/campaigns", limit="100",
                                   fields="name,effective_status,daily_budget")]

    def today_spend():
        day = str(app.local().date())
        found = rows(fields="spend", time_range={"since": day, "until": day})
        return float(found[0]["spend"]) if found else 0.0

    jobs = [
        ("total", lambda: metrics((rows() or [{}])[0]), metrics({})),
        ("previous", lambda: metrics((rows(time_range=before) or [{}])[0]), metrics({})),
        ("daily", lambda: split(["date_start"], time_increment="1"), []),
        ("ads", ads, []),
        ("age_gender", lambda: split(["age", "gender"], breakdowns="age,gender"), []),
        ("region", lambda: split(["region"], breakdowns="region"), []),
        ("placement", lambda: split(["publisher_platform", "platform_position"],
                                    breakdowns="publisher_platform,platform_position"), []),
        ("device", lambda: split(["impression_device"], breakdowns="impression_device"), []),
        ("hourly", lambda: split(["hourly_stats_aggregated_by_advertiser_time_zone"],
                                 breakdowns="hourly_stats_aggregated_by_advertiser_time_zone"), []),
        ("campaigns", campaigns, []),
        ("today_spend", today_spend, 0.0),
        ("ad_daily", lambda: [dict(id=r.get("ad_id"), date=r.get("date_start"), spend=float(r.get("spend") or 0),
                                   leads=int(action(r, "actions", "lead")))
                              for r in rows(level="ad", fields="ad_id,spend,actions", time_increment="1")], []),
    ]
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(lambda job: part(*job), jobs))
    out["errors"] = errors
    return out


def cached_meta(app, since, until):
    if not app.ads:
        return None
    key = (str(since), str(until))
    with _guard:
        lock = _locks.setdefault(key, threading.Lock())
    with lock:  # bir davr ikki marta so'ralmasin, boshqa davrlar kutib qolmasin
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < CACHE_SECONDS:
            return hit[1]
        data = meta_data(app, since, until)
        if data["errors"] and hit:  # olinmagan qismlar uchun oxirgi yaxshi raqamlar qoladi
            data.update({name: hit[1][name] for name in data["errors"]})
            data["errors"] = []
        # xato bilan chiqqan javob uzoq saqlanmaydi, lekin darhol qayta ham so'ralmaydi
        _cache[key] = (time.time() - (CACHE_SECONDS - 120 if data["errors"] else 0), data)
        return data


# ---------- lid bazasi ----------
def crm_data(app, since, until):
    start, end = stamp(app, since), stamp(app, until + timedelta(days=1))
    now = app.clock()
    leads = [dict(r) for r in app.q("SELECT * FROM leads WHERE created>=? AND created<? ORDER BY id DESC", start, end)]
    events = {}
    for e in app.q("SELECT lead_id, ts, action, actor FROM events ORDER BY id"):
        events.setdefault(e["lead_id"], []).append(e)

    # xulosasi yozilgan, sana/summa kutilayotgan lidlar: suhbat bo'lgan
    waiting = {p["lead_id"]: p for p in app.q("SELECT lead_id, stage, note FROM pending WHERE step IN ('date','money')")}
    stages = {k: 0 for k in STAGES}
    reasons, waits, firsts = {}, [], []
    by_hour, by_weekday, by_day, videos, operators = [0] * 24, [0] * 7, {}, {}, {}
    day = since
    while day <= until:
        by_day[str(day)] = 0
        day += timedelta(days=1)
    reached = [0] * len(FUNNEL)
    listed = []
    for lead in leads:
        history = events.get(lead["id"], [])
        unfinished = waiting.get(lead["id"])
        # rad sababi "qimmat", "sana", "boshqa firma", "adashgan" bo'lsa, demak gaplashilgan
        talked = bool(unfinished) or (lead["stage"] == "rejected" and lead["reason"] in ("price", "date", "other", "mistake"))
        rank = max([RANK.get(lead["stage"], 0), int(talked)] + [RANK.get(e["action"], 0) for e in history])
        for step, _ in FUNNEL:
            reached[step] += rank >= step
        stages[lead["stage"]] = stages.get(lead["stage"], 0) + 1
        when = app.local(lead["created"])
        by_hour[when.hour] += 1
        by_weekday[when.weekday()] += 1
        if str(when.date()) in by_day:
            by_day[str(when.date())] += 1
        bad = lead["stage"] == "rejected" and lead["reason"] in BAD_REASONS
        if lead["stage"] == "rejected":
            label = REASONS.get(lead["reason"], "Boshqa")
            reasons[label] = reasons.get(label, 0) + 1
        if lead["accepted"]:
            waits.append(max(lead["accepted"] - lead["created"], 0) / 60)
        touched = [e["ts"] for e in history if e["actor"] and (e["action"] in STAGES or e["action"] == "qabul")]
        if touched:
            firsts.append(max(min(touched) - lead["created"], 0) / 60)
        overdue = bool(lead["next_at"] and lead["next_at"] < now and lead["stage"] not in CLOSED)
        video = videos.setdefault(lead["source"] or "noma'lum", dict(
            name=lead["source"] or "noma'lum", ad_id=lead["ad_id"], leads=0, contacted=0, office=0, sold=0,
            bad=0, profit=0.0))
        video["leads"] += 1
        video["contacted"] += rank >= 1
        video["office"] += rank >= 4
        video["sold"] += lead["stage"] == "sold"
        video["bad"] += bad
        video["profit"] += (lead["profit"] or 0) if lead["stage"] == "sold" else 0
        name = app.op_name(lead["operator_id"])
        op = operators.setdefault(name, dict(name=name, leads=0, contacted=0, sold=0, overdue=0, open=0))
        op["leads"] += 1
        op["contacted"] += rank >= 1
        op["sold"] += lead["stage"] == "sold"
        op["overdue"] += overdue
        op["open"] += lead["stage"] not in CLOSED
        listed.append(dict(id=lead["id"], name=lead["name"] or "", phone=lead["phone"] or "",
                           video=lead["source"] or "", stage=lead["stage"], label=STAGES[lead["stage"]],
                           note=(unfinished["note"] if unfinished else lead["note"]) or "",
                           waiting=bool(unfinished), created=lead["created"], next_at=lead["next_at"],
                           overdue=overdue, operator=name, profit=lead["profit"], persons=lead["persons"],
                           city=lead["city"] or "", when_text=lead["when_text"] or "", extra=lead["extra"] or "",
                           reason=REASONS.get(lead["reason"], "") if lead["stage"] == "rejected" else ""))

    open_all = app.one("SELECT COUNT(*) c, SUM(next_at<?) late, SUM(operator_id IS NULL) free, "
                       "SUM(stage='new') fresh FROM leads WHERE stage NOT IN ('sold','rejected')", now)
    count = len(leads)
    names = {r["id"]: r["name"] or "" for r in leads}
    feed = []
    for e in app.q("SELECT lead_id, ts, actor, action, text FROM events WHERE ts>=? AND ts<? AND actor<>0 "
                   "ORDER BY id DESC LIMIT 60", start, end):
        text = e["text"] or ""
        feed.append(dict(ts=e["ts"], id=e["lead_id"], name=names.get(e["lead_id"], ""),
                         who=app.op_name(e["actor"]) if e["actor"] else "",
                         what=STAGES.get(e["action"], {"qabul": "Qabul qilindi", "ovoz": "Ovozli xulosa"}
                                         .get(e["action"], e["action"])),
                         text="🎤 ovoz" if text.startswith("voice:") else text[:200]))
    return dict(feed=feed, waiting=sum(x["waiting"] for x in listed),
        total=count, stages=[dict(key=k, label=v, n=stages.get(k, 0)) for k, v in STAGES.items()],
        funnel=[dict(label=label, n=reached[step], of_all=div(reached[step], count, 100),
                     of_prev=div(reached[step], reached[step - 1], 100) if step else None)
                for step, label in FUNNEL],
        reasons=[dict(label=k, n=v) for k, v in sorted(reasons.items(), key=lambda x: -x[1])],
        by_hour=by_hour, by_weekday=by_weekday, by_day=[dict(date=k, n=v) for k, v in by_day.items()],
        accept_median=round(statistics.median(waits), 1) if waits else None,
        first_median=round(statistics.median(firsts), 1) if firsts else None,
        accepted=len(waits), bad=sum(v["bad"] for v in videos.values()),
        open=open_all["c"], overdue=open_all["late"] or 0, unassigned=open_all["free"] or 0,
        untouched=open_all["fresh"] or 0,
        videos=sorted(videos.values(), key=lambda v: -v["leads"]),
        operators=sorted(operators.values(), key=lambda v: -v["leads"]), leads=listed[:500])


def money_data(app, crm, meta, since, until):
    start, end = stamp(app, since), stamp(app, until + timedelta(days=1))
    if meta and "total" not in meta.get("errors", []):
        spend = meta["total"]["spend"]
    elif not app.ads:  # reklama moduli yoqilmagan: jadvallari ham yo'q
        spend = 0
    else:
        spend = app.one("SELECT SUM(amount) v FROM spend WHERE day>=? AND day<=?", str(since), str(until))["v"] or 0
    sold = app.one("SELECT COUNT(*) n, SUM(profit) p, SUM(persons) k FROM leads WHERE stage='sold' "
                   "AND created>=? AND created<?", start, end)
    other = app.one("SELECT SUM(amount) v FROM costs WHERE ts>=? AND ts<?", start, end)["v"] or 0 if app.ads else 0
    profit, cost = sold["p"] or 0, spend + other
    average = div(profit, sold["k"] or 0)
    return dict(spend=round(spend, 2), other=other, commission=profit, sales=sold["n"], persons=sold["k"] or 0,
                net=round(profit - cost, 2), romi=div(profit - spend, spend, 100), roi=div(profit - cost, cost, 100),
                per_person=average, cost_per_sale=div(spend, sold["n"]), lead_to_sale=div(sold["n"], crm["total"], 100),
                # reklamani qoplash uchun kerak bo'lgan kishi soni ($20–50 komissiya oralig'ida)
                break_even_low=-(-spend // 50), break_even_high=-(-spend // 20))


def advice(crm, meta, money, budget):
    """Raqamlardan kelib chiqqan aniq ishlar. Har biri: daraja va matn."""
    out = []

    def add(level, text):
        out.append(dict(level=level, text=text))

    if crm["overdue"]:
        add("critical", f"{crm['overdue']} ta ochiq lidning aloqa vaqti o'tib ketgan. Avval shularga qo'ng'iroq qiling.")
    if crm["untouched"]:
        add("warning", f"{crm['untouched']} ta lid hali \"Yangi\" bosqichida turibdi.")
    if crm["unassigned"]:
        add("warning", f"{crm['unassigned']} ta lid operatorga biriktirilmagan (botga /egasiz yozing).")
    if meta:
        ads = [a for a in meta["ads"] if a["spend"] > 0]
        average = meta["total"]["cpl"]
        for a in ads:
            if average and a["status"] == "ACTIVE" and a["spend"] >= 2 * average and (
                    not a["leads"] or a["cpl"] > 1.5 * average):
                price = f"lid narxi {a['cpl']:.2f}$" if a["leads"] else "bitta ham lid bermadi"
                add("serious", f"\"{a['name']}\": {price}, o'rtacha {average:.2f}$. To'xtatishni ko'rib chiqing.")
        best = min((a for a in ads if a["leads"] >= 3), key=lambda a: a["cpl"], default=None)
        if best:
            add("good", f"Eng arzon lid: \"{best['name']}\", {best['cpl']:.2f}$ ({best['leads']} ta).")
        frequency = meta["total"]["frequency"]
        if frequency and frequency > 3:
            add("warning", f"Chastota {frequency:.1f}: odamlar e'lonni qayta-qayta ko'ryapti, yangi video kerak.")
        if budget["daily"] and budget["today"] > budget["daily"]:
            add("warning", f"Bugun {budget['today']:.2f}$ sarflandi, kunlik byudjet {budget['daily']:g}$. "
                           "Meta bir kunda 75% gacha oshirishi mumkin, haftalik jami 7 kunlikdan oshmaydi.")
    if not money["sales"]:
        add("warning", "Bu davrda hali sotuv belgilanmagan, ROI va ROMI sotuvdan keyin haqiqiy bo'ladi.")
    return out


def snapshot(app, key, fast=False):
    """fast=True: faqat bot bazasi (darhol ko'rinadi), Meta keyingi so'rovda."""
    since, until = period(app, key)
    meta = None if fast else cached_meta(app, since, until)
    crm = crm_data(app, since, until)
    money = money_data(app, crm, meta, since, until)
    budget = dict(daily=0.0, today=0.0, limit=app.cfg.max_budget)
    if meta:
        budget.update(daily=sum(c["daily_budget"] for c in meta["campaigns"] if c["status"] == "ACTIVE"),
                      today=meta["today_spend"])
    return dict(generated=app.clock(), since=str(since), until=str(until), meta=meta, crm=crm, money=money,
                budget=budget, advice=advice(crm, meta, money, budget), pending=bool(fast and app.ads))


# ---------- HTTP ----------
def reply(handler, code, body, kind):
    handler.send_response(code)
    handler.send_header("Content-Type", kind + "; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("Referrer-Policy", "no-referrer")
    handler.end_headers()
    handler.wfile.write(body)


def login(app, handler):
    """POST /api/login {"password": ...}"""
    length = int(handler.headers.get("Content-Length") or 0)
    status, answer = 403, {"error": "auth"}
    if 0 < length <= 1000:
        try:
            status, answer = sign_in(app, json.loads(handler.rfile.read(length))["password"])
        except (ValueError, KeyError, TypeError):
            pass
    reply(handler, status, json.dumps(answer).encode(), "application/json")


def serve(app, handler, url):
    folder = os.path.dirname(PAGE)
    if url.path == "/manifest.webmanifest":
        return reply(handler, 200, json.dumps(MANIFEST).encode(), "application/manifest+json")
    if url.path.lstrip("/") in ICONS:
        with open(os.path.join(folder, url.path.lstrip("/")), "rb") as f:
            return reply(handler, 200, f.read(), "image/png")
    """/dashboard va /api/dashboard. Boshqa yo'l bo'lsa False."""
    if url.path == "/dashboard":
        with open(PAGE, "rb") as f:
            reply(handler, 200, f.read(), "text/html")
        return True
    if url.path != "/api/dashboard":
        return False
    given = handler.headers.get("X-Telegram-Init-Data", "")
    if not (check_init_data(given, app.cfg.tg_token, app.cfg.owner_id)
            or check_session(app, handler.headers.get("Authorization", ""))):
        reply(handler, 403, b'{"error":"auth"}', "application/json")
        return True
    query = urllib.parse.parse_qs(url.query)
    key, fast = query.get("period", ["7"])[0], query.get("fast") == ["1"]
    started = time.time()
    try:
        body = json.dumps(snapshot(app, key, fast), ensure_ascii=False).encode()
        log.info("dashboard %s%s: %.1fs, %s KB", key[:10], " tez" if fast else "", time.time() - started,
                 len(body) // 1024)
        reply(handler, 200, body, "application/json")
    except Exception:
        log.exception("dashboard")
        reply(handler, 500, b'{"error":"server"}', "application/json")
    return True
