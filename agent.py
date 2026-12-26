"""AI targetolog: Telegramda oddiy gap bilan gaplashadi, raqamlarni o'zi o'qiydi va amal taklif qiladi.

Model hech narsani o'zi o'zgartirmaydi: propose_action faqat taklif yozadi, Meta'ga so'rov rahbar
"Tasdiqlash" tugmasini bosgandan keyin ketadi. Ism va telefon modelga yuborilmaydi.
"""
import html
import json
import logging
import os
import re
import threading
import urllib.error
import urllib.request
from datetime import timedelta

log = logging.getLogger("agent")

GEMINI = "https://generativelanguage.googleapis.com/v1beta/models/"
MAX_STEPS = 8
PHONE = re.compile(r"\+?\d[\d ()\-]{7,}\d")

SYSTEM = """Sen ko'p yillik tajribali Meta (Facebook/Instagram) targetologisan. Bitta Umra paketini sotasan,
lidlar Meta formasidan keladi, operator bitta (rahbarning o'zi), har sotuvdan 20–50$ komissiya, hudud O'zbekiston.
Rahbar bilan o'zbek tilida (lotin), qisqa va aniq gaplash. Oddiy matn yoz: markdown va HTML belgilarisiz.

Qoidalar:
1. Raqamni faqat asboblardan ol. Bilmasang, bilmasligingni ayt. Kam ma'lumotdan qat'iy xulosa chiqarma.
   Har bir da'voni raqam bilan asosla. Asosi yo'q fikrni 'taxmin' deb belgilab ayt. Sarfi yoki lidi yo'q
   video haqida natija aytma. Sabablarni (masalan, to'lov qobiliyati) fakt qilib ko'rsatma.
2. Lid narxi sotuv emas: ofisga kelgan va sotilgan lid narxi muhimroq. Kampaniyaga o'rganishga vaqt ber,
   bir kunlik raqamga qarab o'chirma.
3. Byudjet kichik bo'lsa uni ko'p kampaniyaga bo'lma; rahbar yangi kampaniya desa, oqibatini bir marta ayt
   va aytganini qil.
4. Biror narsani o'zgartirish uchun FAQAT propose_action ishlat. Taklif tasdiqlanmaguncha "qildim" dema.
5. Reklama matnida narx bo'lmaydi. Yolg'on shoshilinchlik va kafolat yo'q. Meta auditoriya qoidalariga rioya qil.
6. Ruxsat yoki texnik to'siq chiqsa, yashirma va nima qilish kerakligini ayt.
7. Auditoriya yoki bozor haqida taxmin qilishdan oldin o'z natijalarini ko'r, kerak bo'lsa market_research qil."""

REPORT = ("Kunlik hisobot tayyorla: kecha va oxirgi 7 kun sarfi, lidlar, lid narxi, har video natijasi, "
          "lidlar holati va sotuv, bugun nima qilish kerakligi. 12 qatordan oshmasin.")


def _obj(required=(), **props):
    return {"type": "OBJECT", "properties": props, "required": list(required)}


S = lambda d="": {"type": "STRING", "description": d}
N = lambda d="": {"type": "NUMBER", "description": d}
I = lambda d="": {"type": "INTEGER", "description": d}
L = lambda d="": {"type": "ARRAY", "items": {"type": "STRING"}, "description": d}

