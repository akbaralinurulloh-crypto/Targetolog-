"""Muhtasham lid tizimi: Meta lead ads -> Telegram, targetolog.py bilan birga.

Faqat Python standart kutubxonasi. Ishga tushirish: python app.py
Bitta ish oqimi (Telegram + taymerlar), alohida oqimda Meta webhook serveri.
"""
import csv
import hashlib
import hmac
import html
import io
import json
import logging
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import notes

log = logging.getLogger("lid")

STAGES = {
    "new": "1. Yangi",
    "noanswer": "2. Javob bermadi",
    "contacted": "3. Bog'lanildi",
    "sent": "3.1 Telegramdan ma'lumot yuborildi",
    "thinking": "4. O'ylayapti",
    "remind": "4.1 Eslatma berish kerak",
    "willcome": "5. Ofisga keladi",
    "came": "6. Ofisga keldi",
    "deposit": "7. Zaklad va pasport",
    "sold": "8. Sotildi",
    "rejected": "9. Rad va sifatsiz",
}
CLOSED = ("sold", "rejected")
NEEDS_DATE = ("contacted", "sent", "thinking", "remind", "willcome", "came", "deposit")
REASONS = {
    "price": "Qimmat",
    "date": "Sana to'g'ri kelmadi",
    "other": "Boshqa firma",
    "mistake": "Adashib qoldirgan",
    "wrong": "Raqam noto'g'ri",
    "silent": "Javob bermadi",
}


class Config:
    def __init__(self, env):
        self.tg_token = env.get("TG_BOT_TOKEN", "")
        self.group_id = int(env.get("TG_GROUP_ID") or 0)
        self.owner_id = int(env.get("OWNER_ID") or 0)
        self.verify_token = env.get("META_VERIFY_TOKEN", "")
        self.app_secret = env.get("META_APP_SECRET", "")
        self.page_token = env.get("META_PAGE_TOKEN", "")
        self.page_id = env.get("META_PAGE_ID", "")
        self.graph = "https://graph.facebook.com/" + env.get("GRAPH_VERSION", "v26.0")
        self.db_path = env.get("DB_PATH", "lids.db")
        self.tz = timezone(timedelta(hours=int(env.get("TZ_OFFSET", "5"))))
        self.work_start = int(env.get("WORK_START", "9"))
        self.work_end = int(env.get("WORK_END", "19"))
        self.accept_minutes = int(env.get("ACCEPT_MINUTES", "10"))
        self.report_hour = int(env.get("REPORT_HOUR", "21"))
        self.poll_minutes = int(env.get("POLL_MINUTES", "5"))
        self.import_days = int(env.get("IMPORT_DAYS", "1"))
        self.port = int(env.get("PORT", "8080"))
        domain = env.get("RAILWAY_PUBLIC_DOMAIN", "")
        self.dash_url = env.get("DASHBOARD_URL") or (f"https://{domain}/dashboard" if domain else "")
        self.work_days = env.get("WORK_DAYS", "1234567")  # 1=dushanba ... 7=yakshanba
        self.ad_account = env.get("META_AD_ACCOUNT_ID", "")
        self.ads_token = env.get("META_ADS_TOKEN", "")
        self.privacy_url = env.get("PRIVACY_URL", "")
        # mavjud kampaniyaga qo'shish: bot yangi kampaniya ochmaydi
        self.campaign_id = env.get("META_CAMPAIGN_ID", "")
        self.adset_id = env.get("META_ADSET_ID", "")
        self.form_id = env.get("META_FORM_ID", "")
        # bot o'zi e'lon qiladigan sahifa (bo'sh bo'lsa META_PAGE_ID ishlatiladi)
        self.ad_page_id = env.get("AD_PAGE_ID", "")
        self.ad_form_id = env.get("AD_FORM_ID", "")
        self.ad_ig_id = env.get("AD_IG_ID", "")
        self.dataset_id = env.get("META_DATASET_ID", "")
        self.test_event_code = env.get("META_TEST_EVENT_CODE", "")
        self.countries = [c.strip() for c in env.get("COUNTRIES", "UZ").split(",") if c.strip()]
        self.age_min = int(env.get("AGE_MIN", "25"))
        self.age_max = int(env.get("AGE_MAX", "65"))
        self.max_budget = float(env.get("MAX_DAILY_BUDGET", "50"))
        self.retarget_share = min(max(float(env.get("RETARGET_SHARE", "0.2")), 0), 0.5)
        self.retarget_after = int(env.get("RETARGET_AFTER_LEADS", "50"))
        self.rules_hour = int(env.get("RULES_HOUR", "10"))
        self.creatives_dir = env.get("CREATIVES_DIR") or os.path.join(os.path.dirname(self.db_path) or ".", "creatives")


def http_json(url, data=None, headers=None, timeout=30):
    body = None if data is None else json.dumps(data).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


class Telegram:
    def __init__(self, token):
        self.token = token
        self.base = f"https://api.telegram.org/bot{token}/"

    def call(self, method, **params):
        try:
            res = http_json(self.base + method, params, timeout=40)
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"Telegram {method}: {e.read().decode(errors='replace')}") from None
        if not res.get("ok"):
            raise RuntimeError(f"Telegram {method}: {res}")
        return res["result"]

    def download(self, file_id):
        path = self.call("getFile", file_id=file_id)["file_path"]
        with urllib.request.urlopen(f"https://api.telegram.org/file/bot{self.token}/{path}", timeout=120) as r:
            return r.read()

    def document(self, chat_id, filename, content):
        mark = uuid.uuid4().hex
        body = (f'--{mark}\r\nContent-Disposition: form-data; name="chat_id"\r\n\r\n{chat_id}\r\n'
                f'--{mark}\r\nContent-Disposition: form-data; name="document"; filename="{filename}"\r\n'
                f'Content-Type: text/csv\r\n\r\n').encode() + content + f"\r\n--{mark}--\r\n".encode()
        req = urllib.request.Request(self.base + "sendDocument", data=body,
                                     headers={"Content-Type": "multipart/form-data; boundary=" + mark})
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode())


class Meta:
    FIELDS = "id,created_time,field_data,ad_id,ad_name,form_id,platform"

    def __init__(self, cfg):
        self.cfg = cfg
        self.ad_token = ""

    def _get(self, url, token=None):
        try:
            return http_json(url, headers={"Authorization": "Bearer " + (token or self.cfg.page_token)})
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"Meta: {e.code} {e.read().decode(errors='replace')[:300]}") from None

    def lead(self, lead_id):
        return self._get(f"{self.cfg.graph}/{lead_id}?fields={self.FIELDS}")

    def recent(self, since_ts):
        """Ikkala sahifadagi barcha formalardan since_ts dan keyingi lidlar (webhook zaxirasi)."""
        yield from self._recent(self.cfg.page_id, None, since_ts)
        if self.cfg.ad_page_id and self.cfg.ad_page_id != self.cfg.page_id:
            if not self.ad_token:  # sahifa tokeni saqlanmaydi, har ishga tushishda olinadi
                pages = self._get(f"{self.cfg.graph}/me/accounts?fields=id,access_token&limit=100", self.cfg.ads_token)
                self.ad_token = next(p["access_token"] for p in pages.get("data", []) if p["id"] == self.cfg.ad_page_id)
            yield from self._recent(self.cfg.ad_page_id, self.ad_token, since_ts)

    def _recent(self, page_id, token, since_ts):
        forms, url = [], f"{self.cfg.graph}/{page_id}/leadgen_forms?fields=id&limit=100"
        while url:
            page = self._get(url, token)
            forms += [f["id"] for f in page.get("data", [])]
            url = page.get("paging", {}).get("next")
        flt = urllib.parse.quote(json.dumps(
            [{"field": "time_created", "operator": "GREATER_THAN", "value": int(since_ts)}]))
        for form in forms:
            url = f"{self.cfg.graph}/{form}/leads?fields={self.FIELDS}&limit=100&filtering={flt}"
            while url:
                page = self._get(url, token)
                yield from page.get("data", [])
                url = page.get("paging", {}).get("next")


