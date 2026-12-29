"""Operator yozgan izohni AI o'qiydi: xulosa, bosqich taklifi, keyingi aloqa sanasi va takrorlash.

Hech narsa o'zicha saqlanmaydi: bosqich tugmasi bosilgandagina lid ko'chadi.
"""
import html
import json
import logging
import re
from datetime import datetime

log = logging.getLogger("notes")
PHONE = re.compile(r"\+?\d[\d\s()\-]{6,}\d")
# "39 lid ni ber", "lid 39", "#39 lidni ko'rsat"
ASK_LEAD = re.compile(r"\s*(?:[#№]?\s*(\d{1,5})\s*[- ]?\s*(?:lid|лид)(?:ni|ни)?|(?:lid|лид)\s*[#№]?\s*(\d{1,5})(?:\s*-?\s*(?:ni|ни))?)"
                      r"(?:\s*(?:ni|ни))?(?:\s+(?:ber\w*|ko['‘’ʻ]?rsat\w*|chiqar\w*|och\w*|бер\w*|курсат\w*))?\s*[.!?]*\s*", re.I)

# ko'chirish buyrug'i: "o'tkaz/sur/ko'chir" so'zi yoki lid raqami qatnashgan gap
MOVE = re.compile(r"(o['‘’ʻ`]?t[qk]?[aá]z|o['‘’ʻ`]?tqiz|o['‘’ʻ`]?tkiz|ko['‘’ʻ`]?chir|\bsur(ib)?\b|ўтказ|кўчир|перенес|перевед|перемест)", re.I)
LID_REF = re.compile(r"[#№]\s*\d{1,5}|\b\d{1,5}\s*[- ]?\s*(?:lid|лид)|\b(?:lid|лид)\s*[#№]?\s*\d{1,5}", re.I)

COMMAND = """Sen CRM botining buyruq o'quvchisisan. Rahbar yozgan gapni tushun: u lidni boshqa bosqichga
o'tkazishni xohlayaptimi (to'g'ridan-to'g'ri buyruq yoki "51 lid ofisga keladi" kabi xabar)?
Gap o'zbekcha (lotin yoki kirill) yoki ruscha, xatolar bilan bo'lishi mumkin.

Bosqichlar:
{stages}

Faqat JSON qaytar:
{{"move": true yoki false (savol, so'rov, reklama yoki byudjet haqida gap bo'lsa false),
 "lids": [gapda aytilgan lid raqamlari; aytilmagan bo'lsa bo'sh],
 "stage": "bosqich kaliti",
 "date": "keyingi aloqa vaqti YYYY-MM-DD HH:MM (soat aytilmagan bo'lsa 10:00); aytilmagan bo'lsa bo'sh",
 "repeat_days": faqat "har ...", "haftada bir" kabi TAKRORIY so'ralsa kun soni (haftada bir = 7); "bir haftadan keyin" takror emas, unda 0}}
"""

PROMPT = """Sen Umra safari sotuvchi kompaniya CRM yordamchisisan. Operator mijoz bilan gaplashib, izoh yozdi.
Izoh o'zbekcha (lotin yoki kirill), ruscha, xatolar bilan bo'lishi mumkin. Ma'nosini tushun.

Bosqich kalitlari:
new - hali gaplashilmagan; noanswer - telefonni ko'tarmadi / javob bermadi; contacted - gaplashildi;
sent - Telegramdan ma'lumot yuborildi; thinking - o'ylayapti, keyinroq boradi, maslahatlashadi, pul yig'yapti;
remind - izohda "eslatib tur", "eslatma ber" deyilgan bo'lsa, thinking va contacted o'rniga aynan shu tanlanadi;
willcome - ofisga kelmoqchi; came - ofisga kelib bo'ldi; deposit - zaklad yoki pasport berdi;
sold - to'liq sotildi; rejected - olmaydi, qiziqmaydi, adashib qoldirgan.

Faqat JSON qaytar:
{"is_note": true yoki false,
 "summary": "operator izohining qisqa, aniq xulosasi, o'zbek lotin yozuvida",
 "stage": "eng mos bosqich kaliti",
 "date": "YYYY-MM-DD HH:MM" yoki null,
 "repeat_days": butun son yoki null}

Qoidalar:
- is_note=false faqat matn mijoz haqida emas, botga buyruq yoki savol bo'lsa (byudjet, reklama, hisobot...).
- date: keyingi aloqa vaqti. "bir haftadan so'ng", "keyingi juma", "oy boshida", "bahorda" kabi gaplardan hisobla.
  Soat aytilmasa 10:00. Vaqt haqida hech gap bo'lmasa null. O'tgan vaqt qaytarma.
- repeat_days: takroriy eslatma so'ralsa ("haftada bir marta eslatib tur" = 7, "oyda bir" = 30), aks holda null.
  Takror so'ralib sana aytilmasa, date = hozirdan repeat_days keyin.
- Izohda yo'q narsani o'ylab topma."""


