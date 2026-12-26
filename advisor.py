"""Ixtiyoriy AI maslahatchi (Claude): kreativni baholaydi va natijalarni tahlil qiladi.

U faqat maslahat beradi: reklamani yoqmaydi, o'chirmaydi va byudjetga tegmaydi.
"""
import base64
import html
import logging
import threading

import anthropic

log = logging.getLogger("advisor")

MODEL = "claude-opus-5-6"
SYSTEM = (
    "Sen O'zbekistondagi Umra va Haj turlari sotadigan Muhtasham firmasining Meta reklamasi bo'yicha "
    "tajribali targetologisan. O'zbek tilida (lotin), sodda va qisqa yoz. Faqat berilgan ma'lumotga tayan; "
    "ma'lumot kam bo'lsa, shuni ochiq ayt va raqam to'qima. Markdown ishlatma."
)


class Advisor:
    def __init__(self, send):
        self.send = send  # rahbarga xabar yuboruvchi funksiya
        self.client = anthropic.Anthropic()

    def ask(self, content):
        res = self.client.beta.messages.create(
            model=MODEL, max_tokens=16000, system=SYSTEM,
            thinking={"type": "adaptive"}, output_config={"effort": "medium"},
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            messages=[{"role": "user", "content": content}])
        if res.stop_reason == "refusal":
            return "AI bu so'rovga javob bermadi."
        text = "".join(b.text for b in res.content if b.type == "text").strip()
        if res.stop_reason == "max_tokens":
            text += "\n\n(javob to'liq sig'madi)"
        return text or "AI bo'sh javob qaytardi."

    def _background(self, title, content):
        def work():
            try:
                text = self.ask(content)
            except anthropic.APIError as e:
                log.warning("AI: %s", e)
                self.send("⚠️ AI tahlil ishlamadi: " + html.escape(str(e)[:200]))
                return
            for i in range(0, len(text), 3000):
                self.send((f"<b>{title}</b>\n" if not i else "") + html.escape(text[i:i + 3000]))

        threading.Thread(target=work, daemon=True).start()

    def review(self, cid, kind, caption, image, ext):
        content = []
        if image:
            content.append({"type": "image", "source": {
                "type": "base64", "media_type": "image/png" if ext == ".png" else "image/jpeg",
                "data": base64.standard_b64encode(image).decode()}})
        note = ("Bu videoning faqat muqova kadri; videoning o'zini ko'rmayapsan, buni aytib o't. "
                if kind == "video" else "")
        content.append({"type": "text", "text": (
            f"{note}Reklama matni:\n{caption}\n\n10 ballik baho ber va tekshir: ilk e'tibor, taklif, sana (narx yozilmasligi kerak), "
            "litsenziya №007, Madina va Makkadagi shifokor xizmati, harakatga chaqiriq. Meta reklama qoidalariga "
            "zid joyi bo'lsa ayt. Oxirida yaxshilangan matn variantini yoz.")})
        self._background(f"Kreativ #{cid} bahosi", content)

    def analyze(self, data):
        self._background("AI tahlil", [{"type": "text", "text": (
            "Quyida oxirgi 30 kunlik reklama va sotuv ma'lumoti (JSON):\n" + data + "\n\nAyt: 1) qaysi kreativ va "
            "auditoriya sotib oladiganlarga yaqin; 2) pul qayerda isrof bo'lyapti; 3) rad sabablariga ko'ra matnda "
            "nimani o'zgartirish kerak; 4) keyingi hafta sinash uchun 3 ta yangi kreativ g'oyasi.")}])