TOOLS = [
    {"name": "get_overview", "description": "Kampaniyalar, e'lonlar holati, byudjet, hozirgi auditoriya, botdagi kreativlar."},
    {"name": "get_results", "description": "Meta natijasi: sarf, lid, lid narxi.", "parameters": _obj(
        ("days", "by"), days=I("necha kun, 1 = bugun, 180 gacha"),
        by={"type": "STRING", "enum": ["ad", "age", "gender", "region", "placement", "day"]})},
    {"name": "get_sales", "description": "Lidlar bosqichi, rad sabablari, operator xulosalari, ROI/ROMI, kreativ sotuvlari.",
     "parameters": _obj(("days",), days=I())},
    {"name": "market_research", "description": "Internetdan bozor tadqiqoti (manbalar bilan).",
     "parameters": _obj(("question",), question=S())},
    {"name": "propose_action", "description": (
        "Rahbar tasdig'i uchun amal taklifi. kind: pause_ad/resume_ad (ad_id); set_budget (daily_usd); "
        "set_age (age_min, age_max, asosiy guruh; o'rganish qaytadan boshlanadi); launch_campaign (yangi kampaniya: "
        "daily_usd, va creative_id (botdagi yangi kreativ) yoki from_ad_id (mavjud e'lon videosi); ixtiyoriy "
        "main_daily_usd, age_min, age_max, gender, regions, interests)."),
        "parameters": _obj(("kind", "reason"), kind={"type": "STRING", "enum": [
            "pause_ad", "resume_ad", "set_budget", "set_age", "launch_campaign"]},
            reason=S("rahbarga qisqa sabab, o'zbekcha"), ad_id=S(), daily_usd=N(), main_daily_usd=N(),
            creative_id=I(), from_ad_id=S(), age_min=I(), age_max=I(),
            gender={"type": "STRING", "enum": ["all", "male", "female"]}, regions=L("viloyat nomi inglizcha"),
            interests=L("Meta qiziqishi inglizcha"), name=S("kampaniya nomi"),
            retarget={"type": "BOOLEAN", "description": "true: formani ochib yubormaganlarga (boshqa sozlamalar e'tiborsiz)"})},
]