def analyze(app, text, lead, pressed=""):
    """AI javobi: {is_note, summary, stage, next_at, repeat_days}. Ishlamasa xato ko'taradi."""
    now = app.local()
    week = ("dushanba", "seshanba", "chorshanba", "payshanba", "juma", "shanba", "yakshanba")[now.weekday()]
    user = (f"Hozir: {now:%Y-%m-%d %H:%M}, {week}.\nLidning hozirgi bosqichi: {lead['stage']}.\n"
            f"Operator bosgan tugma: {pressed or 'yoq'}.\nIzoh: {PHONE.sub('***', text)[:800]}")
    res = app.ai({"systemInstruction": {"parts": [{"text": PROMPT}]},
                  "contents": [{"role": "user", "parts": [{"text": user}]}],
                  "generationConfig": {"responseMimeType": "application/json", "temperature": 0.1}})
    raw = "".join(p.get("text", "") for p in res["candidates"][0]["content"]["parts"] if not p.get("thought"))
    data = json.loads(raw[raw.index("{"):raw.rindex("}") + 1])
    next_at = None
    if data.get("date"):
        try:
            stamp = datetime.strptime(str(data["date"])[:16], "%Y-%m-%d %H:%M").replace(tzinfo=now.tzinfo).timestamp()
            next_at = stamp if app.clock() < stamp < app.clock() + 400 * 86400 else None
        except ValueError:
            pass
    repeat = data.get("repeat_days")
    repeat = repeat if isinstance(repeat, int) and 0 < repeat <= 180 else None
    if repeat and not next_at:
        next_at = app.clock() + repeat * 86400
    return dict(is_note=data.get("is_note") is not False, summary=str(data.get("summary") or "")[:400],
                stage=str(data.get("stage") or ""), next_at=next_at, repeat_days=repeat)


def command(app, uid, m):
    """"51 lidni ofisga keladiga o'tkaz" — tugmasiz, darhol ko'chiradi. Buyruqqa o'xshamasa False."""
    text = (m.get("text") or "").strip()[:500]
    if not app.ai or not (MOVE.search(text) or LID_REF.search(text)) or ASK_LEAD.fullmatch(text):
        return False
    if not app.one("SELECT 1 FROM operators WHERE tg_id=? AND approved=1", uid) and uid != app.cfg.owner_id:
        return False
    asked = (m.get("reply_to_message") or {}).get("text") or ""
    about = re.search(r"[Ll]id #(\d+)", asked)
    pend = app.one("SELECT lead_id FROM pending WHERE tg_id=?", uid)
    current = int(about[1]) if about else pend["lead_id"] if pend else 0
    app.safe_send(uid, "⏳ Tushunyapman…")
    app.spawn(lambda: move(app, uid, m, text, current))
    return True


