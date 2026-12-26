"""Bot tokenini .env fayliga yozadi. Token faqat shu kompyuterda qoladi."""
import os
import re

path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
token = input("Tokenni shu yerga qo'ying (o'ng tugma) va Enter bosing: ").strip()
if not re.fullmatch(r"\d+:[\w-]{30,}", token):
    raise SystemExit("Bu token ko'rinishida emas. @BotFather yuborgan qatorni to'liq nusxalang.")
with open(path, encoding="utf-8-sig") as f:
    text = f.read()
text, found = re.subn(r"(?m)^TG_BOT_TOKEN=.*$", "TG_BOT_TOKEN=" + token, text)
if not found:
    text += "\nTG_BOT_TOKEN=" + token + "\n"
with open(path, "w", encoding="utf-8") as f:
    f.write(text)
print("Saqlandi.")