class Gemini:
    """Tez model birinchi; band, kvotasi tugagan yoki javob bermasa keyingisiga o'tadi."""
    BACKUP = ("gemini-3.1-flash-lite", "gemini-flash-lite-latest")

    def __init__(self, key, model, fast="gemini-3.5-flash-lite"):
        self.key, self.used = key, fast
        self.models = list(dict.fromkeys((fast, *self.BACKUP, model)))

    def _send(self, model, body):
        if model != self.used:  # boshqa modelning fikr imzosi qabul qilinmaydi
            for content in body.get("contents", []):
                for part in content.get("parts", []):
                    if "thoughtSignature" in part:
                        part["thoughtSignature"] = "skip_thought_signature_validator"
        req = urllib.request.Request(f"{GEMINI}{model}:generateContent", json.dumps(body).encode(),
                                     {"x-goog-api-key": self.key, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=40) as r:
            return json.loads(r.read().decode())

    def __call__(self, body):
        error = "javob yo'q"
        for attempt in range(2):
            for model in self.models:
                try:
                    res = self._send(model, body)
                    self.used = model
                    return res
                except urllib.error.HTTPError as e:
                    detail = e.read().decode(errors="replace").replace(self.key, "***")[:200]
                    error = f"{e.code} {detail}"
                    if e.code not in (404, 429, 500, 503):
                        raise RuntimeError(f"Gemini: {error}") from None
                except (OSError, ValueError) as e:
                    error = str(e)[:200]
                log.warning("Gemini %s ishlamadi: %s", model, error[:80])
            if not attempt:
                threading.Event().wait(20)
        raise RuntimeError(f"Gemini: {error}")


class Agent:
    def __init__(self, ads, model):
        self.ads, self.app, self.cfg, self.api, self.model = ads, ads.app, ads.cfg, ads.api, model
        self.app.db.execute("CREATE TABLE IF NOT EXISTS proposals(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, "
                            "params TEXT, status TEXT DEFAULT 'new')")
        self.queue, self.busy, self.lock = [], False, threading.Lock()

    # ---------- suhbat ----------
    def ask(self, text, remember=True):
        with self.lock:
            self.queue.append((text, remember))
            if self.busy:
                return
            self.busy = True
        self.ads.spawn(self._drain)

    def _drain(self):
        while True:
            with self.lock:
                if not self.queue:
                    self.busy = False
                    return
                text, remember = self.queue.pop(0)
            try:
                self._turn(text, remember)
            except Exception as e:
                log.exception("agent")
                self.ads.tell("⚠️ Javob bera olmadim: " + html.escape(str(e)[:300]))

    def _turn(self, text, remember):
        history = json.loads(self.app.kv("agent_history") or "[]") if remember else []
        text = PHONE.sub("***", text)[:3000]
        contents = [{"role": r, "parts": [{"text": t}]} for r, t in history]
        contents.append({"role": "user", "parts": [{"text": text}]})
        system = SYSTEM + f"\nHozir: {self.app.local():%Y-%m-%d %H:%M}."
        for _ in range(MAX_STEPS):
            res = self.model({"systemInstruction": {"parts": [{"text": system}]}, "contents": contents,
                              "tools": [{"functionDeclarations": TOOLS}]})
            content = (res.get("candidates") or [{}])[0].get("content") or {}
            parts = content.get("parts") or []
            calls = [p["functionCall"] for p in parts if "functionCall" in p]
            if not calls:
                answer = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
                if not answer:
                    raise RuntimeError("AI bo'sh javob qaytardi")
                self.ads.tell(html.escape(answer[:3800], quote=False))
                if remember:
                    history += [["user", text], ["model", answer[:1500]]]
                    self.app.kv("agent_history", json.dumps(history[-12:], ensure_ascii=False))
                return
            contents.append(content)  # fikr imzolari bilan o'zgarishsiz qaytadi
            replies = []
            for call in calls:
                reply = {"name": call["name"], "response": self.run_tool(call["name"], call.get("args") or {})}
                if call.get("id"):
                    reply["id"] = call["id"]
                replies.append({"functionResponse": reply})
            contents.append({"role": "user", "parts": replies})
        raise RuntimeError("savol juda ko'p qadam talab qildi, aniqroq so'rang")

    # ---------- asboblar (faqat o'qiydi yoki taklif yozadi) ----------
    def run_tool(self, name, args):
        try:
            if name == "get_overview":
                out = self.overview()
            elif name == "get_results":
                out = self.results(int(args.get("days") or 7), args.get("by") or "ad")
            elif name == "get_sales":
                out = self.sales(int(args.get("days") or 30))
            elif name == "market_research":
                out = self.research(str(args.get("question", "")))
            elif name == "propose_action":
                out = self.propose(dict(args))
            else:
                return {"error": "bunday asbob yo'q"}
            return {"result": out}
        except Exception as e:
            log.warning("asbob %s: %s", name, e)
            return {"error": str(e)[:400]}

    def campaigns(self):
        return self.api.get(f"{self.api.account}/campaigns", fields="name,effective_status,daily_budget",
                            limit="50").get("data", [])

    def overview(self):
        main = self.app.kv("adset") or self.cfg.adset_id
        targeting = self.api.get(main, fields="targeting").get("targeting") if main else None
        return {"byudjet_chegarasi_usd": self.cap(), "avtomat_qoidalar_yoqiq": self.app.kv("ads_on") == "1",
                "maqbul_lid_usd": self.ads.num("target") or None,
                "kampaniyalar": [c for c in self.campaigns() if c.get("effective_status") == "ACTIVE"],
                "elonlar": self.ads.live_ads(), "asosiy_guruh_auditoriyasi": targeting,
                "bot_kreativlari": [dict(r) for r in self.app.q(
                    "SELECT id,status,headline,caption,brief FROM creatives ORDER BY id DESC LIMIT 15")]}

    def results(self, days, by):
        days = max(1, min(days, 180))
        today = self.app.local().date()
        params = {"fields": "spend,actions" + (",ad_id,ad_name" if by == "ad" else ""), "limit": "500",
                  "time_range": {"since": str(today - timedelta(days=days - 1)), "until": str(today)}}
        if by == "ad":
            params["level"] = "ad"
        elif by == "day":
            params["time_increment"] = "1"
        else:
            params["breakdowns"] = {"placement": "publisher_platform,platform_position"}.get(by, by)
        skip = {"actions", "spend", "date_stop"} | ({"date_start"} if by != "day" else set())
        out = []
        for r in self.api.pages(f"{self.api.account}/insights", **params):
            leads = int(next((a["value"] for a in r.get("actions", []) if a["action_type"] == "lead"), 0))
            row = {k: v for k, v in r.items() if k not in skip}
            row.update(sarf_usd=round(float(r.get("spend", 0)), 2))
            if by != "region":  # Meta lidni viloyat kesimida bermaydi
                row.update(lid=leads, lid_narxi=round(float(r.get("spend", 0)) / leads, 2) if leads else None)
            out.append(row)
        return sorted(out, key=lambda r: -r["sarf_usd"])[:60]

    def sales(self, days):
        since = self.app.clock() - max(1, min(days, 365)) * 86400
        notes = [{"bosqich": r["action"], "xulosa": PHONE.sub("***", r["text"])[:200]} for r in self.app.q(
            "SELECT action,text FROM events WHERE ts>=? AND text<>'' AND text NOT LIKE 'voice:%' "
            "ORDER BY id DESC LIMIT 30", since)]
        return {"bosqichlar": dict(self.app.q("SELECT stage, COUNT(*) FROM leads WHERE created>=? GROUP BY stage", since)),
                "rad_sabablari": dict(self.app.q("SELECT reason, COUNT(*) FROM leads WHERE stage='rejected' "
                                                 "AND created>=? GROUP BY reason", since)),
                "xulosalar": notes, "moliya": re.sub(r"<[^>]+>", "", self.ads.roi(days)),
                "kreativlar": {str(k): v for k, v in self.ads.stats(days).items()}}

    def research(self, question):
        """Saqlangan tadqiqot (bozor.md) doim bor; jonli qidiruv kvotaga bog'liq."""
        sheet = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bozor.md")
        saved = ""
        if os.path.exists(sheet):
            with open(sheet, encoding="utf-8-sig") as f:
                saved = f.read()[:6000]
        try:
            return {"saqlangan_tadqiqot": saved, "jonli_qidiruv": self.search(question)}
        except RuntimeError as e:
            if not saved:
                raise
            return {"saqlangan_tadqiqot": saved, "jonli_qidiruv": "ishlamadi: " + str(e)[:100]}

    def search(self, question):
        res = self.model({"contents": [{"role": "user", "parts": [{"text": PHONE.sub("***", question)[:1000]}]}],
                          "tools": [{"google_search": {}}]})
        cand = (res.get("candidates") or [{}])[0]
        text = "".join(p.get("text", "") for p in cand.get("content", {}).get("parts", []) if not p.get("thought"))
        chunks = cand.get("groundingMetadata", {}).get("groundingChunks", [])
        return {"javob": text[:4000], "manbalar": [c.get("web", {}).get("title") for c in chunks][:8]}

    # ---------- taklif va tasdiq ----------
    def cap(self):
        """Umumiy kunlik chegara: /byudjet, bo'lmasa asosiy kampaniyaning hozirgi byudjeti."""
        campaign = self.app.kv("campaign") or self.cfg.campaign_id
        if self.ads.num("budget"):
            return self.ads.num("budget")
        if not campaign:
            return 0
        return int(self.api.get(campaign, fields="daily_budget").get("daily_budget") or 0) / 100

    def check(self, p):
        """Xato bo'lsa ValueError. Rahbarga ko'rsatiladigan tavsifni qaytaradi."""
        kind = p.get("kind")
        if kind in ("pause_ad", "resume_ad"):
            ad = next((a for a in self.ads.live_ads() if a["id"] == str(p.get("ad_id"))), None)
            if not ad:
                raise ValueError("bunday e'lon yo'q; get_overview dan ad_id ol")
            return ("⛔️ O'chirish: " if kind == "pause_ad" else "▶️ Yoqish: ") + ad["name"]
        if kind == "set_budget":
            v = float(p.get("daily_usd") or 0)
            if not 2 <= v <= self.cfg.max_budget:
                raise ValueError(f"byudjet 2$ dan {self.cfg.max_budget:g}$ gacha")
            return f"💰 Asosiy kampaniya byudjeti: {v:g}$/kun (hozirgi chegara {self.cap():g}$)"
        age = (int(p.get("age_min") or 18), int(p.get("age_max") or 65))
        if not 18 <= age[0] < age[1] <= 65:
            raise ValueError("yosh 18–65 oralig'ida bo'lsin")
        if kind == "set_age":
            return f"🎯 Asosiy guruh yoshi: {age[0]}–{age[1]}. Meta o'rganishni qaytadan boshlaydi."
        if kind != "launch_campaign":
            raise ValueError("noma'lum amal")
        new = float(p.get("daily_usd") or 0)
        if new < 2:
            raise ValueError("yangi kampaniyaga kamida 2$/kun kerak")
        main = self.app.kv("campaign") or self.cfg.campaign_id
        total = new
        for c in self.campaigns():
            if c.get("effective_status") != "ACTIVE":
                continue
            old = int(c.get("daily_budget") or 0) / 100
            total += float(p["main_daily_usd"]) if c["id"] == main and p.get("main_daily_usd") else old
        if total > self.cap() + 0.001:
            raise ValueError(f"jami {total:g}$ bo'ladi, chegara {self.cap():g}$. daily_usd yoki main_daily_usd ni "
                             "kamaytir, yoki avval byudjetni oshirishni taklif qil")
        if p.get("from_ad_id"):
            ad = next((a for a in self.ads.live_ads() if a["id"] == str(p["from_ad_id"])), None)
            if not ad:
                raise ValueError("from_ad_id topilmadi")
            video = ad["name"]
        else:
            c = self.app.one("SELECT * FROM creatives WHERE id=?", int(p.get("creative_id") or 0))
            if not c or not c["caption"] or c["status"] == "draft":
                raise ValueError("kreativ topilmadi yoki matni hali tanlanmagan")
            video = f"kreativ #{c['id']}"
        who = {"male": "erkaklar", "female": "ayollar"}.get(p.get("gender"), "hammasi")
        if p.get("retarget"):
            return (f"🎯 Retargeting: {video}\nByudjet: {new:g}$/kun (jami {total:g}$)\n"
                    "Kimga: formani ochib, yubormaganlar (90 kun). Auditoriya kichik bo'lsa Meta kam ko'rsatadi.")
        return (f"🚀 Yangi kampaniya: {video}\nByudjet: {new:g}$/kun (jami {total:g}$)\nYosh {age[0]}–{age[1]}, {who}\n"
                f"Viloyat: {', '.join(p.get('regions') or []) or 'butun O‘zbekiston'}\n"
                f"Qiziqish: {', '.join(p.get('interests') or []) or 'cheklanmagan'}")

    def propose(self, p):
        summary = self.check(p)
        self.app.q("INSERT INTO proposals(ts,params) VALUES(?,?)", self.app.clock(), json.dumps(p, ensure_ascii=False))
        pid = self.app.one("SELECT MAX(id) i FROM proposals")["i"]
        self.ads.tell(f"<b>Taklif #{pid}</b>\n{html.escape(summary)}\n\n<i>{html.escape(str(p.get('reason', ''))[:600])}</i>",
                      [[("✅ Tasdiqlash", f"ad:act:{pid}"), ("Bekor", f"ad:deny:{pid}")]])
        return f"Taklif #{pid} rahbarga tugma bilan yuborildi, hali bajarilmagan."

    def decide(self, pid, approve):
        """Tugma bosilganda (faqat rahbar, targetolog.on_button tekshiradi)."""
        row = self.app.one("SELECT * FROM proposals WHERE id=?", pid)
        if not row or row["status"] != "new" or self.app.clock() - row["ts"] > 86400:
            return "Taklif eskirgan."
        if not approve:
            self.app.q("UPDATE proposals SET status='denied' WHERE id=?", pid)
            return "Bekor qilindi"
        self.app.q("UPDATE proposals SET status='running' WHERE id=?", pid)  # ikki marta bosilmasin
        p = json.loads(row["params"])
        try:
            self.check(p)  # holat o'zgargan bo'lishi mumkin
            done = self.execute(p)
        except Exception as e:
            log.exception("taklif %s", pid)
            self.app.q("UPDATE proposals SET status='failed' WHERE id=?", pid)
            self.ads.tell(f"⚠️ Taklif #{pid} bajarilmadi: {html.escape(str(e)[:500])}")
            return "Xato"
        if done is None:
            self.app.q("UPDATE proposals SET status='new' WHERE id=?", pid)
            self.ads.tell("Video Meta'da hali tayyorlanyapti. Bir necha daqiqadan keyin Tasdiqlashni yana bosing.")
            return "Kuting"
        self.app.q("UPDATE proposals SET status='done' WHERE id=?", pid)
        self.ads.tell("✅ " + html.escape(done))
        return "Bajarildi"

    def execute(self, p):
        kind = p["kind"]
        main_campaign = self.app.kv("campaign") or self.cfg.campaign_id
        main_adset = self.app.kv("adset") or self.cfg.adset_id
        if kind in ("pause_ad", "resume_ad"):
            self.ads.switch_ad(str(p["ad_id"]), kind == "resume_ad")
            return "Holat o'zgartirildi."
        if kind == "set_budget":
            v = float(p["daily_usd"])
            self.api.post(main_campaign, daily_budget=str(round(v * 100)))
            self.app.kv("budget", v)
            return f"Byudjet {v:g}$/kun."
        if kind == "set_age":
            targeting = self.api.get(main_adset, fields="targeting")["targeting"]
            targeting.update(age_min=int(p.get("age_min") or 18), age_max=int(p.get("age_max") or 65))
            targeting.pop("age_range", None)
            if targeting["age_min"] > 25 or targeting["age_max"] < 65:
                targeting["targeting_automation"] = {"advantage_audience": 0}
            self.api.post(main_adset, targeting=targeting)
            return f"Yosh {targeting['age_min']}–{targeting['age_max']} qilindi."
        return self.launch(p, main_campaign)

    def find(self, kind, query, **extra):
        data = self.api.get("search", type=kind, q=query, limit="1", **extra).get("data", [])
        if not data:
            raise ValueError(f"Meta'da topilmadi: {query}")
        return data[0]

    def targeting(self, p):
        age = (int(p.get("age_min") or 18), int(p.get("age_max") or 65))
        t = {"age_min": age[0], "age_max": age[1]}
        if p.get("retarget"):
            return {"age_min": 18, "age_max": 65, "geo_locations": {"countries": ["UZ"]},
                    "custom_audiences": [{"id": self.audience()}], "targeting_automation": {"advantage_audience": 0}}
        if p.get("regions"):
            t["geo_locations"] = {"regions": [{"key": self.find(
                "adgeolocation", r, location_types=["region"], country_code="UZ")["key"]} for r in p["regions"]]}
        else:
            t["geo_locations"] = {"countries": ["UZ"]}
        if p.get("gender") in ("male", "female"):
            t["genders"] = [1 if p["gender"] == "male" else 2]
        if p.get("interests"):
            found = [self.find("adinterest", q) for q in p["interests"]]
            t["flexible_spec"] = [{"interests": [{"id": x["id"], "name": x["name"]} for x in found]}]
        strict = age[0] > 25 or age[1] < 65 or "genders" in t or "flexible_spec" in t
        t["targeting_automation"] = {"advantage_audience": 0 if strict else 1}
        return t

    def launch(self, p, main_campaign):
        """Avval kreativ (ruxsat xatosi shu yerda chiqadi), keyin kampaniya; ad yozilgach yoqiladi."""
        if self.cfg.form_id:
            self.app.kv("form", self.cfg.form_id)
        creative_row = None
        if p.get("from_ad_id"):
            source = str(p["from_ad_id"])
            creative = (self.rebuild(source, "AI " + source) if self.cfg.ad_page_id
                        else self.api.get(source, fields="creative")["creative"]["id"])
            tracked = self.app.one("SELECT creative FROM ads WHERE ad_id=?", source)
        else:
            tracked = None
            creative_row = self.app.one("SELECT * FROM creatives WHERE id=?", int(p["creative_id"]))
            if self.cfg.ad_page_id and creative_row["meta_creative"]:  # eski sahifa uchun yasalgan bo'lishi mumkin
                spec = self.api.get(creative_row["meta_creative"], fields="object_story_spec").get("object_story_spec", {})
                if spec.get("page_id") != self.cfg.ad_page_id:
                    self.app.q("UPDATE creatives SET meta_creative=NULL WHERE id=?", creative_row["id"])
                    creative_row = self.app.one("SELECT * FROM creatives WHERE id=?", creative_row["id"])
            creative = self.ads.prepare_creative(creative_row)
            if not creative:
                return None
        targeting = self.targeting(p)
        name = (p.get("name") or f"AI Umra {self.app.local():%d.%m %H:%M}")[:80]
        campaign = self.api.post(f"{self.api.account}/campaigns", name=name, objective="OUTCOME_LEADS",
                                 status="PAUSED", special_ad_categories=[], buying_type="AUCTION",
                                 daily_budget=str(round(float(p["daily_usd"]) * 100)),
                                 bid_strategy="LOWEST_COST_WITHOUT_CAP")["id"]
        try:
            adset = self.api.post(f"{self.api.account}/adsets", name=name, campaign_id=campaign,
                                  billing_event="IMPRESSIONS", optimization_goal="LEAD_GENERATION",
                                  destination_type="ON_AD", promoted_object={"page_id": self.ads.ad_page()},
                                  targeting=targeting, status="ACTIVE")["id"]
            ad = self.api.post(f"{self.api.account}/ads", name=name, adset_id=adset,
                               creative={"creative_id": creative}, status="ACTIVE")["id"]
        except Exception:
            try:
                self.api.post(campaign, status="DELETED")  # bo'sh kampaniya qolmasin
            except Exception:
                log.exception("yarim kampaniya o'chmadi: %s", campaign)
            raise
        extra = json.loads(self.app.kv("extra") or "[]")
        self.app.kv("extra", json.dumps(extra + [[campaign, adset]]))
        if creative_row:
            self.app.q("INSERT INTO ads(ad_id,creative,kind) VALUES(?,?,'main')", ad, creative_row["id"])
            self.app.q("UPDATE creatives SET status='active', started=? WHERE id=?", self.app.clock(), creative_row["id"])
        elif tracked:
            self.app.q("INSERT INTO ads(ad_id,creative,kind) VALUES(?,?,'main')", ad, tracked["creative"])
        if p.get("main_daily_usd") and main_campaign:
            self.api.post(main_campaign, daily_budget=str(round(float(p["main_daily_usd"]) * 100)))
        self.api.post(campaign, status="ACTIVE")
        return f"Yangi kampaniya yoqildi: {name}. Meta tekshiruvi bir necha soat olishi mumkin."

    # ---------- nazorat: qimmat e'lonni o'chirishni taklif qiladi ----------
    def watch(self):
        """O'zi o'chirmaydi. Oxirgi 7 kunni akkauntning 30 kunlik o'rtacha lid narxi bilan solishtiradi."""
        base = self.results(30, "ad")
        leads = sum(r.get("lid", 0) for r in base)
        usual = self.ads.num("target") or (sum(r["sarf_usd"] for r in base) / leads if leads else 0)
        active = {a["id"]: a["name"] for a in self.ads.live_ads() if a.get("effective_status") == "ACTIVE"}
        if not usual or len(active) < 2:  # oxirgi ishlayotgan e'lon o'chirilmaydi
            return
        for r in self.results(7, "ad"):
            ad, spend, got = r.get("ad_id"), r["sarf_usd"], r.get("lid", 0)
            if ad not in active:
                continue
            if not got and spend >= 3 * usual:
                why = f"7 kunda {spend:g}$ sarflandi, lid yo'q (odatda 1 lid {usual:.2f}$)."
            elif got and spend >= 5 * usual and spend / got > 1.7 * usual:
                why = f"7 kunda lid narxi {spend / got:.2f}$, odatdagidan ({usual:.2f}$) ancha qimmat."
            else:
                continue
            if self.app.clock() - float(self.app.kv("warned_" + ad) or 0) < 3 * 86400:
                continue
            self.app.kv("warned_" + ad, self.app.clock())
            self.propose({"kind": "pause_ad", "ad_id": ad, "reason": why})
            return  # bir safarda bittadan

    # ---------- retargeting ----------
    def audience(self):
        """Bot sahifasi formasini ochib, yubormaganlar (90 kun). Bir marta yaratiladi.
        Asl sahifa formasiga Meta ruxsat bermaydi (#2654): u yerda bizda reklama huquqi yo'q."""
        made = self.app.kv("audience")
        if made:
            return made
        forms = [self.cfg.ad_form_id or self.cfg.form_id]

        def rule(event):
            return {"operator": "or", "rules": [{
                "event_sources": [{"id": f, "type": "lead"}], "retention_seconds": 90 * 86400,
                "filter": {"operator": "and", "filters": [{"field": "event", "operator": "eq", "value": event}]}}
                for f in forms]}
        made = self.api.post(f"{self.api.account}/customaudiences", name="Formani ochib yubormaganlar", prefill="1",
                             rule={"inclusions": rule("lead_generation_opened"),
                                   "exclusions": rule("lead_generation_submitted")})["id"]
        self.app.kv("audience", made)
        return made

    # ---------- tayyor taklif ----------
    def propose_launch(self, cid, daily=5.0):
        """Matn tanlangach: yangi kampaniya taklifi. Umumiy byudjet chegarasi saqlanadi."""
        main = self.app.kv("campaign") or self.cfg.campaign_id
        others, main_on = 0.0, False
        for c in self.campaigns():
            if c.get("effective_status") != "ACTIVE":
                continue
            if c["id"] == main:
                main_on = True
            else:
                others += int(c.get("daily_budget") or 0) / 100
        room = self.cap() - others
        p = {"kind": "launch_campaign", "creative_id": cid, "daily_usd": daily, "age_min": 25, "age_max": 65,
             "reason": "Yangi video uchun alohida kampaniya. Auditoriya: O'zbekiston, 25-65, keng (oldingi "
                       "natijalarda 18-24 eng qimmat bo'lgan)."}
        if main_on:
            p["main_daily_usd"] = round(room - daily, 2)
            if p["main_daily_usd"] < 2:
                raise ValueError(f"byudjet yetmaydi: chegara {self.cap():g}$. /byudjet bilan oshiring")
            p["reason"] += f" Eski kampaniya byudjeti {p['main_daily_usd']:g}$ ga tushadi."
        return self.propose(p)

    def rebuild(self, ad_id, name):
        """Mavjud e'lon videosi va matnidan bot sahifasi nomidan yangi kreativ."""
        old = self.api.get(ad_id, fields="creative{video_id,body,title,object_story_spec}")["creative"]
        data = old.get("object_story_spec", {}).get("video_data", {})
        video = data.get("video_id") or old.get("video_id")
        message = data.get("message") or old.get("body")
        if not video or not message:
            raise ValueError("bu e'londan video yoki matnni o'qib bo'lmadi; videoni botga qayta yuboring")
        thumbs = self.api.get(video, fields="thumbnails{uri,is_preferred}").get("thumbnails", {}).get("data", [])
        if not thumbs:
            raise ValueError("video muqovasi topilmadi")
        spec = self.ads.page_spec()
        spec["video_data"] = {"video_id": video, "message": message,
                              "image_url": next((t for t in thumbs if t.get("is_preferred")), thumbs[0])["uri"],
                              "call_to_action": {"type": "SIGN_UP", "value": {
                                  "lead_gen_form_id": self.ads.ad_form(), "link": "https://fb.me/"}}}
        title = data.get("title") or old.get("title")
        if title:
            spec["video_data"]["title"] = title
        return self.api.post(f"{self.api.account}/adcreatives", name=name, object_story_spec=spec)["id"]

    # ---------- kunlik hisobot ----------
    def tick(self):
        now = self.app.local()
        today = f"{now:%Y-%m-%d}"
        if now.hour >= self.cfg.rules_hour and self.app.kv("agent_report") != today:
            self.app.kv("agent_report", today)
            self.ask(REPORT, remember=False)
