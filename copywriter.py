"""Kopirayter: rahbar bergan izohdan reklama sarlavhasi, trigger va matnni yozadi (Gemini yoki Claude).

Faqat matn yozadi: reklamani yoqmaydi va byudjetga tegmaydi. Matnni rahbar tanlaydi.
"""
import base64
import json
import re
import time
import urllib.error
import urllib.request

GEMINI = "https://generativelanguage.googleapis.com"
MODEL = "claude-opus-5-6"
SYSTEM = (
    "Sen Umra paketini Meta (Facebook/Instagram) reklamasida sotadigan tajribali o'zbek kopirayterisan. "
    "O'zbek tilida (lotin), samimiy, sodda va hurmatli yoz.\n"
    "Qoidalar:\n"
    "1. Narx, chegirma miqdori va to'lov summasini HECH QACHON yozma: narxni operator suhbatda aytadi.\n"
    "2. Faqat izoh va mahsulot ma'lumotida bor faktlarni ishlat. Sana, mehmonxona, masofa, litsenziya, "
    "shifokor, joylar soni kabi narsalarni to'qima.\n"
    "3. Yolg'on shoshilinchlik, kafolat va savob va'da qilish yo'q.\n"
    "4. Meta qoidasi: o'quvchining dini, yoshi, sog'lig'i yoki moliyaviy holati haqida tasdiq qilma "
    "('Siz ...misiz?' shaklida ham).\n"
    "5. Sarlavha 40 belgigacha, trigger (birinchi qator) 80 belgigacha, matn 350 belgigacha: QISQA va LO'NDA, telefonda bir qarashda o'qilsin. Uzun gap yozma, foydani ✅ bilan 3-4 qatorda ber.\n"
    "Maqsad ma'lumot berish emas, SOTIB OLISHGA undash. Matn tuzilishi:\n"
    "a) Hissiyot: birinchi qatorda ko'ngilga tegadigan manzara yoki orzu (Ka'bani ilk ko'rish, "
    "Haramda xotirjam ibodat).\n"
    "b) Og'riq va xavotir: ziyoratga borishda odamlarni o'ylantiradigan narsani umumiy tarzda ayt "
    "(uzoq yo'l, charchoq, ovqat, ota-onaning qiynalishi), o'quvchini ayblamay va qo'rqitmay.\n"
    "c) Yechim: har bir xavotirga ma'lumotdagi aniq fakt bilan javob ber. Fakti yo'q xavotirni ko'tarma.\n"
    "d) Qiymat: qulaylikni quruq sanama, odam evaziga nimaga ega bo'lishini ayt (kuch, vaqt, xotirjamlik, "
    "ibodatga ko'proq imkon), qisqa ro'yxat bilan.\n"
    "e) Chaqiriq: formani to'ldirish oson va majburiyat yuklamaydigan qadam ekanini ayt.\n"
    "3 ta variant har xil turtkiga tayansin: 1) orzu va sog'inch, 2) xavotirni yo'qotish, "
    "3) ota-ona va oila g'amxo'rligi."
)
SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["variantlar"],
    "properties": {"variantlar": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["sarlavha", "trigger", "matn"],
        "properties": {"sarlavha": {"type": "string"}, "trigger": {"type": "string"}, "matn": {"type": "string"}}}}},
}


def request_text(brief, facts):
    return f"Mahsulot ma'lumoti:\n{facts or '(berilmagan)'}\n\nKreativ nima haqida (rahbar izohi):\n{brief}"


VIDEO_NOTE = ("Video ilova qilingan: uni ko'r va eshit, matnni undagi manzara va gaplarga mosla. "
              "Videodan narx, sana yoki va'da olma, mahsulot ma'lumotida yo'q faktni to'qima.")


def parse(text):
    try:
        variants = [{k: str(v[k]).strip() for k in ("sarlavha", "trigger", "matn")}
                    for v in json.loads(text)["variantlar"][:3]]
    except (ValueError, KeyError, TypeError):
        raise RuntimeError("AI javobini o'qib bo'lmadi") from None
    if not variants:
        raise RuntimeError("AI variant bermadi")
    return variants