def move(app, uid, m, text, current):
    now = app.local()
    stages = "\n".join(f"{key} = {title}" for key, title in app.STAGES.items())
    try:
        res = app.ai({"systemInstruction": {"parts": [{"text": COMMAND.format(stages=stages)
                                                      + f"\nHozir: {now:%Y-%m-%d %H:%M, %A}."}]},
                      "contents": [{"role": "user", "parts": [{"text": PHONE.sub("***", text)}]}],
                      "generationConfig": {"responseMimeType": "application/json", "temperature": 0}})
        parts = res["candidates"][0]["content"]["parts"]
        found = json.loads("".join(p.get("text", "") for p in parts if not p.get("thought")))
        lids = [int(x) for x in found.get("lids") or []][:20] or ([current] if current else [])
        stage = found.get("stage")
    except Exception as e:
        log.warning("buyruq tahlili: %s", str(e)[:200])
        app.safe_send(uid, "AI hozir javob bermadi. Qayta yozing yoki kartochkadagi tugmani bosing.")
        return
    if not found.get("move") or stage not in app.STAGES:
        # ko'chirish emas ekan: odatdagi yo'ldan boradi
        if not reply_note(app, uid, m):
            if app.one("SELECT 1 FROM pending WHERE tg_id=?", uid):
                app.handle_text(uid, text)
            elif uid == app.cfg.owner_id and app.ads and app.ads.agent:
                app.ads.agent.ask(text)
            else:
                app.safe_send(uid, "Tushunmadim. Masalan: <code>51 lidni ofisga keladiga o'tkaz</code>")
        return
    if not lids:
        app.safe_send(uid, "Qaysi lid? Masalan: <code>51 lidni ofisga keladiga o'tkaz</code>")
        return
    try:
        date = datetime.strptime(str(found.get("date") or "")[:16], "%Y-%m-%d %H:%M")
        next_at = date.replace(tzinfo=now.tzinfo).timestamp()
    except ValueError:
        next_at = None
    if next_at and next_at <= app.clock():
        next_at = None
    repeat = max(0, min(int(found.get("repeat_days") or 0), 60)) or None
    for lid in lids:
        move_one(app, uid, lid, stage, next_at, repeat, single=len(lids) == 1)


def move_one(app, uid, lid, stage, next_at, repeat, single):
    lead = app.one("SELECT * FROM leads WHERE id=?", lid)
    if not lead:
        app.safe_send(uid, f"Lid #{lid} topilmadi.")
        return
    if uid != app.cfg.owner_id and lead["operator_id"] != uid:
        app.safe_send(uid, f"Lid #{lid} sizga biriktirilmagan.")
        return
    app.q("DELETE FROM pending WHERE tg_id=?", uid)
    was = app.STAGES[lead["stage"]]
    if stage == "noanswer":
        app.safe_send(uid, f"Lid #{lid} → {app.STAGES[stage]}. {app.no_answer(lid, uid)}")
    elif stage in ("rejected", "sold"):  # sabab yoki summa kerak
        app.q("INSERT INTO pending VALUES(?,?,?,NULL,?,'choose')", uid, lid, stage, lead["note"])
        app.kv(f"draft:{uid}", json.dumps(dict(lead=lid, next_at=None, repeat_days=None)))
        choose(app, uid, lid, stage)
    else:
        app.set_stage(lid, uid, stage, lead["note"], next_at, repeat_days=repeat)
        message = saved(app, lid, stage, next_at, repeat) + f"\nOldin: {was}"
        if single and not next_at and stage in app.NEEDS_DATE:
            app.q("INSERT INTO pending VALUES(?,?,?,NULL,?,'date')", uid, lid, stage, lead["note"])
            message += "\nEslatma vaqtini yozsangiz qo'shaman (masalan <code>ertaga 10:00</code>), kerak bo'lmasa /bekor"
        app.safe_send(uid, message)


def reply_note(app, uid, m):
    """Bot "Lid #51: ... xulosasini yozing" degan (yoki kartochka) xabarga javob qilib yozilgan gap —
    shu lidning izohi. Boshqa xabar bo'lsa False."""
    asked = (m.get("reply_to_message") or {}).get("text") or ""
    text = (m.get("text") or "").strip()[:500]
    found = re.search(r"Lid #(\d+)", asked)
    if not found or not text or text.startswith("/") or not ("xulosa" in asked.lower() or f"{found[0]} · " in asked):
        return False
    lid = int(found[1])
    lead = app.one("SELECT * FROM leads WHERE id=?", lid)
    op = app.one("SELECT 1 FROM operators WHERE tg_id=? AND approved=1", uid)
    if not lead:
        app.safe_send(uid, f"Lid #{lid} topilmadi.")
        return True
    if uid != app.cfg.owner_id and not (op and lead["operator_id"] == uid):
        app.safe_send(uid, "Bu lid sizga biriktirilmagan.")
        return True
    pend = app.one("SELECT * FROM pending WHERE tg_id=? AND lead_id=?", uid, lid)
    app.q("UPDATE leads SET note=?, dirty=1 WHERE id=?", text, lid)
    app.event(lid, uid, "izoh", text)
    app.safe_send(uid, f"✅ Lid #{lid}: izoh saqlandi.")
    if lead["stage"] in ("sold", "rejected"):
        app.q("DELETE FROM pending WHERE tg_id=? AND lead_id=?", uid, lid)
        return True
    pressed = pend["stage"] if pend else ""
    if app.ai:  # izohdan xulosa va bosqich tugmalari
        app.q("INSERT OR REPLACE INTO pending VALUES(?,?,?,NULL,?,'thinking')", uid, lid, pressed, text)
        app.spawn(lambda: suggest(app, uid, lid, pressed, text))
    elif pend and pend["step"] == "note" and pressed:
        app.handle_text(uid, text)
    return True


