# Muhtasham AI targetolog va lid tizimi

Siz kreativ va byudjet berasiz. Tizim Meta'da reklamani yoqadi, lidni operatorga beradi, sotuvgacha eslatadi va ROI/ROMI ni hisoblaydi.

Reja: REJA.md. Hozirgi bosqichni ishga tushirish: BOSHLASH.md. Targetolog qismi `TARGETOLOG=1` bo'lmaguncha o'chiq.

Kreativ: `creatives` papkasiga video va shu nomli .txt izoh, yoki botga (20 MB gacha). Matnni `copywriter.py` yozadi (GEMINI_API_KEY yoki ANTHROPIC_API_KEY kerak).

Python 3.10+. Sinov: `python -m unittest test_app test_targetolog`

> **Holati:** soxta Telegram va Meta bilan sinovdan o'tgan. Haqiqiy Meta akkauntida hali ishlatilmagan —
> birinchi marta pastdagi "Birinchi ishga tushirish" tartibi bilan tekshiring.

## Kundalik ish (rahbar)
1. Botga video yoki rasm yuboring, izohiga reklama matnini yozing (fayl 20 MB gacha).
2. `/byudjet 20` — kunlik byudjet, `/narx 2` — bitta lid uchun maqbul narx ($).
3. `/reklama` → **Tasdiqlash**. Shundan keyin pul sarflanadi.
4. Sotuvda operator summa va foydani yozadi. `/roi`, `/kreativlar`, `/tahlil` — natija.

| Buyruq | Vazifasi |
|---|---|
| `/stop` | Barcha reklamani to'xtatadi |
| `/roi 30` | Sarf, lid narxi, ROMI, ROI (oxirgi 30 kun) |
| `/xarajat 300 oylik` | Reklamadan tashqari xarajat (ROI uchun) |
| `/operatorlar`, `/egasiz` | Operatorni o'chirish, egasiz lidlarni taqsimlash |
| `/hisobot`, `/eksport` | Kunlik hisobot, Excel fayli |

Operator: `/ish`, `/dam`, `/mening`, `/yangi Ism, telefon, manba`, `/bekor`.

## Agent o'zi nima qiladi
- Bitta lid kampaniyasi, keng auditoriya, lid formasini o'zi yaratadi, bir vaqtda 5 tagacha kreativ.
- Kuniga bir marta kreativni o'chiradi: 2×T sarflab lid yo'q; 3 kunda lid narxi 1,5×T dan qimmat;
  10+ liddan 60% sifatsiz; 4 kunda Meta deyarli ko'rsatmagan. O'rniga navbatdagisini yoqadi.
- Byudjetni oshirish va retargetingni (formani ochib yubormaganlar) faqat **so'rab** yoqadi.
- `META_DATASET_ID` berilsa, "Ofisga keladi / keldi / Sotildi" natijalarini Meta'ga qaytaradi.

## Nima qilmaydi
- Sotuvni yoki lid narxini kafolatlamaydi.
- Raqobatchilar reklamasini o'zi ko'ra olmaydi.
- Lookalike va video ko'rganlar auditoriyasini yaratmaydi.
- AI (`/tahlil`, kreativ bahosi) faqat maslahat beradi; videoning o'zini emas, muqova kadrini ko'radi.
  AI'ga raqamlar, shaharlar va reklama matnlari yuboriladi, ism va telefon yuborilmaydi.

## O'rnatish
Kalitlarni faqat server sozlamalariga yozing — chatga yoki GitHub'ga emas.

**Telegram:** @BotFather → /newbot. Topics yoqilgan guruh oching, botni **Manage topics** va
**Delete messages** huquqi bilan admin qiling. Botga `/start`, guruhda `/setup`.
`OWNER_ID`, `TG_GROUP_ID` ni `/id` bilan bilasiz.

**Meta:**
1. developers.facebook.com → ilova. Ruxsatlar: `leads_retrieval`, `pages_manage_metadata`, `pages_show_list`,
   `pages_read_engagement`, `pages_manage_ads`, `ads_management`.
2. Business Manager → System User: sahifa va reklama akkauntini biriktiring.
   Page token → `META_PAGE_TOKEN`, `ads_management` tokeni → `META_ADS_TOKEN`.
3. Webhooks → Page → `https://<server>/webhook`, `leadgen` ga obuna. Keyin
   `POST /{page-id}/subscribed_apps?subscribed_fields=leadgen`. Ilovani **Live** qiling.
4. Sahifada "Lead generation terms" ni qabul qiling. Reklama akkaunti valyutasi **USD** bo'lishi shart.
5. Reklama akkauntida o'zingiz **sarf limiti** qo'ying — bu botdan mustaqil himoya.

**Server (Render):** yopiq GitHub repozitoriy → New → Blueprint. Bitta nusxada ishlashi kerak.
O'rnatishdan oldin shaxsiy ma'lumotlarni chet elda saqlash shartlarini yurist bilan tekshiring.
UptimeRobot kabi tashqi kuzatuv ulang: server o'chsa, bot o'zi xabar bera olmaydi.

## Birinchi ishga tushirish
1. [Lead Ads Testing Tool](https://developers.facebook.com/tools/lead-ads-testing) bilan sinov lidi yuboring.
2. Akkaunt sarf limitini kichik qo'ying, `/byudjet 5`, bitta kreativ, `/reklama`.
3. Ads Manager'da tekshiring: kampaniya, hudud, yosh, byudjet, forma, reklama matni. Darhol `/stop` qilib
   ko'ring va to'xtaganini tasdiqlang. Xato kelsa, bot yuborgan Meta xabarini saqlang.
4. `META_DATASET_ID` uchun avval `META_TEST_EVENT_CODE` bilan Events Manager'da tekshiring.
