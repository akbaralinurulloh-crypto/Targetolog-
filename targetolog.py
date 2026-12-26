"""AI targetolog: kreativ qabul qilish, Meta'da reklama yoqish, qoidalar, retargeting, ROI/ROMI.

Pul sarflanadigan har bir qadam (yoqish, byudjet oshirish, retargeting) rahbar tugmasi bilan tasdiqlanadi.
Agent o'zi faqat o'chiradi va tasdiqlangan byudjet ichida navbatdagi kreativni yoqadi.
"""
import html
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import timedelta

log = logging.getLogger("targetolog")

MAX_ACTIVE = 5
BOT_FILE_LIMIT = 20 * 1024 * 1024  # Telegram botlari bundan katta faylni yuklab ololmaydi
VIDEO_EXT, IMAGE_EXT = (".mp4", ".mov", ".m4v"), (".jpg", ".jpeg", ".png")
VIDEO_LIMIT, IMAGE_LIMIT = 4 * 1024 ** 3, 30 * 1024 * 1024  # Meta chegaralari
BAD_REASONS = ("mistake", "wrong", "silent")
CAPI_EVENTS = {"willcome": "Ofisga keladi", "came": "Ofisga keldi", "sold": "Sotildi"}
DRIVE_LINK = re.compile(r"https://(?:drive|docs)\.google\.com/\S+")

SCHEMA = """
CREATE TABLE IF NOT EXISTS creatives(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, path TEXT, caption TEXT,
  status TEXT DEFAULT 'queued', reason TEXT, video_id TEXT, image_hash TEXT, meta_creative TEXT, started REAL);
CREATE TABLE IF NOT EXISTS ads(ad_id TEXT PRIMARY KEY, creative INT, kind TEXT, active INT DEFAULT 1);
CREATE TABLE IF NOT EXISTS spend(day TEXT, ad_id TEXT, amount REAL, PRIMARY KEY(day, ad_id));
CREATE TABLE IF NOT EXISTS costs(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, amount REAL, note TEXT);
CREATE TABLE IF NOT EXISTS capi(id INTEGER PRIMARY KEY AUTOINCREMENT, meta_id TEXT, name TEXT, ts REAL,
  sent INT DEFAULT 0, attempts INT DEFAULT 0, UNIQUE(meta_id, name));
"""


def pct(gain, cost):
    return "—" if not cost else f"{gain / cost * 100:+.0f}%"