def show_lead(app, uid, text):
    """"39 lid ni ber" — kartochkani tugmalari bilan yuboradi. Boshqa gap bo'lsa False."""
    m = ASK_LEAD.fullmatch(text or "")
    if not m:
        return False
    lid = int(m[1] or m[2])
    lead = app.one("SELECT * FROM leads WHERE id=?", lid)
    op = app.one("SELECT 1 FROM operators WHERE tg_id=? AND approved=1", uid)
    if uid != app.cfg.owner_id and not (lead and op and lead["operator_id"] == uid):
        app.safe_send(uid, "Bu lid sizga biriktirilmagan.")
    elif not lead:
        app.safe_send(uid, f"Lid #{lid} topilmadi.")
    else:
        app.q("DELETE FROM pending WHERE tg_id=?", uid)
        app.safe_send(uid, app.card(lead, True), app.buttons(lead))
        if app.ai and lead["stage"] not in ("sold", "rejected"):
            app.q("INSERT OR REPLACE INTO pending VALUES(?,?,'',NULL,NULL,'note')", uid, lid)
            app.safe_send(uid, f"Lid #{lid}: suhbat xulosasini yozsangiz, bosqich taklif qilaman. (/bekor)")
    return True


def suggest(app, uid, lid, pressed, text):
    """Izoh yozilgach: AI xulosa va bosqich tugmalarini yuboradi (alohida oqimda ishlaydi)."""
    lead = app.one("SELECT * FROM leads WHERE id=?", lid)
    try:
        found = analyze(app, text, lead, pressed)
    except Exception as e:
        log.warning("izoh tahlili: %s", str(e)[:200])
        found = None
    waiting = app.one("SELECT * FROM pending WHERE tg_id=? AND lead_id=? AND step='thinking'", uid, lid)
    if not waiting or waiting["note"] != text:
        return  # bu orada bekor qilingan yoki boshqa lidga o'tilgan
    if found and not found["is_note"] and uid == app.cfg.owner_id and app.ads and app.ads.agent:
        app.q("UPDATE pending SET step='note', note=NULL WHERE tg_id=?", uid)
        app.ads.agent.ask(text)
        app.safe_send(uid, f"Eslatma: lid #{lid} uchun xulosa hali yozilmagan. Kerak bo'lmasa /bekor")
        return
    app.q("UPDATE pending SET step='choose' WHERE tg_id=?", uid)
    found = found or dict(summary="", stage=pressed, next_at=None, repeat_days=None)
    app.kv(f"draft:{uid}", json.dumps(dict(lead=lid, next_at=found["next_at"], repeat_days=found["repeat_days"])))
    stages = app.STAGES
    best = found["stage"] if found["stage"] in stages and found["stage"] != "new" else pressed
    lines = [f"<b>Lid #{lid}</b>"]
    if found["summary"]:
        lines.append(f"📝 Xulosa: {html.escape(found['summary'])}")
    else:
        lines.append("AI hozir javob bermadi, bosqichni o'zingiz tanlang.")
    if best:
        lines.append(f"👉 Taklif: <b>{stages[best]}</b>")
    if found["next_at"]:
        every = f", keyin har {found['repeat_days']} kunda" if found["repeat_days"] else ""
        lines.append(f"⏰ Eslatma: {app.local(found['next_at']):%d.%m.%Y %H:%M}{every}")
    lines.append("Qaysi bosqichga o'tkazay?")
    rest = [(title, f"go:{lid}:{key}") for key, title in stages.items() if key not in ("new", best)]
    rows = [[("✅ " + stages[best], f"go:{lid}:{best}")]] if best else []
    rows += [rest[i:i + 2] for i in range(0, len(rest), 2)]
    app.safe_send(uid, "\n".join(lines), rows)


