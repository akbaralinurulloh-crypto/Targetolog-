"""Meta'ni ulash: bitta tizim foydalanuvchisi tokenini so'raydi, qolganini o'zi topib .env ga yozadi.

Faqat o'qiydi: reklamada hech narsa o'zgarmaydi. Token ekranga chiqarilmaydi.
"""
import os
import re
import sys

from app import Config, load_env
from targetolog import Marketing

ENV = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")


def save(values):
    lines = []
    if os.path.exists(ENV):
        with open(ENV, encoding="utf-8-sig") as f:
            lines = f.read().splitlines()
    lines = [x for x in lines if x.partition("=")[0].strip() not in values]
    with open(ENV, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines + [f"{k}={v}" for k, v in values.items()]) + "\n")


def find_page_and_form(api, adset):
    """Hozirgi e'lonlar qaysi sahifa va qaysi lid formasidan foydalanyapti."""
    page = form = ""
    rows = api.get(f"{adset}/ads", fields="creative{effective_object_story_id,object_story_spec}", limit="50")
    for ad in rows.get("data", []):
        creative = ad.get("creative", {})
        spec = creative.get("object_story_spec", {})
        data = spec.get("video_data") or spec.get("link_data") or {}
        page = page or spec.get("page_id") or creative.get("effective_object_story_id", "").partition("_")[0]
        form = form or data.get("call_to_action", {}).get("value", {}).get("lead_gen_form_id", "")
    return page, form


def connect(api, cfg, token):
    cfg.ads_token = token
    info = api.get(api.account, fields="name,currency")
    print(f"Reklama akkaunti: {info.get('name')} ({info.get('currency')})")
    page, form = find_page_and_form(api, cfg.adset_id)
    if not page:
        raise RuntimeError("e'lonlardan sahifa aniqlanmadi")
    page_token = api.get(page, fields="access_token").get("access_token")
    if not page_token:
        raise RuntimeError("sahifa tokeni berilmadi: tizim foydalanuvchisiga sahifani biriktiring")
    values = {"META_ADS_TOKEN": token, "META_PAGE_ID": page, "META_PAGE_TOKEN": page_token}
    if form:
        values["META_FORM_ID"] = form
    save(values)
    print(f"Sahifa: {page}. Lid formasi: {form or 'topilmadi'}.")


def main():
    load_env()
    cfg = Config(os.environ)
    token = os.environ.get("META_ADS_TOKEN", "").strip().strip("\"'")
    if not re.fullmatch(r"[A-Za-z0-9]{50,}", token):
        print("Meta tokenini joylang (o'ng tugma), keyin Enter:")
        token = input().strip()
    if not re.fullmatch(r"[A-Za-z0-9]{50,}", token):
        sys.exit("Bu token ko'rinishida emas. Qayta urinib ko'ring.")
    try:
        connect(Marketing(cfg), cfg, token)
    except (RuntimeError, OSError) as e:
        sys.exit("Xato: " + str(e).replace(token, "***")[:400])
    print("Saqlandi. Claude'ga 'uladim' deb yozing.")


if __name__ == "__main__":
    main()