class Marketing:
    """Meta Marketing API (faqat kerakli chaqiruvlar)."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.account = "act_" + cfg.ad_account.replace("act_", "")

    def _open(self, req):
        try:
            with urllib.request.urlopen(req, timeout=180) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"Meta: {e.code} {e.read().decode(errors='replace')[:400]}") from None

    def get(self, path, token=None, **params):
        url = f"{self.cfg.graph}/{path}?" + urllib.parse.urlencode(
            {k: v if isinstance(v, str) else json.dumps(v) for k, v in params.items()})
        return self._open(urllib.request.Request(
            url, headers={"Authorization": "Bearer " + (token or self.cfg.ads_token)}))

    def post(self, path, token=None, files=None, base=None, **params):
        data = {k: v if isinstance(v, str) else json.dumps(v) for k, v in params.items()}
        headers = {"Authorization": "Bearer " + (token or self.cfg.ads_token)}
        if files:
            mark = uuid.uuid4().hex
            body = b""
            for k, v in data.items():
                body += f'--{mark}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
            for k, (name, content) in files.items():
                body += (f'--{mark}\r\nContent-Disposition: form-data; name="{k}"; filename="{name}"\r\n'
                         f'Content-Type: application/octet-stream\r\n\r\n').encode() + content + b"\r\n"
            body += f"--{mark}--\r\n".encode()
            headers["Content-Type"] = "multipart/form-data; boundary=" + mark
        else:
            body = urllib.parse.urlencode(data).encode()
        return self._open(urllib.request.Request(f"{base or self.cfg.graph}/{path}", data=body, headers=headers))

    def upload_video(self, path):
        """Katta videoni qismlab yuklaydi (start, transfer, finish). Butun fayl xotiraga olinmaydi."""
        base = self.cfg.graph.replace("//graph.", "//graph-video.")
        edge = f"{self.account}/advideos"
        s = self.post(edge, base=base, upload_phase="start", file_size=str(os.path.getsize(path)))
        session, video = s["upload_session_id"], s["video_id"]
        start, end = int(s["start_offset"]), int(s["end_offset"])
        with open(path, "rb") as f:
            while start < end:
                f.seek(start)
                chunk = f.read(end - start)
                for attempt in range(3):
                    try:
                        r = self.post(edge, base=base, upload_phase="transfer", upload_session_id=session,
                                      start_offset=str(start), files={"video_file_chunk": ("chunk", chunk)})
                        break
                    except (RuntimeError, OSError):
                        if attempt == 2:
                            raise
                        time.sleep(5 * (attempt + 1))
                start, end = int(r["start_offset"]), int(r["end_offset"])
        self.post(edge, base=base, upload_phase="finish", upload_session_id=session, title=os.path.basename(path))
        return video

    def pages(self, path, **params):
        res = self.get(path, **params)
        while True:
            yield from res.get("data", [])
            url = res.get("paging", {}).get("next")
            if not url:
                return
            res = self._open(urllib.request.Request(url, headers={"Authorization": "Bearer " + self.cfg.ads_token}))


class Targetolog:
    def __init__(self, app, api, advisor=None, writer=None):
        self.app, self.cfg, self.api, self.advisor, self.writer = app, app.cfg, api, advisor, writer
        app.db.executescript(SCHEMA)
        have = {r["name"] for r in app.db.execute("PRAGMA table_info(creatives)")}
        for name in ("brief", "headline", "variants"):
            if name not in have:
                app.db.execute(f"ALTER TABLE creatives ADD COLUMN {name} TEXT DEFAULT ''")
        self.uploads, self.writing, self.sizes = {}, {}, {}
        self.fetching, self.agent = {}, None
        self.open_url = lambda url: urllib.request.urlopen(url, timeout=120)
        self.spawn = lambda work: threading.Thread(target=work, daemon=True).start()
        self.files = self.cfg.creatives_dir
        self.last = {}

    # ---------- yordamchi ----------
    def num(self, key, default=0.0):
        v = self.app.kv(key)
        return float(v) if v not in (None, "") else default

    def tell(self, text, buttons=None):
        self.app.safe_send(self.cfg.owner_id, text, buttons)

    def alert(self, key, text):
        """Bir xil ogohlantirish kuniga bir marta."""
        day = f"{self.app.local():%Y-%m-%d}"
        if self.app.kv("alert:" + key) != day:
            self.app.kv("alert:" + key, day)
            self.tell(text)

    def every(self, key, seconds):
        now = self.app.clock()
        if now - self.last.get(key, 0) < seconds:
            return False
        self.last[key] = now
        return True

    # ---------- kunlik qat'iy chegara ----------
    def guard_day(self):
        """Meta kunlik byudjetni 75% gacha oshirib sarflaydi. Bu yerda chegaraga yetganda hamma faol
        kampaniya to'xtatiladi va ertasi kuni faqat shu to'xtatilganlari qayta yoqiladi."""
        limit = self.num("budget") or self.cfg.day_limit
        if not limit:
            return
        today = f"{self.app.local():%Y-%m-%d}"
        held = json.loads(self.app.kv("held") or "null")
        if held and held["day"] != today:
            for one in list(held["ids"]):
                self.api.post(one, status="ACTIVE")
                held["ids"].remove(one)
                self.app.kv("held", json.dumps(held))  # xato bo'lsa qolgani keyin yoqiladi
            self.app.kv("held", "null")
            self.tell("▶️ Yangi kun: reklama qayta yoqildi.")
            held = None
        rows = self.api.get(f"{self.api.account}/insights", fields="spend",
                            time_range={"since": today, "until": today}).get("data", [])
        spent = float(rows[0].get("spend", 0)) if rows else 0
        if spent < limit - min(1.0, limit / 10):  # Meta raqami kechikadi: biroz oldinroq to'xtaydi
            return
        found = self.api.get(f"{self.api.account}/campaigns", fields="effective_status", limit="100")
        active = [c["id"] for c in found.get("data", []) if c.get("effective_status") == "ACTIVE"]
        if not active:
            return
        ids = list(dict.fromkeys((held or {}).get("ids", []) + active))
        self.app.kv("held", json.dumps({"day": today, "ids": ids}))
        for one in active:
            self.api.post(one, status="PAUSED")
        self.tell(f"⏸ Bugun {spent:.2f}$ sarflandi, chegara {limit:g}$. Reklama ertagacha to'xtatildi, "
                  "yarim tundan keyin o'zi yoqiladi. Butunlay to'xtatish: /stop")

    # ---------- rahbar buyruqlari ----------
    def on_message(self, m):
        """Rahbarning reklama buyruqlari va kreativlari. Tushunsa True qaytaradi."""
        if m.get("from", {}).get("id") != self.cfg.owner_id or m.get("chat", {}).get("type") != "private":
            return False
        if any(k in m for k in ("video", "photo", "document")):
            self.add_creative(m)
            return True
        text = (m.get("text") or "").strip()
        if DRIVE_LINK.search(text):
            self.fetch_drive(text)
            return True
        cmd, _, arg = text.partition(" ")
        handler = {"/menu": self.cmd_menu, "/videolar": self.cmd_videos, "/hisobot": self.cmd_report,
                   "/byudjet": self.cmd_budget, "/narx": self.cmd_target, "/reklama": self.cmd_launch,
                   "/stop": self.cmd_stop, "/kreativlar": self.cmd_creatives, "/roi": self.cmd_roi,
                   "/xarajat": self.cmd_cost, "/tahlil": self.cmd_analyze,
                   "/izoh": self.cmd_brief, "/matn": self.cmd_text}.get(cmd)
        if not handler:
            return self.plain_note(m["from"]["id"], text)
        handler(arg.strip())
        return True

    def plain_note(self, uid, text):
        """Buyruqsiz matn: lid xulosasi kutilmayotgan bo'lsa, matnsiz kreativning izohi deb olinadi."""
        if not text or text.startswith("/") or self.app.one("SELECT 1 FROM pending WHERE tg_id=?", uid):
            return False
        c = self.app.one("SELECT id FROM creatives WHERE status='draft' AND variants='' AND brief='' ORDER BY id DESC")
        if not c or c["id"] in self.writing or (self.agent and getattr(self.writer, "watches_video", False)):
            if not self.agent:
                return False
            self.agent.ask(text)
            return True
        self.app.q("UPDATE creatives SET brief=? WHERE id=?", text[:2000], c["id"])
        self.write_copy(c["id"])
        return True

    def parse_money(self, text):
        try:
            v = float(text.replace(",", ".").replace("$", ""))
        except ValueError:
            return None
        return v if 0 < v < 1_000_000 else None

    def cmd_budget(self, arg):
        v = self.parse_money(arg)
        if v is None:
            return self.tell(f"Kunlik byudjet: {self.num('budget'):g}$. O'zgartirish: <code>/byudjet 20</code>")
        if not 2 <= v <= self.cfg.max_budget:
            return self.tell(f"Byudjet 2$ dan {self.cfg.max_budget:g}$ gacha bo'lsin (MAX_DAILY_BUDGET).")
        if self.app.kv("ads_on") == "1" and v > self.num("budget"):
            self.app.kv("raise_offer", f"{v:g}")
            return self.tell(f"Kunlik byudjet {self.num('budget'):g}$ → {v:g}$. Tasdiqlaysizmi?",
                             [[("✅ Ha, oshirilsin", f"ad:budget:{v:g}"), ("Yo'q", "ad:no")]])
        self.set_budget(v)

    def set_budget(self, v):
        self.app.kv("budget", v)
        self.app.kv("budget_dirty", 1)
        self.tell(f"Kunlik byudjet: {v:g}$")

    def cmd_target(self, arg):
        v = self.parse_money(arg)
        if v is None:
            return self.tell(f"Bitta lid uchun maqbul narx (T): {self.num('target'):g}$. "
                             "O'zgartirish: <code>/narx 2.5</code>")
        self.app.kv("target", v)
        self.tell(f"Maqbul lid narxi: {v:g}$")

    def missing(self):
        need = {"META_AD_ACCOUNT_ID": self.cfg.ad_account, "META_ADS_TOKEN": self.cfg.ads_token,
                "META_PAGE_ID": self.cfg.page_id, "META_PAGE_TOKEN": self.cfg.page_token,
                "PRIVACY_URL": self.cfg.privacy_url}
        if self.cfg.form_id:
            del need["PRIVACY_URL"]  # tayyor formada siyosat havolasi bor
        if self.cfg.campaign_id:
            need["META_ADSET_ID"] = self.cfg.adset_id
        out = [k for k, v in need.items() if not v]
        if not self.num("budget"):
            out.append("/byudjet")
        if not self.num("target"):
            out.append("/narx")
        if not self.app.one("SELECT 1 FROM creatives WHERE status IN ('queued','active')"):
            out.append("kreativ (video yoki rasm yuboring)")
        return out

    def cmd_launch(self, arg):
        miss = self.missing()
        if miss:
            return self.tell("Yoqish uchun yetishmayapti: " + ", ".join(miss))
        n = self.app.one("SELECT COUNT(*) c FROM creatives WHERE status IN ('queued','active')")["c"]
        self.app.kv("launch_offer", 1)
        self.tell(f"<b>Reklama rejasi</b>\nByudjet: {self.num('budget'):g}$/kun\nMaqbul lid: {self.num('target'):g}$\n"
                  + (f"Mavjud kampaniyaga qo'shiladi (hudud va auditoriya o'zgarmaydi)\n" if self.cfg.campaign_id
                     else f"Hudud: {', '.join(self.cfg.countries)}, yosh {self.cfg.age_min}–{self.cfg.age_max}\n") +
                  f"Kreativlar: {n} ta (bir vaqtda {min(n, MAX_ACTIVE)})\n\nTasdiqlasangiz pul sarflana boshlaydi.",
                  [[("✅ Tasdiqlash va yoqish", "ad:launch"), ("Bekor", "ad:no")]])

    def cmd_stop(self, arg):
        self.app.kv("ads_on", 0)
        self.app.kv("launch_offer", 0)
        self.app.kv("raise_offer", "")
        self.app.kv("need_pause", 1)
        self.app.kv("held", "null")  # /stop dan keyin ertaga o'zi yoqilmasin
        self.apply_pause()
        if self.app.kv("need_pause") == "1":
            self.tell("⚠️ Meta'da to'xtatib bo'lmadi, qayta urinaman. Ads Manager'da ham tekshiring!")
        else:
            self.tell("⛔️ Barcha reklama to'xtatildi. Qayta yoqish: /reklama")

    # ---------- telefon menyusi ----------
    def cmd_menu(self, arg):
        self.tell("<b>Boshqaruv</b>\nYangi kreativ: video yoki rasmni shu chatga yuboring.",
                  [[("🎬 Videolar", "ad:menu:videos"), ("📊 ROI / ROMI", "ad:menu:roi")],
                   [("📈 Kreativlar natijasi", "ad:menu:stats"), ("💰 Byudjet", "ad:menu:budget")],
                   [("🧠 Tahlil", "ad:menu:analyze"), ("⛔️ Hammasini to'xtatish", "ad:menu:stop")]])

    def cmd_report(self, arg):
        from agent import REPORT
        if not self.agent:
            return self.tell("AI agent o'chiq: GEMINI_API_KEY kerak.")
        self.tell("Hisobot tayyorlayapman…")
        self.agent.ask(REPORT, remember=False)

    def extra_campaigns(self):
        """Agent ochgan qo'shimcha kampaniyalar: [[campaign, adset], ...]."""
        return json.loads(self.app.kv("extra") or "[]")

    def live_ads(self):
        """Meta'dagi haqiqiy holat (botning bazasidan emas)."""
        adset = self.app.kv("adset") or self.cfg.adset_id
        adsets = ([adset] if adset else []) + [a for _, a in self.extra_campaigns()]
        ads = []
        for one in adsets:
            ads += self.api.get(f"{one}/ads", fields="name,status,effective_status", limit="50").get("data", [])
        return sorted(ads, key=lambda a: a.get("name", ""))

    def cmd_videos(self, arg):
        ads = self.live_ads()
        if not ads:
            return self.tell("Meta'da hali e'lon yo'q.")
        shown = {"ACTIVE": "✅ ishlayapti", "PAUSED": "⛔️ o'chiq", "PENDING_REVIEW": "🟡 ko'rikda",
                 "IN_PROCESS": "🟡 tayyorlanyapti", "DISAPPROVED": "❌ rad etilgan", "WITH_ISSUES": "⚠️ xato bor",
                 "CAMPAIGN_PAUSED": "⏸ kampaniya to'xtatilgan", "ADSET_PAUSED": "⏸ guruh to'xtatilgan"}
        lines, buttons = [], []
        for i, a in enumerate(ads, 1):
            state = a.get("effective_status", "")
            lines.append(f"{i}. {html.escape(a['name'][:45])}\n    {shown.get(state, state)}")
            on = a.get("status") == "ACTIVE"
            buttons.append([(f"{'⛔️ O‘chirish' if on else '▶️ Yoqish'}: {a['name'][:24]}",
                             f"ad:{'off' if on else 'on'}:{a['id']}")])
        self.tell("<b>Videolar</b>\n" + "\n".join(lines), buttons)

    def switch_ad(self, ad_id, on):
        ad = next((a for a in self.live_ads() if a["id"] == ad_id), None)
        if not ad:
            return "Tugma eskirgan."
        self.api.post(ad_id, status="ACTIVE" if on else "PAUSED")
        row = self.app.one("SELECT creative FROM ads WHERE ad_id=?", ad_id)
        if row:
            self.app.q("UPDATE ads SET active=? WHERE ad_id=?", int(on), ad_id)
            if on:
                self.app.q("UPDATE creatives SET status='active', reason=NULL, started=? WHERE id=?",
                           self.app.clock(), row["creative"])
            else:
                self.app.q("UPDATE creatives SET status='stopped', reason='rahbar o‘chirdi' WHERE id=?",
                           row["creative"])
        self.tell(f"{'▶️ Yoqildi' if on else '⛔️ O‘chirildi'}: {html.escape(ad['name'][:60])}")
        return "Bajarildi"

    def menu_button(self, what):
        if what == "stop":
            self.tell("Barcha reklama to'xtatilsinmi?",
                      [[("⛔️ Ha, to'xtat", "ad:stopall"), ("Yo'q", "ad:no")]])
        else:
            {"videos": self.cmd_videos, "roi": self.cmd_roi, "stats": self.cmd_creatives,
             "budget": self.cmd_budget, "analyze": self.cmd_analyze}[what]("")
        return "Tayyor"

    def set_commands(self):
        """Telefondagi "Menu" tugmasi uchun buyruqlar ro'yxati."""
        commands = [("menu", "Boshqaruv tugmalari"), ("hisobot", "AI targetolog hisoboti"), ("videolar", "Videolarni yoqish / o'chirish"),
                    ("kreativlar", "Har videoning natijasi"), ("roi", "ROI va ROMI"), ("byudjet", "Kunlik byudjet"),
                    ("tahlil", "AI tahlil"), ("stop", "Hamma reklamani to'xtatish")]
        try:
            self.app.tg.call("setMyCommands", commands=[{"command": c, "description": d} for c, d in commands],
                             scope={"type": "chat", "chat_id": self.cfg.owner_id})
        except Exception as e:
            log.warning("buyruqlar ro'yxati: %s", e)

    def apply_pause(self):
        campaign = self.app.kv("campaign") or self.cfg.campaign_id
        try:
            for one in ([campaign] if campaign else []) + [c for c, _ in self.extra_campaigns()]:
                self.api.post(one, status="PAUSED")
            self.app.kv("need_pause", 0)
        except Exception as e:
            log.error("to'xtatish: %s", e)

    def cmd_creatives(self, arg):
        rows = self.app.q("SELECT * FROM creatives ORDER BY id")
        if not rows:
            return self.tell("Kreativ yo'q. Video yoki rasmni reklama matni (izoh) bilan yuboring.")
        stats = self.stats(0)
        names = {"draft": "matn kutilmoqda", "queued": "navbatda", "active": "ishlayapti", "stopped": "o'chirilgan"}
        lines = []
        for r in rows[-20:]:
            s = stats.get(r["id"], {})
            cpl = f"{s['spend'] / s['leads']:.2f}$" if s.get("leads") else "—"
            lines.append(f"#{r['id']} {names[r['status']]}: sarf {s.get('spend', 0):.1f}$, lid {s.get('leads', 0)} "
                         f"(narx {cpl}), ofis {s.get('office', 0)}, sotuv {s.get('sold', 0)}, "
                         f"ROMI {pct(s.get('profit', 0) - s.get('spend', 0), s.get('spend', 0))}"
                         + (f"\n   {html.escape(r['reason'])}" if r["reason"] else ""))
        self.tell("\n".join(lines))

    def cmd_cost(self, arg):
        amount, _, note = arg.partition(" ")
        v = self.parse_money(amount)
        if v is None:
            return self.tell("Reklamadan tashqari xarajat: <code>/xarajat 300 operator oyligi</code>")
        self.app.q("INSERT INTO costs(ts,amount,note) VALUES(?,?,?)", self.app.clock(), v, note[:100])
        self.tell(f"Yozildi: {v:g}$ {html.escape(note[:100])}")

    def cmd_roi(self, arg):
        days = int(arg) if arg.isdigit() else 30
        self.tell(self.roi(days))

    # ---------- kreativ ----------
    def add_creative(self, m):
        doc = m.get("document")
        if m.get("video"):
            kind, f, ext = "video", m["video"], ".mp4"
        elif m.get("photo"):
            kind, f, ext = "image", m["photo"][-1], ".jpg"
        elif doc and str(doc.get("mime_type", "")).startswith(("video/", "image/")):
            kind, f = doc["mime_type"].split("/")[0], doc
            ext = ".mp4" if kind == "video" else ".png" if "png" in doc["mime_type"] else ".jpg"
        else:
            return self.tell("Faqat video yoki rasm yuboring.")
        caption = (m.get("caption") or "").strip()
        if not caption and not (kind == "video" and getattr(self.writer, "watches_video", False)):
            return self.tell("Izoh yo'q. Faylni nima haqida ekanini yozib qayta yuboring.")
        if f.get("file_size", 0) > BOT_FILE_LIMIT:
            return self.tell("Fayl 20 MB dan katta, Telegram botga bermaydi. Sifatini tushirmang: Google Drive'ga "
                             "yuklang, \"Havolasi bor har kim\" ruxsatini bering va havolani shu yerga yuboring "
                             "(yoniga izoh yozsangiz ham bo'ladi).")
        try:
            content = self.app.tg.download(f["file_id"])
        except Exception as e:
            log.error("fayl yuklanmadi: %s", e)
            return self.tell("Faylni Telegram'dan olib bo'lmadi, qayta yuboring.")
        os.makedirs(self.files, exist_ok=True)
        path = os.path.join(self.files, uuid.uuid4().hex + ext)
        with open(path, "wb") as out:
            out.write(content)
        cid = self.register(kind, path, caption)
        self.write_copy(cid)
        if self.advisor:
            image = content if kind == "image" else None
            thumb = f.get("thumbnail") or f.get("thumb")
            if kind == "video" and thumb:
                try:
                    image = self.app.tg.download(thumb["file_id"])
                except Exception as e:
                    log.warning("muqova: %s", e)
            self.advisor.review(cid, kind, caption, image, ext if kind == "image" else ".jpg")

    def fetch_drive(self, text):
        """Katta video: Google Drive havolasi (havolasi borlarga ochiq). Faqat Drive'dan yuklanadi."""
        link = DRIVE_LINK.search(text)
        found = re.search(r"(?:/d/|[?&]id=)([A-Za-z0-9_-]{20,})", link.group(0))
        if not found:
            return self.tell("Havoladan faylni topa olmadim. Faylning o'zini \"Ulashish\" havolasi kerak (papka emas).")
        file_id, brief = found.group(1), text.replace(link.group(0), "").strip()
        if file_id in self.fetching:
            return self.tell("Bu fayl allaqachon yuklanyapti.")
        job = self.fetching[file_id] = {"brief": brief}
        os.makedirs(self.files, exist_ok=True)
        part = os.path.join(self.files, uuid.uuid4().hex + ".part")
        url = f"https://drive.usercontent.google.com/download?id={file_id}&export=download&confirm=t"

        def work():
            try:
                with self.open_url(url) as r:
                    name = re.search(r'filename="([^"]+)"', r.headers.get("Content-Disposition") or "")
                    ext = os.path.splitext(name.group(1))[1].lower() if name else ""
                    if ext not in VIDEO_EXT + IMAGE_EXT:
                        raise ValueError("video yoki rasm kelmadi. Drive'da \"Havolasi bor har kim\" ruxsatini bering")
                    limit, size = VIDEO_LIMIT if ext in VIDEO_EXT else IMAGE_LIMIT, 0
                    with open(part, "wb") as out:
                        while chunk := r.read(1 << 20):
                            size += len(chunk)
                            if size > limit:
                                raise ValueError("fayl Meta chegarasidan katta")
                            out.write(chunk)
                job.update(ext=ext, size=size, part=part)
            except Exception as e:
                if os.path.exists(part):
                    os.remove(part)
                job["error"] = str(e)

        self.tell("⬇️ Drive'dan yuklab olyapman...")
        self.spawn(work)
        self.deliver_files()

    def deliver_files(self):
        for file_id, job in list(self.fetching.items()):
            if "error" in job:
                del self.fetching[file_id]
                self.tell(f"⚠️ Yuklab bo'lmadi: {html.escape(job['error'][:300])}")
            elif "part" in job:
                del self.fetching[file_id]
                path = job["part"][:-len(".part")] + job["ext"]
                os.replace(job["part"], path)
                kind = "video" if job["ext"] in VIDEO_EXT else "image"
                cid = self.register(kind, path, job["brief"])
                self.tell(f"📁 Kreativ #{cid} qabul qilindi ({job['size'] / 1024 ** 2:.0f} MB).")
                if job["brief"] or (kind == "video" and getattr(self.writer, "watches_video", False)):
                    self.write_copy(cid)
                else:
                    self.tell(f"Nima haqida ekanini yozing: <code>/izoh {cid} ...</code>")

    def register(self, kind, path, brief):
        self.app.q("INSERT INTO creatives(kind,path,caption,brief,status) VALUES(?,?,'',?,'draft')",
                   kind, path, brief[:2000])
        return self.app.one("SELECT MAX(id) i FROM creatives")["i"]

    def scan_folder(self):
        """creatives papkasiga qo'lda tashlangan fayllar (hajmi 20 MB dan katta bo'lsa ham)."""
        if not os.path.isdir(self.files):
            return
        for name in sorted(os.listdir(self.files)):
            stem, ext = os.path.splitext(name)
            ext = ext.lower()
            if ext not in VIDEO_EXT + IMAGE_EXT:
                continue
            path = os.path.join(self.files, name)
            note = os.path.join(self.files, stem + ".txt")
            brief = ""
            if os.path.exists(note):
                with open(note, encoding="utf-8-sig", errors="replace") as f:
                    brief = f.read().strip()
            known = self.app.one("SELECT id, status, brief FROM creatives WHERE path=?", path)
            if known:
                if known["status"] == "draft" and not known["brief"] and brief:
                    self.app.q("UPDATE creatives SET brief=? WHERE id=?", brief[:2000], known["id"])
                    self.write_copy(known["id"])
                continue
            size = os.path.getsize(path)
            if not size or self.sizes.get(path) != size:  # hali nusxalanayotgan bo'lishi mumkin
                self.sizes[path] = size
                continue
            kind = "video" if ext in VIDEO_EXT else "image"
            if size > (VIDEO_LIMIT if kind == "video" else IMAGE_LIMIT):
                self.alert("big" + name, f"⚠️ {html.escape(name)} Meta chegarasidan katta.")
                continue
            cid = self.register(kind, path, brief)
            found = f"📁 Kreativ #{cid}: {html.escape(name)} ({size / 1024 ** 2:.0f} MB) qabul qilindi."
            if brief or (kind == "video" and getattr(self.writer, "watches_video", False)):
                self.tell(found)
                self.write_copy(cid)
            else:
                self.tell(found + f"\nNima haqida ekanini yozing: <code>/izoh {cid} ...</code>")

    def draft(self, arg):
        number, _, text = arg.partition(" ")
        c = number.isdigit() and self.app.one("SELECT * FROM creatives WHERE id=? AND status='draft'", int(number))
        return c or None, text.strip()

    def cmd_brief(self, arg):
        c, text = self.draft(arg)
        if not c or not text:
            return self.tell("Masalan: <code>/izoh 3 Makkadagi mehmonxona haqida</code>")
        self.app.q("UPDATE creatives SET brief=? WHERE id=?", text[:2000], c["id"])
        self.write_copy(c["id"])

    def cmd_text(self, arg):
        c, text = self.draft(arg)
        if not c or not text:
            return self.tell("Tayyor matnni o'zingiz berish: <code>/matn 3 reklama matni</code>")
        self.app.q("UPDATE creatives SET caption=?, status='queued' WHERE id=?", text[:2000], c["id"])
        self.tell(f"Kreativ #{c['id']} navbatga qo'shildi.")

    def write_copy(self, cid):
        c = self.app.one("SELECT * FROM creatives WHERE id=?", cid)
        video = c["path"] if c["kind"] == "video" and getattr(self.writer, "watches_video", False) \
            and os.path.exists(c["path"]) else None
        if not c["brief"] and not video:
            return
        if not self.writer:
            return self.tell(f"Kreativ #{cid} saqlandi. Kopirayter uchun AI kaliti (GEMINI_API_KEY yoki ANTHROPIC_API_KEY) yo'q. "
                             f"Matnni o'zingiz bering: <code>/matn {cid} ...</code>")
        if cid in self.writing:
            return
        job = self.writing[cid] = {}
        facts = ""
        sheet = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mahsulot.md")
        if os.path.exists(sheet):
            with open(sheet, encoding="utf-8-sig") as f:
                facts = f.read()
        image = None
        if c["kind"] == "image" and os.path.getsize(c["path"]) < 5 * 1024 * 1024 and c["path"].lower().endswith(
                (".jpg", ".jpeg")):
            with open(c["path"], "rb") as f:
                image = f.read()
        brief = c["brief"]

        def work():
            try:
                if video:
                    try:
                        job["variants"] = self.writer.write(brief, facts, video=video)
                        return
                    except Exception as e:
                        if not brief:
                            raise
                        log.warning("videoni ko'rib bo'lmadi, izohdan yoziladi: %s", e)
                        job["note"] = True
                job["variants"] = self.writer.write(brief, facts, image)
            except Exception as e:
                job["error"] = str(e)

        self.tell(f"✍️ Kreativ #{cid}: " + ("videoni ko'rib, matn yozyapman (1–3 daqiqa)..." if video
                                              else "matn yozyapman..."))
        self.spawn(work)
        self.deliver_copy()

    def deliver_copy(self):
        for cid, job in list(self.writing.items()):
            if "error" in job:
                del self.writing[cid]
                self.tell(f"⚠️ Kreativ #{cid} matni yozilmadi: {html.escape(job['error'][:300])}\n"
                          f"Qayta urinish: <code>/izoh {cid} ...</code>")
            elif "variants" in job:
                del self.writing[cid]
                self.app.q("UPDATE creatives SET variants=? WHERE id=?",
                           json.dumps(job["variants"], ensure_ascii=False), cid)
                parts = [f"<b>{i}. {html.escape(v['sarlavha'])}</b>\n{html.escape(v['trigger'])}\n\n"
                         f"{html.escape(v['matn'])}" for i, v in enumerate(job["variants"], 1)]
                buttons = [[(str(i), f"ad:copy:{cid}:{i}") for i in range(1, len(parts) + 1)],
                           [("Qayta yozish", f"ad:rewrite:{cid}")]]
                if job.get("note"):
                    self.tell(f"ℹ️ Kreativ #{cid}: videoni ko'rib bo'lmadi, matn izohingizdan yozildi.")
                self.tell(f"Kreativ #{cid} uchun variantlar. Tanlangani navbatga tushadi"
                          + (" va reklama yoniq bo'lgani uchun o'zi qo'shiladi" if self.app.kv("ads_on") == "1" else "")
                          + ":\n\n" + "\n\n———\n\n".join(parts), buttons)

    def choose_copy(self, cid, number):
        c = self.app.one("SELECT * FROM creatives WHERE id=? AND status='draft'", cid)
        variants = json.loads(c["variants"]) if c and c["variants"] else []
        if not 0 < number <= len(variants):
            return "Tugma eskirgan."
        v = variants[number - 1]
        self.app.q("UPDATE creatives SET caption=?, headline=?, status='queued' WHERE id=?",
                   f"{v['trigger']}\n\n{v['matn']}"[:2000], v["sarlavha"][:80], cid)
        self.tell(f"✅ Kreativ #{cid}: {number}-variant tanlandi.")
        if self.agent and self.cfg.ad_page_id:
            try:
                self.agent.propose_launch(cid)
            except Exception as e:
                log.exception("kampaniya taklifi")
                self.tell("⚠️ Kampaniya taklifi tuzilmadi: " + html.escape(str(e)[:300]))
        return "Tanlandi"

    # ---------- tugmalar ----------
    def on_button(self, uid, p):
        if uid != self.cfg.owner_id:
            return "Faqat rahbar."
        action = p[1]
        if action == "no":
            return "Bekor qilindi"
        if action in ("act", "deny"):
            return self.agent.decide(int(p[2]), action == "act") if self.agent else "Agent o'chiq."
        if action in ("menu", "on", "off", "stopall"):
            try:
                if action == "menu":
                    return self.menu_button(p[2])
                if action == "stopall":
                    self.cmd_stop("")
                    return "Bajarildi"
                return self.switch_ad(p[2], action == "on")
            except Exception as e:
                log.exception("menyu")
                self.tell("⚠️ Bajarilmadi: " + html.escape(str(e)[:300]))
                return "Xato"
        if action == "copy":
            return self.choose_copy(int(p[2]), int(p[3]))
        if action == "rewrite":
            self.write_copy(int(p[2]))
            return "Qayta yozilyapti"
        if action == "launch":
            if self.app.kv("launch_offer") != "1" or self.missing():
                return "Tugma eskirgan, /reklama ni qayta bosing."
            self.app.kv("launch_offer", 0)
            self.app.kv("ads_on", 1)
            self.app.kv("need_pause", 0)
            self.app.kv("resume", 1)
            self.app.kv("budget_dirty", 1)
            self.last.pop("sync", None)
            self.tell("✅ Tasdiqlandi. Kreativlar yuklanib, reklama yoqiladi; tayyor bo'lganda xabar beraman.")
            return "Tasdiqlandi"
        if action in ("budget", "raise"):
            v = float(p[2])
            if v > self.cfg.max_budget:
                return "Chegaradan yuqori."
            if self.app.kv("raise_offer") != p[2]:
                return "Taklif eskirgan."
            self.app.kv("raise_offer", "")
            self.set_budget(v)
            return "Bajarildi"
        if action == "retarget":
            self.app.kv("retarget_on", 1)
            self.app.kv("budget_dirty", 1)
            self.last.pop("sync", None)
            return "Retargeting yoqiladi"
        return ""

    # ---------- Meta tuzilmasi ----------
    def cents(self, kind):
        total = self.num("budget")
        share = self.cfg.retarget_share if self.app.kv("retarget_on") == "1" else 0
        return int(round(total * (share if kind == "retarget" else 1 - share) * 100))

    def ensure(self, key, make):
        value = self.app.kv(key)
        if not value:
            value = make()
            self.app.kv(key, value)
        return value

    def check_account(self):
        info = self.api.get(self.api.account, fields="currency,account_status")
        if info.get("currency") != "USD":
            raise RuntimeError(f"Reklama akkaunti valyutasi {info.get('currency')}, tizim faqat USD bilan ishlaydi.")
        return "ok"

    def make_form(self):
        return self.api.post(
            f"{self.cfg.page_id}/leadgen_forms", token=self.cfg.page_token,
            name=f"Muhtasham lid {self.app.local():%d.%m.%Y %H:%M}",
            privacy_policy={"url": self.cfg.privacy_url, "link_text": "Maxfiylik siyosati"},
            follow_up_action_url=self.cfg.privacy_url,
            questions=[{"type": "FULL_NAME", "key": "full_name"}, {"type": "PHONE", "key": "phone_number"},
                       {"type": "CUSTOM", "key": "qaysi_shahardan", "label": "Qaysi shahardansiz?"},
                       {"type": "CUSTOM", "key": "qachon_bormoqchisiz", "label": "Qachon bormoqchisiz?"}])["id"]

    def make_campaign(self):
        return self.api.post(f"{self.api.account}/campaigns", name="Muhtasham — lidlar", objective="OUTCOME_LEADS",
                             special_ad_categories=[], status="PAUSED", buying_type="AUCTION",
                             is_adset_budget_sharing_enabled=False)["id"]

    def make_adset(self, kind, campaign):
        targeting = {"geo_locations": {"countries": self.cfg.countries}, "age_min": self.cfg.age_min,
                     "age_max": self.cfg.age_max, "targeting_automation": {"advantage_audience": 0}}
        if kind == "retarget":
            targeting["custom_audiences"] = [{"id": self.ensure("audience", self.make_audience)}]
        return self.api.post(
            f"{self.api.account}/adsets", name="Retargeting" if kind == "retarget" else "Keng auditoriya",
            campaign_id=campaign, daily_budget=str(self.cents(kind)), billing_event="IMPRESSIONS",
            optimization_goal="LEAD_GENERATION", bid_strategy="LOWEST_COST_WITHOUT_CAP", destination_type="ON_AD",
            promoted_object={"page_id": self.cfg.page_id}, targeting=targeting, status="PAUSED")["id"]

    def make_audience(self):
        """Formani ochib, yubormaganlar (90 kun)."""
        def rule(event):
            return {"operator": "or", "rules": [{
                "event_sources": [{"id": self.app.kv("form"), "type": "lead"}], "retention_seconds": 90 * 86400,
                "filter": {"operator": "and", "filters": [{"field": "event", "operator": "eq", "value": event}]}}]}
        return self.api.post(f"{self.api.account}/customaudiences", name="Formani ochib yubormaganlar", prefill="1",
                             rule={"inclusions": rule("lead_generation_opened"),
                                   "exclusions": rule("lead_generation_submitted")})["id"]

    def ad_page(self):
        return self.cfg.ad_page_id or self.cfg.page_id

    def ad_form(self):
        return self.cfg.ad_form_id or self.app.kv("form")

    def page_spec(self):
        spec = {"page_id": self.ad_page()}
        if self.cfg.ad_ig_id:
            spec["instagram_user_id"] = self.cfg.ad_ig_id
        return spec

    def prepare_creative(self, c):
        """Faylni Meta'ga yuklaydi. Video hali tayyor bo'lmasa None qaytaradi."""
        if c["meta_creative"]:
            return c["meta_creative"]
        name = os.path.basename(c["path"])
        cta = {"type": "SIGN_UP", "value": {"lead_gen_form_id": self.ad_form(), "link": "https://fb.me/"}}
        spec = self.page_spec()
        if c["kind"] == "image":
            with open(c["path"], "rb") as f:
                content = f.read()
            res = self.api.post(f"{self.api.account}/adimages", files={"filename": (name, content)})
            image_hash = next(iter(res["images"].values()))["hash"]
            spec["link_data"] = {"message": c["caption"], "image_hash": image_hash, "link": "https://fb.me/",
                                 "call_to_action": cta}
            if c["headline"]:
                spec["link_data"]["name"] = c["headline"]
        else:
            video = c["video_id"] or self.upload_video(c)
            if not video:
                return None
            info = self.api.get(video, fields="status,thumbnails{uri,is_preferred}")
            state = info.get("status", {}).get("video_status")
            if state == "error":
                raise ValueError("Meta videoni qabul qilmadi")
            thumbs = info.get("thumbnails", {}).get("data", [])
            if state != "ready" or not thumbs:
                return None
            thumb = next((t for t in thumbs if t.get("is_preferred")), thumbs[0])["uri"]
            spec["video_data"] = {"video_id": video, "image_url": thumb, "message": c["caption"],
                                  "call_to_action": cta}
            if c["headline"]:
                spec["video_data"]["title"] = c["headline"]
        made = self.api.post(f"{self.api.account}/adcreatives", name=f"Kreativ {c['id']}", object_story_spec=spec)["id"]
        self.app.q("UPDATE creatives SET meta_creative=? WHERE id=?", made, c["id"])
        return made

    def upload_video(self, c):
        """Kichik video darhol, kattasi fonda qismlab yuklanadi (bot shu paytda ishlayveradi)."""
        cid, path = c["id"], c["path"]
        if os.path.getsize(path) <= BOT_FILE_LIMIT:
            with open(path, "rb") as f:
                video = self.api.post(f"{self.api.account}/advideos",
                                      files={"source": (os.path.basename(path), f.read())})["id"]
        else:
            job = self.uploads.get(cid)
            if job is None:
                job = self.uploads[cid] = {}

                def work():
                    try:
                        job["video"] = self.api.upload_video(path)
                    except Exception as e:
                        job["error"] = str(e)

                self.tell(f"⏳ Kreativ #{cid} ({os.path.getsize(path) / 1024 ** 2:.0f} MB) Meta'ga yuklanyapti.")
                self.spawn(work)
            if "error" in job:
                del self.uploads[cid]
                raise RuntimeError("video yuklanmadi: " + job["error"])
            if "video" not in job:
                return None
            video = self.uploads.pop(cid)["video"]
        self.app.q("UPDATE creatives SET video_id=? WHERE id=?", video, cid)
        return video

    def make_ad(self, c, kind, adset):
        ad = self.api.post(f"{self.api.account}/ads", name=f"Kreativ {c['id']}" + (" (RT)" if kind == "retarget" else ""),
                           adset_id=adset, creative={"creative_id": c["meta_creative"]}, status="ACTIVE")["id"]
        self.app.q("INSERT INTO ads(ad_id,creative,kind) VALUES(?,?,?)", ad, c["id"], kind)

    def sync(self):
        """Tasdiqlangan holatni Meta bilan moslaydi. Qayta chaqirish xavfsiz."""
        self.ensure("account_ok", self.check_account)
        existing = bool(self.cfg.campaign_id)
        if self.cfg.form_id:
            self.app.kv("form", self.cfg.form_id)
        self.ensure("form", self.make_form)
        if existing:
            self.app.kv("campaign", self.cfg.campaign_id)
            self.app.kv("adset", self.cfg.adset_id)
        campaign = self.ensure("campaign", self.make_campaign)
        adset = self.ensure("adset", lambda: self.make_adset("main", campaign))

        active = self.app.one("SELECT COUNT(*) c FROM creatives WHERE status='active'")["c"]
        pending = False
        for c in self.app.q("SELECT * FROM creatives WHERE status='queued' ORDER BY id"):
            if active >= MAX_ACTIVE or (existing and self.cfg.ad_page_id):
                break
            try:
                if not self.prepare_creative(c):
                    pending = True
                    continue
                self.make_ad(self.app.one("SELECT * FROM creatives WHERE id=?", c["id"]), "main", adset)
            except (RuntimeError, OSError) as e:  # keyingi aylanishda qayta urinadi
                pending = True
                log.error("kreativ %s: %s", c["id"], e)
                self.alert(f"creative{c['id']}", f"⚠️ Kreativ #{c['id']} yoqilmadi: {html.escape(str(e)[:300])}")
                continue
            except ValueError as e:
                self.app.q("UPDATE creatives SET status='stopped', reason=? WHERE id=?", str(e), c["id"])
                self.tell(f"⚠️ Kreativ #{c['id']}: {html.escape(str(e))}")
                continue
            self.app.q("UPDATE creatives SET status='active', started=? WHERE id=?", self.app.clock(), c["id"])
            self.tell(f"▶️ Kreativ #{c['id']} yoqildi.")
            active += 1

        retarget = None
        if self.app.kv("retarget_on") == "1" and not existing:
            retarget = self.ensure("adset_rt", lambda: self.make_adset("retarget", campaign))
            for c in self.app.q("SELECT * FROM creatives WHERE status='active' AND id NOT IN "
                                "(SELECT creative FROM ads WHERE kind='retarget')"):
                self.make_ad(c, "retarget", retarget)

        if self.app.kv("budget_dirty") == "1":
            # umumiy (kampaniya) byudjeti bo'lsa, o'sha o'zgaradi
            shared = existing and self.api.get(campaign, fields="daily_budget").get("daily_budget")
            self.api.post(campaign if shared else adset, daily_budget=str(self.cents("main")))
            if retarget:
                self.api.post(retarget, daily_budget=str(self.cents("retarget")))
            self.app.kv("budget_dirty", 0)

        if self.app.kv("resume") == "1" and active:
            for obj in filter(None, (adset, retarget, campaign)):
                self.api.post(obj, status="ACTIVE")
            self.app.kv("resume", 0)
            self.app.kv("rt_active", 1 if retarget else 0)
            self.tell("✅ Reklama yoqildi. Meta tekshiruvi odatda bir necha soat oladi.")
        elif retarget and self.app.kv("rt_active") != "1":
            self.api.post(retarget, status="ACTIVE")
            self.app.kv("rt_active", 1)
        return not pending

    # ---------- statistika va qoidalar ----------
    def pull_spend(self):
        campaign = self.app.kv("campaign")
        if not campaign:
            return
        today = self.app.local().date()
        rows = self.api.pages(f"{self.api.account}/insights", level="ad", fields="ad_id,spend", time_increment="1", limit="500",
                              time_range={"since": str(today - timedelta(days=7)), "until": str(today)})
        for r in rows:
            self.app.q("INSERT OR REPLACE INTO spend VALUES(?,?,?)", r["date_start"], r["ad_id"], float(r["spend"]))
        self.app.kv("spend_ok", self.app.clock())

    def stats(self, days):
        """Kreativ bo'yicha: sarf, lid, sifatsiz, ofis, sotuv, foyda. days=0 — hammasi."""
        start = self.app.local() - timedelta(days=days - 1)
        since = start.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() if days else 0
        since_day = str(start.date()) if days else ""
        out = {}

        def row(cid):
            return out.setdefault(cid, dict(spend=0.0, leads=0, bad=0, office=0, sold=0, profit=0.0, revenue=0.0))

        for r in self.app.q("SELECT a.creative c, SUM(s.amount) v FROM spend s JOIN ads a ON a.ad_id=s.ad_id "
                            "WHERE s.day>=? GROUP BY a.creative", since_day):
            row(r["c"])["spend"] = r["v"]
        for r in self.app.q(
                "SELECT a.creative c, l.stage, l.reason, l.amount, l.profit, EXISTS(SELECT 1 FROM events e WHERE "
                "e.lead_id=l.id AND e.action IN ('came','deposit','sold')) office "
                "FROM leads l JOIN ads a ON a.ad_id=l.ad_id WHERE l.created>=?", since):
            s = row(r["c"])
            s["leads"] += 1
            s["bad"] += r["stage"] == "rejected" and r["reason"] in BAD_REASONS
            s["office"] += r["office"]
            if r["stage"] == "sold":
                s["sold"] += 1
                s["revenue"] += r["amount"] or 0
                s["profit"] += r["profit"] or 0
        return out

    def stop_creative(self, c, why):
        for a in self.app.q("SELECT * FROM ads WHERE creative=? AND active=1", c["id"]):
            self.api.post(a["ad_id"], status="PAUSED")
            self.app.q("UPDATE ads SET active=0 WHERE ad_id=?", a["ad_id"])
        self.app.q("UPDATE creatives SET status='stopped', reason=? WHERE id=?", why, c["id"])
        self.tell(f"⏹ Kreativ #{c['id']} o'chirildi: {why}")

    def verdict(self, c, total, recent, queued):
        t = self.num("target")
        if total["spend"] >= 2 * t and not total["leads"]:
            return f"{total['spend']:.1f}$ sarflandi, lid yo'q"
        if self.app.clock() - c["started"] >= 3 * 86400 and recent["spend"] >= 3 * t:
            if not recent["leads"] or recent["spend"] / recent["leads"] > 1.5 * t:
                return f"3 kunda lid narxi {1.5 * t:g}$ dan qimmat"
        if total["leads"] >= 10 and total["bad"] / total["leads"] > 0.6:
            return "lidlarning ko'pi sifatsiz"
        if queued and self.app.clock() - c["started"] >= 4 * 86400 and total["spend"] < t:
            return "4 kunda Meta deyarli ko'rsatmadi, o'rniga keyingisi"
        return None

    def daily_rules(self):
        if not self.num("target"):
            return
        total, recent = self.stats(0), self.stats(3)
        empty = dict(spend=0.0, leads=0, bad=0, office=0, sold=0, profit=0.0, revenue=0.0)
        queued = self.app.one("SELECT COUNT(*) c FROM creatives WHERE status='queued'")["c"]
        for c in self.app.q("SELECT * FROM creatives WHERE status='active'"):
            why = self.verdict(c, total.get(c["id"], empty), recent.get(c["id"], empty), queued)
            if why:
                self.stop_creative(c, why)
        left = self.app.one("SELECT COUNT(*) c FROM creatives WHERE status IN ('active','queued')")["c"]
        if left <= 1:
            self.tell("⚠️ Kreativ tugayapti. Yangi video yoki rasm yuboring.")
        self.offer_raise()
        self.offer_retarget()

    def offer_raise(self):
        """Oxirgi 3 to'liq kunning har birida lid narxi T ichida bo'lsa, +20% taklif."""
        t, today = self.num("target"), self.app.local().replace(hour=0, minute=0, second=0, microsecond=0)
        for back in (1, 2, 3):
            day = today - timedelta(days=back)
            spent = self.app.one("SELECT SUM(amount) v FROM spend WHERE day=?", str(day.date()))["v"] or 0
            leads = self.app.one("SELECT COUNT(*) c FROM leads WHERE ad_id<>'' AND created>=? AND created<?",
                                 day.timestamp(), (day + timedelta(days=1)).timestamp())["c"]
            if not spent or not leads or spent / leads > t:
                return
        if self.app.clock() - self.num("raised_at") < 3 * 86400:
            return
        new = min(round(self.num("budget") * 1.2, 2), self.cfg.max_budget)
        if new > self.num("budget"):
            self.app.kv("raised_at", self.app.clock())
            self.app.kv("raise_offer", f"{new:g}")
            self.tell(f"📈 3 kun barqaror. Byudjetni {new:g}$ ga oshiraymi?",
                      [[("✅ Oshir", f"ad:raise:{new:g}"), ("Yo'q", "ad:no")]])

    def offer_retarget(self):
        if (self.cfg.campaign_id or self.app.kv("retarget_on") == "1" or self.app.kv("retarget_offered")
                or self.cfg.retarget_share <= 0):
            return
        if self.app.one("SELECT COUNT(*) c FROM leads WHERE ad_id<>''")["c"] >= self.cfg.retarget_after:
            self.app.kv("retarget_offered", 1)
            self.tell(f"🎯 Retargeting uchun auditoriya yig'ildi. Byudjetning {self.cfg.retarget_share:.0%} qismini "
                      "formani ochib yubormaganlarga ajrataymi?",
                      [[("✅ Yoqilsin", "ad:retarget"), ("Yo'q", "ad:no")]])

    def watch_waste(self):
        t = self.num("target")
        today = self.app.local().replace(hour=0, minute=0, second=0, microsecond=0)
        spent = self.app.one("SELECT SUM(amount) v FROM spend WHERE day=?", str(today.date()))["v"] or 0
        if t and spent >= 2 * t and not self.app.one(
                "SELECT 1 FROM leads WHERE ad_id<>'' AND created>=?", today.timestamp()):
            self.alert("waste", f"🚨 Bugun {spent:.1f}$ ketdi, birorta lid yo'q. Forma va reklamani tekshiring. /stop")

    # ---------- ROI / ROMI ----------
    def roi(self, days):
        stats = self.stats(days)
        start = (self.app.local() - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
        spend = sum(s["spend"] for s in stats.values())
        leads = sum(s["leads"] for s in stats.values())
        ads_profit = sum(s["profit"] for s in stats.values())
        office = sum(s["office"] for s in stats.values())
        sold = sum(s["sold"] for s in stats.values())
        every = self.app.one("SELECT SUM(profit) p, COUNT(*) n FROM leads WHERE stage='sold' "
                             "AND created>=?", start.timestamp())
        other = self.app.one("SELECT SUM(amount) v FROM costs WHERE ts>=?", start.timestamp())["v"] or 0
        profit, cost = every["p"] or 0, spend + other
        per = lambda n: f"{spend / n:.2f}$" if n else "—"
        return "\n".join([
            f"<b>Moliya, oxirgi {days} kun</b>",
            f"Reklama sarfi: {spend:.2f}$",
            f"Reklama lidi: {leads} (narx {per(leads)}), ofisga: {office} ({per(office)}), sotuv: {sold} ({per(sold)})",
            f"Barcha sotuv: {every['n']} ta, komissiya {profit:.0f}$",
            f"Boshqa xarajat: {other:.0f}$",
            f"<b>ROMI</b> (reklama foydasi − sarf) / sarf: {pct(ads_profit - spend, spend)}",
            f"<b>ROI</b> (jami foyda − xarajat) / xarajat: {pct(profit - cost, cost)}",
            "Sotuvlar lid tushgan sanasi bo'yicha sanaladi; yangi lidlar hali sotilishi mumkin."])

    # ---------- AI tahlil ----------
    def cmd_analyze(self, arg):
        if not self.advisor:
            return self.tell("AI tahlil o'chiq: serverga <code>anthropic</code> kutubxonasi va ANTHROPIC_API_KEY kerak.")
        self.tell("Tahlil qilyapman, bir-ikki daqiqa…")
        self.advisor.analyze(self.snapshot())

    def snapshot(self):
        """AI'ga faqat jamlanma raqamlar va reklama matnlari ketadi; ism va telefon ketmaydi."""
        stats = self.stats(30)
        data = {"byudjet_kuniga_usd": self.num("budget"), "maqbul_lid_narxi_usd": self.num("target"),
                "kreativlar": [dict(id=c["id"], tur=c["kind"], holat=c["status"], matn=c["caption"],
                                    **stats.get(c["id"], {})) for c in self.app.q("SELECT * FROM creatives")],
                "rad_sabablari": dict(self.app.q("SELECT reason, COUNT(*) FROM leads WHERE stage='rejected' "
                                                 "GROUP BY reason")),
                "shaharlar": dict(self.app.q("SELECT city, COUNT(*) FROM leads WHERE city<>'' GROUP BY city "
                                             "ORDER BY 2 DESC LIMIT 15"))}
        campaign = self.app.kv("campaign")
        for name, breakdown in (("yosh_jins", "age,gender"), ("hudud", "region")):
            if not campaign:
                break
            try:
                data[name] = self.api.get(f"{campaign}/insights", fields="spend,actions", breakdowns=breakdown,
                                          date_preset="last_30d", limit="100").get("data", [])
            except Exception as e:
                log.warning("kesim %s: %s", name, e)
        return re.sub(r"\+?\d[\d ()\-]{8,}\d", "***", json.dumps(data, ensure_ascii=False))

    # ---------- natijani Meta'ga qaytarish ----------
    def on_stage(self, lead, stage):
        if self.cfg.dataset_id and stage in CAPI_EVENTS and str(lead["meta_id"]).isdigit():
            self.app.q("INSERT OR IGNORE INTO capi(meta_id,name,ts) VALUES(?,?,?)",
                       lead["meta_id"], CAPI_EVENTS[stage], self.app.clock())

    def send_capi(self):
        for r in self.app.q("SELECT * FROM capi WHERE sent=0 AND attempts<10 ORDER BY id LIMIT 50"):
            extra = {"test_event_code": self.cfg.test_event_code} if self.cfg.test_event_code else {}
            try:
                self.api.post(f"{self.cfg.dataset_id}/events", data=[{
                    "event_name": r["name"], "event_time": int(r["ts"]), "action_source": "system_generated",
                    "user_data": {"lead_id": int(r["meta_id"])},
                    "custom_data": {"event_source": "crm", "lead_event_source": "Muhtasham lid tizimi"}}], **extra)
                self.app.q("UPDATE capi SET sent=1 WHERE id=?", r["id"])
            except Exception as e:
                self.app.q("UPDATE capi SET attempts=attempts+1 WHERE id=?", r["id"])
                log.warning("Meta'ga natija ketmadi: %s", e)
                self.alert("capi", "⚠️ Sotuv natijasi Meta'ga ketmayapti: " + html.escape(str(e)[:200]))
                return

    # ---------- sikl ----------
    def loop(self):
        try:
            if self.app.kv("need_pause") == "1" and self.every("pause", 30):
                self.apply_pause()
            if self.every("folder", 30):
                self.scan_folder()
            self.deliver_files()
            self.deliver_copy()
            if self.cfg.dataset_id and self.every("capi", 300):
                self.send_capi()
            if (self.app.kv("campaign") or self.cfg.campaign_id) and self.every("guard", 300):
                self.guard_day()
            if self.agent and self.every("report", 600):
                self.agent.tick()
            if self.agent and self.every("watch", 3 * 3600):
                self.agent.watch()
            if not self.app.kv("campaign") and self.app.kv("ads_on") != "1":
                return
            if self.every("spend", 3600):
                self.pull_spend()
                self.watch_waste()
            if self.app.kv("ads_on") != "1":
                return
            now = self.app.local()
            today = f"{now:%Y-%m-%d}"
            fresh = self.app.clock() - self.num("spend_ok") < 2 * 3600  # eski ma'lumot bilan qaror qilinmaydi
            if now.hour >= self.cfg.rules_hour and self.app.kv("rules") != today and fresh and self.every("rules", 600):
                self.daily_rules()
                self.app.kv("rules", today)
            if self.app.kv("held") in (None, "", "null") and self.every("sync", 120):
                self.sync()
        except Exception as e:
            log.exception("targetolog")
            self.alert("error", "⚠️ Reklama bilan ishlashda xato: " + html.escape(str(e)[:300]))