class GeminiCopywriter:
    watches_video = True

    def __init__(self, key, model="gemini-3.8-flash"):
        self.key, self.model = key, model

    def _open(self, url, data=None, headers=None, timeout=300):
        """(javob sarlavhalari, JSON). Kalit xato matniga chiqmaydi."""
        req = urllib.request.Request(url, data=data, headers={"x-goog-api-key": self.key, **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return getattr(r, "headers", {}), json.loads(r.read().decode() or "{}")
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace").replace(self.key, "***")[:200]
            raise RuntimeError(f"Gemini: {e.code} {detail}") from None
        except (OSError, ValueError) as e:
            raise RuntimeError(f"Gemini: {str(e)[:200]}") from None

    def upload(self, path, wait=5):
        """Videoni Gemini Files API'ga yuklaydi (48 soatda o'zi o'chadi) va tayyor bo'lishini kutadi."""
        with open(path, "rb") as f:
            data = f.read()
        mime = "video/quicktime" if path.lower().endswith(".mov") else "video/mp4"
        headers, _ = self._open(f"{GEMINI}/upload/v1beta/files", json.dumps({"file": {"display_name": "kreativ"}}).encode(),
                                {"Content-Type": "application/json", "X-Goog-Upload-Protocol": "resumable",
                                 "X-Goog-Upload-Command": "start", "X-Goog-Upload-Header-Content-Type": mime,
                                 "X-Goog-Upload-Header-Content-Length": str(len(data))})
        url = headers.get("x-goog-upload-url")
        if not url:
            raise RuntimeError("Gemini: yuklash manzili kelmadi")
        _, res = self._open(url, data, {"X-Goog-Upload-Offset": "0", "X-Goog-Upload-Command": "upload, finalize"},
                            timeout=600)
        info = res["file"]
        for _ in range(60):
            if info.get("state") == "ACTIVE":
                return {"file_data": {"mime_type": mime, "file_uri": info["uri"]}}
            if info.get("state") == "FAILED":
                break
            time.sleep(wait)
            _, info = self._open(f"{GEMINI}/v1beta/{info['name']}")
        raise RuntimeError("Gemini: video tayyor bo'lmadi")

    def write(self, brief, facts, image=None, video=None):
        parts = []
        if video:
            parts += [self.upload(video), {"text": VIDEO_NOTE}]
        if image:
            parts.append({"inline_data": {"mime_type": "image/jpeg", "data": base64.standard_b64encode(image).decode()}})
        parts.append({"text": request_text(brief or "(izoh berilmagan)", facts)})
        shape = '\nFaqat JSON qaytar: {"variantlar":[{"sarlavha":"","trigger":"","matn":""}]}'
        body = {"systemInstruction": {"parts": [{"text": SYSTEM + shape}]}, "contents": [{"parts": parts}],
                "generationConfig": {"responseMimeType": "application/json"}}
        models = [self.model, "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
        for attempt, model in enumerate(models):
            try:
                _, res = self._open(f"{GEMINI}/v1beta/models/{model}:generateContent", json.dumps(body).encode(),
                                    {"Content-Type": "application/json"}, timeout=60 if attempt == 0 else 120)
                break
            except RuntimeError as e:  # band, kvota yoki javob yo'q: tezroq modelga
                if attempt == len(models) - 1 or re.search(r"Gemini: (400|401|403)", str(e)):
                    raise
        answer = (res.get("candidates") or [{}])[0]
        if answer.get("finishReason") != "STOP":
            raise RuntimeError(f"Gemini javobi to'liq emas ({answer.get('finishReason') or 'javob yo`q'})")
        return parse("".join(p.get("text", "") for p in answer["content"]["parts"] if not p.get("thought")))


class Copywriter:
    def __init__(self):
        import anthropic
        self.client = anthropic.Anthropic()

    def write(self, brief, facts, image=None):
        import anthropic
        content = []
        if image:
            content.append({"type": "image", "source": {
                "type": "base64", "media_type": "image/jpeg", "data": base64.standard_b64encode(image).decode()}})
        content.append({"type": "text", "text": request_text(brief, facts)})
        try:
            res = self.client.beta.messages.create(
                model=MODEL, max_tokens=16000, system=SYSTEM, thinking={"type": "adaptive"},
                output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}},
                betas=["server-side-fallback-2026-07-01"], fallbacks="default",
                messages=[{"role": "user", "content": content}])
        except anthropic.APIError as e:
            raise RuntimeError(f"AI: {str(e)[:200]}") from None
        if res.stop_reason != "end_turn":
            raise RuntimeError(f"AI javobi to'liq emas ({res.stop_reason})")
        return parse("".join(b.text for b in res.content if b.type == "text"))