def choose(app, uid, lid, stage):
    """Taklif ostidagi bosqich tugmasi bosildi."""
    pend = app.one("SELECT * FROM pending WHERE tg_id=? AND lead_id=? AND step='choose'", uid, lid)
    draft = json.loads(app.kv(f"draft:{uid}") or "{}")
    if not pend or draft.get("lead") != lid or stage not in app.STAGES:
        return "Bu taklif eskirgan. Izohni qayta yozing."
    note, next_at = pend["note"], draft.get("next_at")
    if next_at and next_at <= app.clock():
        next_at = None
    if stage == "noanswer":
        app.q("UPDATE leads SET note=?, repeat_days=NULL WHERE id=?", note, lid)
        app.q("DELETE FROM pending WHERE tg_id=?", uid)
        message = f"Saqlandi: lid #{lid} → {app.STAGES[stage]}. {app.no_answer(lid, uid)}"
    elif stage == "rejected":
        app.q("UPDATE pending SET stage=?, step='choose_reason' WHERE tg_id=?", stage, uid)
        app.safe_send(uid, f"Lid #{lid}: rad sababini tanlang.",
                      [[(v, f"why:{lid}:{k}")] for k, v in app.REASONS.items()])
        return ""
    elif stage == "sold":
        app.q("UPDATE pending SET stage=?, step='money' WHERE tg_id=?", stage, uid)
        app.safe_send(uid, "Necha kishi va jami komissiya, $? Masalan: <code>2 70</code>")
        return ""
    elif stage in app.NEEDS_DATE and not next_at:
        app.q("UPDATE pending SET stage=?, step='date' WHERE tg_id=?", stage, uid)
        app.safe_send(uid, "Keyingi aloqa qachon? Masalan: <code>ertaga 10:00</code> yoki <code>bir haftadan keyin</code>")
        return ""
    else:
        app.set_stage(lid, uid, stage, note, next_at, repeat_days=draft.get("repeat_days"))
        app.q("DELETE FROM pending WHERE tg_id=?", uid)
        message = saved(app, lid, stage, next_at, draft.get("repeat_days"))
    app.safe_send(uid, message)
    return "Saqlandi"


def saved(app, lid, stage, next_at=None, repeat_days=None):
    text = f"Saqlandi: lid #{lid} → {app.STAGES[stage]}"
    if next_at:
        text += f"\n⏰ Eslatma: {app.local(next_at):%d.%m.%Y %H:%M}"
    if repeat_days:
        text += f", keyin har {repeat_days} kunda"
    return text


def date_from_sentence(app, uid, lid, text):
    """Sana bosqichida oddiy tahlil tushunmagan gap: AI dan so'raladi (alohida oqimda)."""
    lead = app.one("SELECT * FROM leads WHERE id=?", lid)
    try:
        found = analyze(app, "Keyingi aloqa vaqti: " + text, lead)
    except Exception as e:
        log.warning("sana tahlili: %s", str(e)[:200])
        found = None
    pend = app.one("SELECT * FROM pending WHERE tg_id=? AND lead_id=? AND step='date'", uid, lid)
    if not pend:
        return
    if not found or not found["next_at"]:
        app.safe_send(uid, f"Lid #{lid}: sanani tushunmadim. Masalan: <code>ertaga 10:00</code> yoki "
                           "<code>bir haftadan keyin</code>. Bekor qilish: /bekor")
        return
    note = pend["note"]
    if len(text.split()) > 3:  # sanadan boshqa gap ham bor: izohga qo'shiladi
        note = f"{note}. {text}"[:500] if note else text[:500]
    app.set_stage(lid, uid, pend["stage"], note, found["next_at"], pend["reason"],
                  repeat_days=found["repeat_days"])
    app.q("DELETE FROM pending WHERE tg_id=?", uid)
    app.safe_send(uid, saved(app, lid, pend["stage"], found["next_at"], found["repeat_days"]))