def norm_phone(raw):
    d = re.sub(r"\D", "", raw or "")
    if len(d) == 9:
        d = "998" + d
    return "+" + d if d else ""


def is_name(key):
    key = key.strip(" :?")
    return (key in ("full_name", "first_name", "last_name") or "name" in key
            or any(w == "ism" or w.startswith("ismi") for w in key.split("_")))


def parse_fields(lead):
    """Forma maydonlari: ism, telefon, shahar, qachon; qolgani 'qo'shimcha'."""
    out = {"name": "", "phone": "", "city": "", "when_text": "", "extra": []}
    for f in lead.get("field_data", []):
        key = (f.get("name") or "").lower()
        val = ", ".join(str(v) for v in f.get("values", []))
        is_phone = "phone" in key or "telefon" in key or ("raqam" in key and "pas" not in key)
        if is_phone and not out["phone"] and len(re.sub(r"\D", "", val)) >= 9:
            out["phone"] = norm_phone(val)
        elif is_name(key):
            out["name"] = (out["name"] + " " + val).strip()
        elif "city" in key or "shahar" in key or "shahr" in key:
            out["city"] = val
        elif "qachon" in key or "when" in key or "sana" in key:
            out["when_text"] = val
        else:
            out["extra"].append(f"{key}: {val}")
    out["extra"] = "; ".join(out["extra"])
    return out


SCHEMA = """
CREATE TABLE IF NOT EXISTS operators(tg_id INTEGER PRIMARY KEY, name TEXT, approved INT DEFAULT 0,
  on_shift INT DEFAULT 1, last_assigned REAL DEFAULT 0);
CREATE TABLE IF NOT EXISTS leads(id INTEGER PRIMARY KEY AUTOINCREMENT, meta_id TEXT UNIQUE, phone TEXT,
  name TEXT, city TEXT, when_text TEXT, extra TEXT, source TEXT, stage TEXT DEFAULT 'new',
  operator_id INTEGER, created REAL, assigned REAL, accepted REAL, stage_since REAL, next_at REAL,
  reminded INT DEFAULT 0, escalated INT DEFAULT 0, tries INT DEFAULT 0, reason TEXT, note TEXT,
  group_msg INTEGER, group_thread INTEGER, dirty INT DEFAULT 1, ad_id TEXT DEFAULT '', amount REAL, profit REAL,
  bounces INT DEFAULT 0, persons INT);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT, lead_id INT, ts REAL,
  actor INTEGER, action TEXT, text TEXT);
CREATE TABLE IF NOT EXISTS incoming(meta_id TEXT PRIMARY KEY, ts REAL, attempts INT DEFAULT 0,
  retry_at REAL DEFAULT 0);
CREATE TABLE IF NOT EXISTS pending(tg_id INTEGER PRIMARY KEY, lead_id INT, stage TEXT, reason TEXT,
  note TEXT, step TEXT);
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
"""


class App:
    STAGES, REASONS, NEEDS_DATE = STAGES, REASONS, NEEDS_DATE

    def __init__(self, cfg, tg, meta, clock=time.time):
        self.cfg, self.tg, self.meta, self.clock = cfg, tg, meta, clock
        self.lock = threading.RLock()
        self.db = sqlite3.connect(cfg.db_path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self._add_columns()
        self._fill_names()
        self.ads = None  # targetolog.Targetolog
        self.ai = None  # izohlarni o'qiydigan Gemini (kalit bo'lsa)
        self.spawn = lambda work: threading.Thread(target=work, daemon=True).start()
        cfg.group_id = cfg.group_id or int(self.kv("group") or 0)
        if not self.kv("group_buttons") and self.one("SELECT 1 FROM pragma_table_info('leads') WHERE name='dirty'"):
            self.q("UPDATE leads SET dirty=1")  # guruhdagi eski kartochkalar bir marta tugmalar bilan qayta yoziladi
            self.kv("group_buttons", 1)

    def _add_columns(self):
        """1-bosqich bazasi bo'lsa, yangi ustunlar qo'shiladi."""
        have = {r["name"] for r in self.db.execute("PRAGMA table_info(leads)")}
        for name, kind in (("ad_id", "TEXT DEFAULT ''"), ("amount", "REAL"), ("profit", "REAL"),
                           ("bounces", "INT DEFAULT 0"), ("persons", "INT"),
                           ("repeat_days", "INT")):
            if name not in have:
                self.db.execute(f"ALTER TABLE leads ADD COLUMN {name} {kind}")

    def _fill_names(self):
        """Ismi tanilmay "qo'shimcha"ga tushib qolgan eski lidlarni to'g'rilaydi."""
        if not {"name", "extra"} <= {r["name"] for r in self.db.execute("PRAGMA table_info(leads)")}:
            return
        for r in self.db.execute("SELECT id, extra FROM leads WHERE name='' AND extra<>''").fetchall():
            name, rest = "", []
            for part in r["extra"].split("; "):
                key, sep, value = part.partition(": ")
                if sep and not name and is_name(key):
                    name = value.strip()
                else:
                    rest.append(part)
            if name:
                self.db.execute("UPDATE leads SET name=?, extra=?, dirty=1 WHERE id=?",
                                (name, "; ".join(rest), r["id"]))

    # ---------- yordamchi ----------
    def q(self, sql, *args):
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    def one(self, sql, *args):
        rows = self.q(sql, *args)
        return rows[0] if rows else None

    def kv(self, key, value=None):
        if value is None:
            row = self.one("SELECT v FROM kv WHERE k=?", key)
            return row["v"] if row else None
        self.q("INSERT INTO kv VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", key, str(value))

    def event(self, lead_id, actor, action, text=""):
        self.q("INSERT INTO events(lead_id,ts,actor,action,text) VALUES(?,?,?,?,?)",
               lead_id, self.clock(), actor, action, text)

    def local(self, ts=None):
        return datetime.fromtimestamp(ts if ts is not None else self.clock(), self.cfg.tz)

    def working(self):
        t = self.local()
        return str(t.isoweekday()) in self.cfg.work_days and self.cfg.work_start <= t.hour < self.cfg.work_end

    @staticmethod
    def markup(buttons):
        return {"inline_keyboard": [
            [{"text": t, "web_app": {"url": d}} if d.startswith("https://") else {"text": t, "callback_data": d}
             for t, d in row] for row in buttons]}

    def send(self, chat_id, text, buttons=None, **extra):
        if buttons:
            extra["reply_markup"] = self.markup(buttons)
        return self.tg.call("sendMessage", chat_id=chat_id, text=text, parse_mode="HTML", **extra)

    def safe_send(self, chat_id, text, buttons=None, **extra):
        try:
            return self.send(chat_id, text, buttons, **extra)
        except Exception as e:  # bitta xabar xatosi tizimni to'xtatmasin
            log.warning("xabar yuborilmadi (%s): %s", chat_id, e)
            return None

    def op_name(self, tg_id):
        row = self.one("SELECT name FROM operators WHERE tg_id=?", tg_id) if tg_id else None
        return row["name"] if row else "biriktirilmagan"

    # ---------- lid qabul qilish ----------
    def enqueue(self, meta_id):
        self.q("INSERT OR IGNORE INTO incoming(meta_id,ts) SELECT ?,? WHERE NOT EXISTS"
               "(SELECT 1 FROM leads WHERE meta_id=?)", str(meta_id), self.clock(), str(meta_id))

    def process_incoming(self):
        for row in self.q("SELECT * FROM incoming WHERE retry_at<=? ORDER BY ts LIMIT 20", self.clock()):
            try:
                self.add_lead(self.meta.lead(row["meta_id"]))
                self.q("DELETE FROM incoming WHERE meta_id=?", row["meta_id"])
            except Exception as e:
                n = row["attempts"] + 1
                log.error("lid %s olinmadi (%s-urinish): %s", row["meta_id"], n, e)
                self.q("UPDATE incoming SET attempts=?, retry_at=? WHERE meta_id=?",
                       n, self.clock() + min(3600, 30 * 2 ** min(n, 7)), row["meta_id"])
                if n == 3 and self.cfg.owner_id:
                    self.safe_send(self.cfg.owner_id,
                                   "⚠️ Meta'dan lid olinmayapti. Token va ruxsatlarni tekshiring.")

    def add_lead(self, raw):
        meta_id = str(raw["id"])
        if self.one("SELECT 1 FROM leads WHERE meta_id=?", meta_id):
            return None
        f, now = parse_fields(raw), self.clock()
        source = raw.get("ad_name") or raw.get("platform") or "noma'lum"
        dup = self.one("SELECT * FROM leads WHERE phone=? AND phone<>''", f["phone"])
        if dup:
            # Takroriy raqam: yangi kartochka ochilmaydi, eski operatorga qaytadi.
            if self.kv("seen:" + meta_id):
                return dup["id"]
            self.kv("seen:" + meta_id, 1)
            self.event(dup["id"], 0, "takror", source)
            if dup["stage"] in CLOSED:
                self.q("UPDATE leads SET stage='new', accepted=NULL, assigned=?, stage_since=?, tries=0, "
                       "next_at=NULL, reminded=0, escalated=0, bounces=0, dirty=1 WHERE id=?", now, now, dup["id"])
                if not dup["operator_id"]:
                    self.q("UPDATE leads SET assigned=NULL WHERE id=?", dup["id"])
            if dup["operator_id"]:
                self.safe_send(dup["operator_id"], f"🔁 Lid #{dup['id']} yana forma qoldirdi.")
                self.send_card(dup["id"])
            return dup["id"]
        with self.lock:
            cur = self.db.execute(
                "INSERT INTO leads(meta_id,phone,name,city,when_text,extra,source,created,stage_since,ad_id)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)",
                (meta_id, f["phone"], f["name"], f["city"], f["when_text"], f["extra"], source, now, now,
                 str(raw.get("ad_id") or "")))
        self.event(cur.lastrowid, 0, "keldi", source)
        return cur.lastrowid

    def add_manual(self, uid, args):
        """/yangi Ism, telefon, manba — reklamadan tashqari kelgan mijoz."""
        parts = [x.strip() for x in args.split(",")]
        phone = norm_phone(parts[1]) if len(parts) > 1 else ""
        if len(phone) < 10 or not parts[0]:
            return "Shunday yozing: <code>/yangi Ali Valiyev, 901234567, Instagram</code>"
        dup = self.one("SELECT * FROM leads WHERE phone=?", phone)
        if dup:
            return (f"Bu raqam bazada bor: lid #{dup['id']}, operator: "
                    f"{html.escape(self.op_name(dup['operator_id']))}.")
        now, source = self.clock(), (parts[2] if len(parts) > 2 and parts[2] else "qo'lda")
        with self.lock:
            cur = self.db.execute(
                "INSERT INTO leads(meta_id,phone,name,city,when_text,extra,source,operator_id,created,assigned,"
                "accepted,stage_since) VALUES(?,?,?,'','','',?,?,?,?,?,?)",
                ("manual:" + uuid.uuid4().hex, phone, parts[0][:100], source[:60], uid, now, now, now, now))
        self.event(cur.lastrowid, uid, "qo'lda")
        self.send_card(cur.lastrowid)
        return f"Lid #{cur.lastrowid} sizga yozildi."

    def export_csv(self):
        def safe(v):
            v = "" if v is None else str(v)
            return "'" + v if v.startswith(("=", "+", "-", "@")) else v  # Excel formula himoyasi
        def date(ts):
            return f"{self.local(ts):%d.%m.%Y %H:%M}" if ts else ""
        out = io.StringIO()
        w = csv.writer(out, delimiter=";")
        w.writerow(["Lid", "Sana", "Ism", "Telefon", "Shahar", "Qachon", "Manba", "Bosqich", "Operator",
                    "Xulosa", "Sabab", "Keyingi aloqa", "Kishi", "Komissiya $"])
        for r in self.q("SELECT * FROM leads ORDER BY id"):
            w.writerow([r["id"], date(r["created"])] + [safe(x) for x in (
                r["name"], (r["phone"] or "").lstrip("+"), r["city"], r["when_text"], r["source"],
                STAGES[r["stage"]], self.op_name(r["operator_id"]), r["note"],
                REASONS.get(r["reason"], ""))] + [date(r["next_at"]), r["persons"], r["profit"]])
        return out.getvalue().encode("utf-8-sig")

    # ---------- taqsimlash va kartochka ----------
    def next_operator(self, exclude=None):
        return self.one("SELECT * FROM operators WHERE approved=1 AND on_shift=1 AND tg_id<>? "
                        "ORDER BY last_assigned, tg_id LIMIT 1", exclude or 0)

    def assign(self, lead_id, exclude=None):
        op = self.next_operator(exclude)
        if not op:
            return False
        now = self.clock()
        self.q("UPDATE operators SET last_assigned=? WHERE tg_id=?", now, op["tg_id"])
        self.q("UPDATE leads SET operator_id=?, assigned=?, accepted=NULL, dirty=1 WHERE id=?",
               op["tg_id"], now, lead_id)
        self.event(lead_id, op["tg_id"], "biriktirildi")
        self.send_card(lead_id)
        return True

    def card(self, lead, full):
        e = lambda s: html.escape(s or "—")
        phone = lead["phone"]  # rahbar qarori: guruhda ham to'liq
        lines = [f"<b>Lid #{lead['id']}</b> · {self.local(lead['created']):%d.%m, %H:%M}",
                 f"👤 {e(lead['name'])}",
                 f"📞 {e(phone)}",
                 f"🏙 {e(lead['city'])} · 🗓 {e(lead['when_text'])}",
                 f"📢 {e(lead['source'])}",
                 f"Bosqich: {STAGES[lead['stage']]}",
                 f"Operator: {e(self.op_name(lead['operator_id']))}"]
        if full and lead["extra"]:
            lines.append(f"ℹ️ {e(lead['extra'])}")
        if lead["reason"] and lead["stage"] == "rejected":
            lines.append(f"Sabab: {REASONS.get(lead['reason'], lead['reason'])}")
        if lead["note"]:
            note = lead["note"] if full else re.sub(r"\+?\d[\d\s()\-]{6,}\d", "***", lead["note"])
            lines.append(f"📝 {e(note)}")
        if full:
            old = self.q("SELECT ts, text FROM events WHERE lead_id=? AND action IN (%s) AND text<>'' "
                         "AND text NOT LIKE 'voice:%%' ORDER BY id DESC LIMIT 4" % ",".join("?" * len(STAGES)),
                         lead["id"], *STAGES)
            history = [r for r in old if r["text"] != lead["note"]][:3]
            lines += [f"   {self.local(r['ts']):%d.%m} — {e(r['text'][:200])}" for r in history]
        if lead["next_at"]:
            every = f" (har {lead['repeat_days']} kunda)" if lead["repeat_days"] else ""
            lines.append(f"⏰ {self.local(lead['next_at']):%d.%m %H:%M}{every}")
        return "\n".join(lines)

    def buttons(self, lead):
        i = lead["id"]
        if lead["stage"] in CLOSED:
            return [[("↩️ Qayta ochish", f"reopen:{i}")]]
        rows = [] if lead["accepted"] else [[("✅ Qabul qildim", f"acc:{i}")]]
        rows += [[("📵 Javob bermadi", f"noans:{i}")],
                 [("📞 Bog'lanildi", f"st:{i}:contacted"), ("🤔 O'ylayapti", f"st:{i}:thinking")],
                 [("📩 Telegramdan ma'lumot yuborildi", f"st:{i}:sent")],
                 [("🔔 Eslatma berish kerak", f"st:{i}:remind")],
                 [("🚶 Ofisga keladi", f"st:{i}:willcome")],
                 [("🏢 Ofisga keldi", f"st:{i}:came"), ("💵 Zaklad", f"st:{i}:deposit")],
                 [("🎉 Sotildi", f"st:{i}:sold"), ("❌ Rad", f"st:{i}:rejected")]]
        if self.one("SELECT 1 FROM events WHERE lead_id=? AND text LIKE 'voice:%'", i):
            rows.append([("🎧 Ovozli xulosalar", f"voice:{i}")])
        return rows

    def send_card(self, lead_id):
        lead = self.one("SELECT * FROM leads WHERE id=?", lead_id)
        if lead["operator_id"]:
            self.safe_send(lead["operator_id"], self.card(lead, True), self.buttons(lead))

    def sync_group(self):
        """O'zgargan kartochkalarni superguruhdagi bosqich mavzusiga joylaydi. Xato bo'lsa keyin qaytadi."""
        if not self.cfg.group_id or not self.kv("topic:new"):
            return
        if any(not self.kv("topic:" + key) for key in STAGES):  # keyin qo'shilgan bosqich
            try:
                self.setup_topics()
            except Exception as err:
                log.warning("mavzu ochilmadi: %s", err)
        for lead in self.q("SELECT * FROM leads WHERE dirty=1 ORDER BY id LIMIT 10"):
            thread = int(self.kv("topic:" + lead["stage"]) or 0)
            if not thread:
                continue  # mavzu ochilgach joylanadi
            try:
                if lead["group_msg"] and lead["group_thread"] == thread:
                    try:
                        self.tg.call("editMessageText", chat_id=self.cfg.group_id, message_id=lead["group_msg"],
                                     text=self.card(lead, False), parse_mode="HTML",
                                     reply_markup=self.markup(self.buttons(lead)))
                    except RuntimeError as err:
                        if "message to edit not found" in str(err):
                            self.q("UPDATE leads SET group_msg=NULL WHERE id=?", lead["id"])
                            continue  # dirty qoladi, keyingi aylanishda qayta joylanadi
                        if "not modified" not in str(err):
                            raise
                else:
                    msg = self.send(self.cfg.group_id, self.card(lead, False), self.buttons(lead),
                                    message_thread_id=thread)
                    if lead["group_msg"]:
                        try:
                            self.tg.call("deleteMessage", chat_id=self.cfg.group_id, message_id=lead["group_msg"])
                        except RuntimeError as err:
                            log.warning("eski kartochka o'chmadi: %s", err)
                    self.q("UPDATE leads SET group_msg=?, group_thread=? WHERE id=?",
                           msg["message_id"], thread, lead["id"])
                self.q("UPDATE leads SET dirty=0 WHERE id=?", lead["id"])
            except Exception as err:
                log.warning("guruhga yozilmadi (lid %s): %s", lead["id"], err)
                if "Too Many Requests" in str(err):
                    return

    # ---------- bosqich o'zgarishi ----------
    def set_stage(self, lead_id, actor, stage, note, next_at=None, reason=None, repeat_days=None):
        now = self.clock()
        if stage == "rejected" and reason not in ("wrong", "mistake"):
            next_at = now + 30 * 86400  # 30 kundan keyin qayta ko'rish
        self.q("UPDATE leads SET stage=?, note=?, next_at=?, reason=?, reminded=0, escalated=0, tries=0, "
               "accepted=COALESCE(accepted,?), stage_since=?, repeat_days=?, dirty=1 WHERE id=?",
               stage, note, next_at, reason, now, now, None if stage in CLOSED else repeat_days, lead_id)
        self.event(lead_id, actor, stage, note)
        if self.ads:
            self.ads.on_stage(self.one("SELECT * FROM leads WHERE id=?", lead_id), stage)

    def accept(self, lead_id):
        """Operator lidni oldi: 2 soat ichida natija belgilanmasa eslatiladi."""
        now = self.clock()
        self.q("UPDATE leads SET accepted=?, next_at=?, reminded=0, escalated=0, dirty=1 "
               "WHERE id=? AND accepted IS NULL AND stage='new'", now, now + 2 * 3600, lead_id)

    def no_answer(self, lead_id, actor):
        lead = self.one("SELECT * FROM leads WHERE id=?", lead_id)
        tries, now = lead["tries"] + 1, self.clock()
        last = self.one("SELECT MAX(ts) t FROM events WHERE lead_id=? AND action='noanswer'", lead_id)["t"]
        if last and now - last < 60:
            return "Hozirgina belgilandi."
        if tries >= 4:
            self.set_stage(lead_id, actor, "rejected", "4 marta javob bermadi", reason="silent")
            return "Lid yopildi: 4 marta javob bermadi."
        if tries < 3:
            next_at = now + 2 * 3600
        else:
            next_at = (self.local() + timedelta(days=1)).replace(hour=10, minute=0, second=0).timestamp()
        # Ish vaqtidan tashqariga tushsa, keyingi ish kuni boshiga suriladi.
        t = self.local(next_at)
        if t.hour >= self.cfg.work_end:
            t = (t + timedelta(days=1)).replace(hour=self.cfg.work_start, minute=0, second=0)
        elif t.hour < self.cfg.work_start:
            t = t.replace(hour=self.cfg.work_start, minute=0, second=0)
        self.q("UPDATE leads SET stage='noanswer', tries=?, next_at=?, reminded=0, escalated=0, "
               "accepted=COALESCE(accepted,?), stage_since=?, dirty=1 WHERE id=?",
               tries, t.timestamp(), now, now, lead_id)
        self.event(lead_id, actor, "noanswer", str(tries))
        return f"Qayta qo'ng'iroq: {t:%d.%m %H:%M}"

    def parse_when(self, text):
        """"28.12 14:00", "ertaga soat 10 da", "soat 15:00", "3 kundan keyin". Tushunmasa yoki o'tgan bo'lsa None."""
        s = " ".join((text or "").lower().split()).rstrip(" .!")
        now = self.local().replace(second=0, microsecond=0)
        s = re.sub(r"^(bir|ikki|uch|to['‘’ʻ]?rt|besh|olti|yetti|o['‘’ʻ]?n)(?= ?(?:kun|soat|hafta|oy))",
                   lambda m: str({"bir": 1, "ikki": 2, "uch": 3, "besh": 5, "olti": 6, "yetti": 7}
                                 .get(m[1], 4 if m[1].startswith("t") else 10)), s)
        later = re.fullmatch(r"(\d{1,2}) ?(kun|soat|hafta|oy|кун|соат|ҳафта|ой)(?:dan|дан) ?(?:keyin|so['‘’ʻ]?ng|кейин|сўнг)", s)
        if later:
            n = int(later[1])
            days = {"kun": 1, "кун": 1, "hafta": 7, "ҳафта": 7, "oy": 30, "ой": 30}.get(later[2])
            t = now + (timedelta(days=n * days) if days else timedelta(hours=n))
            if days:
                t = t.replace(hour=10, minute=0)
            return t.timestamp() if n else None
        m = re.fullmatch(r"(?:(?P<rel>bugun|ertaga|indinga|indin|бугун|эртага|индинга)|(?P<d>\d{1,2})\.(?P<mo>\d{1,2}))?"
                         r"(?: ?kuni)?,? ?(?P<word>(?:soat|соат) ?)?"
                         r"(?:(?P<h>\d{1,2})(?:[:.](?P<mi>\d{2}))? ?(?:da|ga|да|га)?)?", s)
        if not m or not (m["rel"] or m["d"] or (m["h"] and (m["word"] or m["mi"]))):
            return None
        hour, minute = int(m["h"] or 10), int(m["mi"] or 0)
        try:
            t = now.replace(hour=hour, minute=minute)
            if m["d"]:
                t = t.replace(month=int(m["mo"]), day=int(m["d"]))
                if t < now - timedelta(days=1):
                    t = t.replace(year=t.year + 1)
            elif m["rel"]:
                t += timedelta(days={"bugun": 0, "бугун": 0, "ertaga": 1, "эртага": 1}.get(m["rel"], 2))
            elif t <= now:
                t += timedelta(days=1)
        except ValueError:
            return None
        return t.timestamp() if t.timestamp() > self.clock() else None

    # ---------- Telegram hodisalari ----------
    def handle_update(self, u):
        if "callback_query" in u:
            self.handle_button(u["callback_query"])
        elif "message" in u:
            self.handle_message(u["message"])

    def handle_button(self, cq):
        uid, data = cq["from"]["id"], cq.get("data", "")
        answer = ""
        try:
            answer = self.button_action(uid, data.split(":")) or ""
        finally:
            try:
                self.tg.call("answerCallbackQuery", callback_query_id=cq["id"], text=answer[:190])
            except Exception as e:
                log.warning("callback javobi: %s", e)

    def remove_operator(self, target):
        self.q("UPDATE operators SET approved=0, on_shift=0 WHERE tg_id=?", target)
        self.q("DELETE FROM pending WHERE tg_id=?", target)
        rows = self.q("SELECT id, stage FROM leads WHERE operator_id=? AND stage NOT IN ('sold','rejected')", target)
        for r in rows:
            if not self.assign(r["id"], exclude=target):
                self.q("UPDATE leads SET operator_id=NULL, assigned=NULL, accepted=NULL, dirty=1 WHERE id=?", r["id"])
        orphan = self.one("SELECT COUNT(*) c FROM leads WHERE operator_id IS NULL AND stage NOT IN "
                          "('new','sold','rejected')")["c"]
        if orphan:
            self.safe_send(self.cfg.owner_id, f"⚠️ {orphan} ta lid egasiz qoldi: operator qo'shib, /egasiz ni bosing.")
        return len(rows)

    def button_action(self, uid, p):
        if p[0] == "ad":
            return self.ads.on_button(uid, p) if self.ads else "Targetolog o'chiq."
        if p[0] == "remove":
            if uid != self.cfg.owner_id:
                return "Faqat rahbar."
            return f"O'chirildi, {self.remove_operator(int(p[1]))} ta lid boshqaga o'tdi."
        if p[0] in ("approve", "deny"):
            if uid != self.cfg.owner_id:
                return "Faqat rahbar."
            target = int(p[1])
            if p[0] == "approve":
                self.q("UPDATE operators SET approved=1 WHERE tg_id=?", target)
                self.safe_send(target, "✅ Tasdiqlandingiz. Lidlar shu chatga keladi.\n"
                                       "/dam — tanaffus, /ish — ishga qaytish, /mening — ochiq lidlarim\n"
                                       "/yangi Ism, telefon, manba — qo'lda lid qo'shish")
                return "Tasdiqlandi"
            self.q("DELETE FROM operators WHERE tg_id=?", target)
            return "Rad etildi"

        lead = self.one("SELECT * FROM leads WHERE id=?", int(p[1]))
        op = self.one("SELECT * FROM operators WHERE tg_id=? AND approved=1", uid)
        if not lead or (uid != self.cfg.owner_id and (not op or lead["operator_id"] != uid)):
            return "Bu lid sizga biriktirilmagan."
        lid, action = lead["id"], p[0]
        notes.remember(self, uid, lid)
        if action == "reopen":
            self.set_stage(lid, uid, "new", "qayta ochildi")
            self.q("UPDATE leads SET accepted=NULL, assigned=? WHERE id=?", self.clock(), lid)
            self.send_card(lid)
            return "Qayta ochildi"
        if action == "voice":
            for r in self.q("SELECT text FROM events WHERE lead_id=? AND text LIKE 'voice:%' ORDER BY id", lid):
                self.tg.call("sendVoice", chat_id=uid, voice=r["text"][6:], caption=f"Lid #{lid}")
            return ""
        if lead["stage"] in CLOSED:
            return "Lid yopilgan."
        if action == "acc":
            self.accept(lid)
            self.event(lid, uid, "qabul")
            return "Qabul qilindi. Endi qo'ng'iroq qiling."
        if action == "noans":
            msg = self.no_answer(lid, uid)
            self.safe_send(uid, msg)
            return msg
        if action == "go":
            return notes.choose(self, uid, lid, p[2])
        if action == "st":
            stage = p[2]
            self.accept(lid)
            self.q("INSERT OR REPLACE INTO pending VALUES(?,?,?,NULL,NULL,?)",
                   uid, lid, stage, "reason" if stage == "rejected" else "note")
            if stage == "rejected":
                self.safe_send(uid, f"Lid #{lid}: rad sababini tanlang.",
                               [[(v, f"why:{lid}:{k}")] for k, v in REASONS.items()])
            else:
                self.safe_send(uid, f"Lid #{lid}: suhbat xulosasini yozing yoki ovozli xabar yuboring. (/bekor)")
            return "Botning shaxsiy chatida xulosani yozing."
        if action == "why":
            pend = self.one("SELECT * FROM pending WHERE tg_id=? AND lead_id=?", uid, lid)
            if pend and pend["step"] == "choose_reason":
                self.set_stage(lid, uid, "rejected", pend["note"], None, p[2])
                self.q("DELETE FROM pending WHERE tg_id=?", uid)
                self.safe_send(uid, notes.saved(self, lid, "rejected"))
                return "Saqlandi"
            if not pend or pend["step"] != "reason":
                return "Avval Rad tugmasini bosing."
            self.q("UPDATE pending SET reason=?, step='note' WHERE tg_id=?", p[2], uid)
            self.safe_send(uid, f"Lid #{lid}: qisqa xulosa yozing.")
        return ""

    def handle_message(self, m):
        uid = m.get("from", {}).get("id")
        chat = m.get("chat", {})
        text = (m.get("text") or "").strip()
        cmd = text.split("@")[0].split(" ")[0] if text.startswith("/") else ""
        if chat.get("type") == "private" and notes.rewrite_note(self, uid, text):
            return
        if cmd == "/id":
            self.safe_send(chat["id"], f"chat_id: <code>{chat['id']}</code>\nuser_id: <code>{uid}</code>")
            return
        if cmd == "/setup" and uid == self.cfg.owner_id and chat.get("type") in ("group", "supergroup"):
            if chat["id"] != self.cfg.group_id:  # yangi guruh: mavzular va kartochkalar qaytadan
                self.q("DELETE FROM kv WHERE k LIKE 'topic:%'")
                self.q("UPDATE leads SET group_msg=NULL, group_thread=NULL, dirty=1")
                self.cfg.group_id = chat["id"]
                self.kv("group", chat["id"])
            try:
                self.setup_topics()
            except RuntimeError as e:
                log.warning("mavzular: %s", e)
                self.safe_send(chat["id"], "Mavzu ochib bo'lmadi. Guruhda Topics yoqilganini va bot "
                                           "“Manage topics” huquqli admin ekanini tekshirib, /setup ni qayta yozing.")
            return
        if self.cfg.group_id and chat.get("id") == self.cfg.group_id and not cmd:
            self.group_reply(uid, m)
            return
        if chat.get("type") != "private":
            return
        if text and not cmd and notes.show_lead(self, uid, text):
            return
        if self.ads and self.ads.on_message(m):
            return
        op = self.one("SELECT * FROM operators WHERE tg_id=?", uid)
        if cmd == "/start":
            name = " ".join(filter(None, [m["from"].get("first_name"), m["from"].get("last_name")])) or str(uid)
            self.q("INSERT INTO operators(tg_id,name,approved) VALUES(?,?,?) "
                   "ON CONFLICT(tg_id) DO UPDATE SET name=excluded.name", uid, name, int(uid == self.cfg.owner_id))
            if uid == self.cfg.owner_id:
                self.q("UPDATE operators SET on_shift=0 WHERE tg_id=? AND ?", uid, op is None)
                self.safe_send(uid, "Siz rahbarsiz.\n"
                               + ("Reklama: video/rasm yuboring, /byudjet, /narx, /reklama, /stop, /kreativlar, "
                                  "/tahlil, /roi, /xarajat\n" if self.ads else "")
                               + "Natija: /hisobot, /eksport\n"
                                    "Jamoa: /operatorlar, /egasiz. O'zingiz ham lid olmoqchi bo'lsangiz /ish.")
            elif op and op["approved"]:
                self.safe_send(uid, "Siz allaqachon tasdiqlangansiz.")
            else:
                self.safe_send(uid, "So'rov rahbarga yuborildi.")
                self.safe_send(self.cfg.owner_id, f"Yangi operator: {html.escape(name)}",
                               [[("✅ Tasdiqlash", f"approve:{uid}"), ("❌ Rad", f"deny:{uid}")]])
            return
        if cmd == "/hisobot" and uid == self.cfg.owner_id:
            self.safe_send(uid, self.report())
            return
        if cmd == "/operatorlar" and uid == self.cfg.owner_id:
            rows = self.q("SELECT * FROM operators WHERE approved=1 AND tg_id<>?", uid)
            for r in rows:
                self.safe_send(uid, f"{html.escape(r['name'])}: {'ishda' if r['on_shift'] else 'tanaffusda'}",
                               [[("🗑 O'chirish", f"remove:{r['tg_id']}")]])
            if not rows:
                self.safe_send(uid, "Operator yo'q.")
            return
        if cmd == "/egasiz" and uid == self.cfg.owner_id:
            rows = self.q("SELECT id FROM leads WHERE operator_id IS NULL AND stage NOT IN ('sold','rejected')")
            done = sum(self.assign(r["id"]) for r in rows)
            self.safe_send(uid, f"{done} ta lid taqsimlandi, {len(rows) - done} ta qoldi.")
            return
        if cmd == "/eksport" and uid == self.cfg.owner_id:
            self.tg.document(uid, f"lidlar_{self.local():%Y-%m-%d}.csv", self.export_csv())
            return
        if not op or not op["approved"]:
            self.safe_send(uid, "Avval /start bosing va rahbar tasdig'ini kuting.")
            return
        if cmd in ("/ish", "/dam"):
            self.q("UPDATE operators SET on_shift=? WHERE tg_id=?", int(cmd == "/ish"), uid)
            self.safe_send(uid, "Ishdasiz, lid keladi." if cmd == "/ish" else "Tanaffus. Yangi lid kelmaydi.")
        elif cmd == "/mening":
            rows = self.q("SELECT id FROM leads WHERE operator_id=? AND stage NOT IN ('sold','rejected') "
                          "ORDER BY COALESCE(next_at, created) LIMIT 15", uid)
            for r in rows:
                self.send_card(r["id"])
            if not rows:
                self.safe_send(uid, "Ochiq lid yo'q.")
        elif cmd == "/yangi":
            self.safe_send(uid, self.add_manual(uid, text.partition(" ")[2]))
        elif cmd == "/bekor":
            self.q("DELETE FROM pending WHERE tg_id=?", uid)
            self.safe_send(uid, "Bekor qilindi.")
        elif m.get("voice"):
            p = self.one("SELECT * FROM pending WHERE tg_id=? AND step='note' AND stage<>''", uid)
            if not p:
                self.safe_send(uid, "Avval lid kartochkasidagi bosqich tugmasini bosing.")
                return
            self.event(p["lead_id"], uid, "ovoz", "voice:" + m["voice"]["file_id"])
            self.handle_text(uid, "🎤 ovozli xulosa")
        elif text and not cmd:
            self.handle_text(uid, text)

    def group_reply(self, uid, m):
        """Superguruhda lid kartochkasiga "javob" qilib yozilgan gap shu lidning xulosasi bo'ladi."""
        card_id = (m.get("reply_to_message") or {}).get("message_id")
        lead = card_id and self.one("SELECT * FROM leads WHERE group_msg=?", card_id)
        voice = (m.get("voice") or {}).get("file_id")
        text = (m.get("text") or m.get("caption") or "").strip()[:500] or ("🎤 ovozli xulosa" if voice else "")
        if not lead or not text:
            return
        if notes.IZOH.fullmatch(text):  # "izoh/ ..." faqat izohni yozadi, bosqich o'zgarmaydi
            notes.rewrite_note(self, uid, text, lead)
            return
        if uid != self.cfg.owner_id and not (lead["operator_id"] == uid and
                                             self.one("SELECT 1 FROM operators WHERE tg_id=? AND approved=1", uid)):
            return
        lid = lead["id"]
        if voice:
            self.event(lid, uid, "ovoz", "voice:" + voice)
        if lead["stage"] in ("new", "noanswer"):
            when = (self.local() + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
            self.set_stage(lid, uid, "contacted", text, when.timestamp())
            done = f"✅ Lid #{lid} → {STAGES['contacted']}. Eslatma: {when:%d.%m %H:%M}"
        else:
            self.q("UPDATE leads SET note=?, dirty=1 WHERE id=?", text, lid)
            self.event(lid, uid, lead["stage"], text)
            done = f"✅ Lid #{lid}: xulosa saqlandi."
        self.q("DELETE FROM pending WHERE tg_id=? AND lead_id=?", uid, lid)
        self.safe_send(self.cfg.group_id, done, message_thread_id=lead["group_thread"])

    def state_summary(self):
        """Jurnal uchun sanoq: shaxsiy ma'lumotsiz."""
        count = lambda sql: {r[0]: r[1] for r in self.q(sql)}
        return (f"bosqich {count('SELECT stage, COUNT(*) FROM leads GROUP BY stage')}, "
                f"harakat {count('SELECT action, COUNT(*) FROM events GROUP BY action')}, "
                f"yarim qolgan {count('SELECT step, COUNT(*) FROM pending GROUP BY step')}")

    def handle_text(self, uid, text):
        p = self.one("SELECT * FROM pending WHERE tg_id=?", uid)
        if not p or p["step"] == "reason":
            self.safe_send(uid, "Avval lid kartochkasidagi tugmani bosing.")
            return
        # Sana yoki son o'rniga gap yozilsa, rahbarning gapi AI yordamchiga boradi: yarim qolgan lid uni yutmasin.
        answer_like = r"\d" if p["step"] == "money" else (
            r"ertaga|bugun|indin|soat|hafta|keyin|shanba|juma|эртага|бугун|соат|\bkun(i|ga|dan|da)?\b|\d[.:]\d")
        if (p["step"] in ("date", "money") and uid == self.cfg.owner_id and re.search(r"[^\W\d_]{4,}", text)
                and not re.search(answer_like, text.lower()) and self.ads and self.ads.agent):
            self.ads.agent.ask(text)
            what = "keyingi aloqa sanasi (<code>28.12 14:00</code>)" if p["step"] == "date" else \
                "kishi soni va komissiya (<code>2 70</code>)"
            self.safe_send(uid, f"Eslatma: lid #{p['lead_id']} uchun {what} hali yozilmagan. Kerak bo'lmasa /bekor")
            return
        lead = self.one("SELECT * FROM leads WHERE id=?", p["lead_id"])
        if lead["operator_id"] != uid and uid != self.cfg.owner_id:
            self.q("DELETE FROM pending WHERE tg_id=?", uid)
            self.safe_send(uid, "Bu lid boshqa operatorga o'tgan.")
            return
        if p["step"] == "thinking":
            self.safe_send(uid, "Oldingi izohni o'qiyapman, bir necha soniya.")
            return
        if p["step"] in ("choose", "choose_reason", "note") and self.ai and p["stage"] != "rejected" \
                and not text.startswith("🎤"):
            # izoh (yoki taklifdan keyin qayta yozilgan izoh): AI o'qib, bosqich tugmalarini beradi
            pressed = "" if p["step"] != "note" else p["stage"]
            self.q("UPDATE pending SET note=?, step='thinking' WHERE tg_id=?", text[:500], uid)
            self.safe_send(uid, "⏳ Izohni o'qiyapman…")
            self.spawn(lambda: notes.suggest(self, uid, p["lead_id"], pressed or p["stage"], text[:500]))
            return
        if p["step"] == "note" and not p["stage"]:
            self.safe_send(uid, "Avval lid kartochkasidagi bosqich tugmasini bosing.")
            return
        if p["step"] in ("choose", "choose_reason"):
            self.safe_send(uid, "Yuqoridagi tugmalardan birini bosing yoki /bekor.")
            return
        if p["step"] == "note":
            if p["stage"] in NEEDS_DATE:
                self.q("UPDATE pending SET note=?, step='date' WHERE tg_id=?", text[:500], uid)
                self.safe_send(uid, "Keyingi aloqa sanasi? Masalan: <code>28.12 14:00</code>")
                return
            if p["stage"] == "sold":
                self.q("UPDATE pending SET note=?, step='money' WHERE tg_id=?", text[:500], uid)
                self.safe_send(uid, "Necha kishi va jami komissiya, $? Masalan: <code>2 70</code>")
                return
            note, next_at = text[:500], None
        elif p["step"] == "money":
            m = re.fullmatch(r"\s*(\d{1,3})(?:\s*(?:ta|kishi)\b)?[,;]?\s+(\d+(?:[.,]\d+)?)\s*(?:\$|dollar)?\s*",
                             text.lower())
            persons, fee = (int(m[1]), float(m[2].replace(",", "."))) if m else (0, 0)
            if not persons or not fee:
                self.safe_send(uid, "Kishi soni va komissiyani yozing. Masalan: <code>2 70</code>")
                return
            self.q("UPDATE leads SET persons=?, amount=?, profit=? WHERE id=?", persons, fee, fee, p["lead_id"])
            note, next_at = p["note"], None
        else:
            note, next_at = p["note"], self.parse_when(text)
            if not next_at and (note or "").startswith("🎤"):
                # ovozdan keyin yozilgan gap izohning o'zi: yo'qolmasin
                if self.ai:
                    self.q("UPDATE pending SET note=?, step='thinking' WHERE tg_id=?", text[:500], uid)
                    self.safe_send(uid, "⏳ Izohni o'qiyapman…")
                    self.spawn(lambda: notes.suggest(self, uid, p["lead_id"], p["stage"], text[:500]))
                    return
                self.q("UPDATE pending SET note=? WHERE tg_id=?", text[:500], uid)
            if not next_at and self.ai:
                self.spawn(lambda: notes.date_from_sentence(self, uid, p["lead_id"], text[:300]))
                return
            if not next_at:
                self.safe_send(uid, f"Lid #{p['lead_id']}: sana tushunarsiz yoki o'tib ketgan. Masalan: <code>ertaga 10:00</code> yoki "
                               "<code>28.12 14:00</code>. Bekor qilish: /bekor")
                return
        self.set_stage(p["lead_id"], uid, p["stage"], note, next_at, p["reason"])
        self.q("DELETE FROM pending WHERE tg_id=?", uid)
        self.safe_send(uid, f"Saqlandi: lid #{p['lead_id']} → {STAGES[p['stage']]}")

    def setup_topics(self):
        for key, title in STAGES.items():
            if not self.kv("topic:" + key):
                topic = self.tg.call("createForumTopic", chat_id=self.cfg.group_id, name=title)
                self.kv("topic:" + key, topic["message_thread_id"])
        self.safe_send(self.cfg.group_id, "✅ Bosqich mavzulari tayyor.")

    # ---------- taymerlar ----------
    def tick(self):
        now = self.clock()
        if self.working():
            for lead in self.q("SELECT * FROM leads WHERE stage='new' AND operator_id IS NULL ORDER BY id"):
                if not self.assign(lead["id"]):
                    if self.kv("no_operator") != f"{self.local():%Y-%m-%d}":
                        self.kv("no_operator", f"{self.local():%Y-%m-%d}")
                        self.safe_send(self.cfg.owner_id, "⚠️ Lid bor, lekin ishda operator yo'q.")
                    break
            limit = now - self.cfg.accept_minutes * 60
            day_start = self.local().replace(hour=self.cfg.work_start, minute=0, second=0, microsecond=0).timestamp()
            for lead in self.q("SELECT * FROM leads WHERE stage='new' AND accepted IS NULL AND "
                               "operator_id IS NOT NULL"):
                # Kechqurun berilgan lid uchun taymer ertalabdan boshlanadi.
                if max(lead["assigned"] or 0, day_start) > limit:
                    continue
                old = lead["operator_id"]
                shift = self.one("SELECT COUNT(*) c FROM operators WHERE approved=1 AND on_shift=1")["c"]
                if lead["bounces"] < max(shift - 1, 1) and self.assign(lead["id"], exclude=old):
                    self.q("UPDATE leads SET bounces=bounces+1 WHERE id=?", lead["id"])
                    self.safe_send(old, f"Lid #{lead['id']} vaqtida qabul qilinmadi va boshqaga o'tdi.")
                    self.safe_send(self.cfg.owner_id, f"⚠️ Lid #{lead['id']}: {html.escape(self.op_name(old))} "
                                                      f"{self.cfg.accept_minutes} daqiqada qabul qilmadi.")
                    self.q("DELETE FROM pending WHERE tg_id=? AND lead_id=?", old, lead["id"])
                elif not lead["escalated"]:
                    self.q("UPDATE leads SET escalated=1 WHERE id=?", lead["id"])
                    self.safe_send(lead["operator_id"], f"⏰ Lid #{lead['id']} hali qabul qilinmadi.")
                    self.safe_send(self.cfg.owner_id, f"⚠️ Lid #{lead['id']} qabul qilinmadi, "
                                                      "o'rniga boshqa operator yo'q.")
            for lead in self.q("SELECT * FROM leads WHERE stage='rejected' AND next_at<=?", now):
                self.q("UPDATE leads SET next_at=NULL WHERE id=?", lead["id"])
                active = self.one("SELECT 1 FROM operators WHERE tg_id=? AND approved=1", lead["operator_id"])
                self.safe_send(lead["operator_id"] if active else self.cfg.owner_id,
                               "🔄 30 kun o'tdi, qayta ko'ring\n" + self.card(lead, True), self.buttons(lead))
            for lead in self.q("SELECT * FROM leads WHERE next_at<=? AND reminded=0 "
                               "AND stage NOT IN ('sold','rejected')", now + 7200):
                # Uchrashuv 2 soat oldin, qolganlari o'z vaqtida eslatiladi.
                if lead["stage"] != "willcome" and lead["next_at"] > now:
                    continue
                self.q("UPDATE leads SET reminded=1 WHERE id=?", lead["id"])
                self.safe_send(lead["operator_id"], "⏰ Eslatma\n" + self.card(lead, True), self.buttons(lead))
                if lead["repeat_days"]:  # "haftada bir eslatib tur": keyingi muddatga suriladi
                    again = lead["next_at"]
                    while again <= now + 7200:
                        again += lead["repeat_days"] * 86400
                    self.q("UPDATE leads SET next_at=?, reminded=0, escalated=0, dirty=1 WHERE id=?", again, lead["id"])
            for lead in self.q("SELECT * FROM leads WHERE next_at<? AND escalated=0 AND "
                               "stage NOT IN ('sold','rejected')", now - 3600):
                self.q("UPDATE leads SET escalated=1 WHERE id=?", lead["id"])
                self.safe_send(self.cfg.owner_id, f"⚠️ Lid #{lead['id']} muddati o'tdi "
                                                  f"({html.escape(self.op_name(lead['operator_id']))}).")
        today = f"{self.local():%Y-%m-%d}"
        if self.local().hour >= self.cfg.report_hour and self.kv("report") != today:
            if self.safe_send(self.cfg.owner_id, self.report()):
                self.kv("report", today)

    def report(self):
        start = self.local().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        new = self.one("SELECT COUNT(*) c FROM leads WHERE created>=?", start)["c"]
        lines = [f"<b>Hisobot {self.local():%d.%m}</b>", f"Bugun yangi lid: {new}", "", "<b>Bosqichlar (jami)</b>"]
        counts = dict(self.q("SELECT stage, COUNT(*) FROM leads GROUP BY stage"))
        lines += [f"{title}: {counts.get(k, 0)}" for k, title in STAGES.items()]
        lines += ["", "<b>Operatorlar</b> (olgan / sotgan / muddati o'tgan / o'rtacha qabul, daq)"]
        for r in self.q("SELECT o.name, COUNT(l.id) n, SUM(l.stage='sold') s, "
                        "SUM(l.next_at<? AND l.stage NOT IN ('sold','rejected')) late, "
                        "AVG(CASE WHEN l.meta_id NOT LIKE 'manual:%' THEN (l.accepted-l.assigned)/60.0 END) speed "
                        "FROM leads l JOIN operators o "
                        "ON o.tg_id=l.operator_id GROUP BY o.tg_id ORDER BY s DESC, n DESC", self.clock()):
            speed = "—" if r["speed"] is None else round(max(r["speed"], 0))
            lines.append(f"{html.escape(r['name'])}: {r['n']} / {r['s'] or 0} / {r['late'] or 0} / {speed}")
        lines += ["", "<b>Reklamalar</b> (lid / ofisga kelgan / sotuv)"]
        # "Ofisga kelgan" tarixdan sanaladi: lid keyin sotilsa ham yo'qolmaydi.
        for r in self.q("SELECT source, COUNT(*) n, SUM(EXISTS(SELECT 1 FROM events e WHERE e.lead_id=leads.id "
                        "AND e.action IN ('came','deposit','sold'))) c, SUM(stage='sold') s FROM leads "
                        "GROUP BY source ORDER BY s DESC, n DESC LIMIT 20"):
            lines.append(f"{html.escape(r['source'])}: {r['n']} / {r['c']} / {r['s']}")
        if self.ads and self.kv("campaign"):
            lines += ["", self.ads.roi(1), "", self.ads.roi(30)]
        return "\n".join(lines)

    # ---------- Meta zaxira so'rovi ----------
    def poll_meta(self):
        if not (self.cfg.page_token and self.cfg.page_id):
            return
        now = self.clock()
        since = float(self.kv("polled") or now - self.cfg.import_days * 86400)
        try:
            for raw in self.meta.recent(since - 900):
                if not self.kv("seen:" + str(raw["id"])):
                    self.add_lead(raw)
            self.kv("polled", now)
            self.kv("poll_fails", 0)
        except Exception as e:
            log.error("Meta so'rovi: %s", e)
            fails = int(self.kv("poll_fails") or 0) + 1
            self.kv("poll_fails", fails)
            today = f"{self.local():%Y-%m-%d}"
            if fails >= 3 and self.kv("poll_alert") != today:
                if self.safe_send(self.cfg.owner_id, "🚨 Meta bilan aloqa yo'q, lidlar kelmayotgan bo'lishi mumkin. "
                                                     "Token va ruxsatlarni tekshiring."):
                    self.kv("poll_alert", today)

    def run(self):
        log.info("holat: %s", self.state_summary())
        offset, last_poll = int(self.kv("offset") or 0), 0
        while True:
            try:
                updates = self.tg.call("getUpdates", offset=offset, timeout=5,
                                       allowed_updates=["message", "callback_query"])
                for u in updates:
                    offset = u["update_id"] + 1
                    self.kv("offset", offset)
                    try:
                        self.handle_update(u)
                    except Exception:
                        log.exception("update xatosi")
                if self.clock() - last_poll >= self.cfg.poll_minutes * 60:
                    last_poll = self.clock()
                    self.poll_meta()
                self.process_incoming()
                self.tick()
                self.sync_group()
                if self.ads:
                    self.ads.loop()
            except Exception:
                log.exception("asosiy sikl")
                time.sleep(5)


def make_server(app, port):
    cfg = app.cfg

    class Handler(BaseHTTPRequestHandler):
        def reply(self, code, body="ok"):
            self.send_response(code)
            self.end_headers()
            self.wfile.write(body.encode())

        def do_GET(self):
            url = urllib.parse.urlparse(self.path)
            q = urllib.parse.parse_qs(url.query)
            if url.path == "/webhook":
                token = q.get("hub.verify_token", [""])[0]
                if cfg.verify_token and hmac.compare_digest(token.encode(), cfg.verify_token.encode()):
                    return self.reply(200, q.get("hub.challenge", [""])[0])
                return self.reply(403, "no")
            if url.path in ("/dashboard", "/api/dashboard", "/manifest.webmanifest",
                            "/icon-180.png", "/icon-192.png", "/icon-512.png"):
                import dashboard
                return dashboard.serve(app, self, url)
            self.reply(200)

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            if self.path == "/api/login":
                import dashboard
                return dashboard.login(app, self)
            if self.path != "/webhook" or length > 1_000_000:
                return self.reply(404, "no")
            body = self.rfile.read(length)
            sign = "sha256=" + hmac.new(cfg.app_secret.encode(), body, hashlib.sha256).hexdigest()
            given = self.headers.get("X-Hub-Signature-256", "")
            if not cfg.app_secret or not hmac.compare_digest(sign.encode(), given.encode("latin-1")):
                return self.reply(403, "bad signature")
            try:
                for entry in json.loads(body).get("entry", []):
                    for ch in entry.get("changes", []):
                        if ch.get("field") == "leadgen":
                            app.enqueue(ch["value"]["leadgen_id"])
            except (ValueError, KeyError, TypeError):
                return self.reply(400, "bad body")
            self.reply(200)

        def log_message(self, *args):
            pass

    return ThreadingHTTPServer(("0.0.0.0", port), Handler)


def attach_targetolog(app):
    from targetolog import Marketing, Targetolog
    advisor = None
    if os.environ.get("ANTHROPIC_API_KEY"):
        try:
            from advisor import Advisor
            advisor = Advisor(lambda text: app.safe_send(app.cfg.owner_id, text))
        except ImportError:
            log.warning("anthropic kutubxonasi yo'q, AI tahlil o'chiq")
    writer = None
    if os.environ.get("GEMINI_API_KEY"):
        from copywriter import GeminiCopywriter
        writer = GeminiCopywriter(os.environ["GEMINI_API_KEY"],
                                  os.environ.get("GEMINI_MODEL") or "gemini-3.8-flash")
    elif advisor:
        from copywriter import Copywriter
        writer = Copywriter()
    app.ads = Targetolog(app, Marketing(app.cfg), advisor, writer)
    app.ads.set_commands()
    if os.environ.get("GEMINI_API_KEY"):
        from agent import Agent, Gemini
        app.ads.agent = Agent(app.ads, Gemini(os.environ["GEMINI_API_KEY"],
                                              os.environ.get("GEMINI_MODEL") or "gemini-3.8-flash"))
        app.ai = Gemini(os.environ["GEMINI_API_KEY"], os.environ.get("GEMINI_MODEL") or "gemini-3.8-flash",
                        fast="gemini-3.1-flash-lite")


def load_env(path=os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")):
    """.env faylidagi KEY=VALUE qatorlari; tizim o'zgaruvchisi ustun turadi."""
    if os.path.exists(path):
        with open(path, encoding="utf-8-sig") as f:
            for line in f:
                key, sep, value = line.strip().partition("=")
                if sep and not key.startswith("#") and value.strip():
                    os.environ.setdefault(key.strip(), value.strip().strip('"'))


def main():
    load_env()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg = Config(os.environ)
    if not cfg.tg_token or not cfg.owner_id:
        if os.environ.get("RAILWAY_ENVIRONMENT"):  # server yiqilmasin: diskka fayl ko'chirish mumkin bo'lsin
            log.warning("TG_BOT_TOKEN va OWNER_ID hali qo'yilmagan, kutyapman")
            threading.Event().wait()
        raise SystemExit("TG_BOT_TOKEN va OWNER_ID kerak (README.md ni o'qing)")
    app = App(cfg, Telegram(cfg.tg_token), Meta(cfg))
    if os.environ.get("TARGETOLOG") == "1":  # 3-bosqichdan boshlab yoqiladi
        attach_targetolog(app)
    if cfg.app_secret or cfg.dash_url:  # boshqaruv paneli va (bo'lsa) Meta webhook
        server = make_server(app, cfg.port)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        log.info("veb server port %s", cfg.port)
    try:
        me = app.tg.call("getMe")
    except (RuntimeError, OSError) as e:
        raise SystemExit(f"Telegramga ulanib bo'lmadi: tokenni va internetni tekshiring. ({str(e)[:200]})")
    log.info("bot ishga tushdi: @%s. To'xtatish: Ctrl+C", me.get("username"))
    app.run()


if __name__ == "__main__":
    main()
