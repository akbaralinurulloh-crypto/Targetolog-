# 0 va 1-bosqich: ishga tushirish

## 0-bosqich. Tayyorgarlik
- [ ] Telegramda @BotFather → `/newbot` → nom bering → token oling. Tokenni chatga yubormang.
- [ ] Yangi guruh oching (masalan "Umra lidlar"), sozlamalarda **Topics** ni yoqing.
- [ ] Botni guruhga admin qiling: **Manage topics** va **Delete messages**.
- [ ] Operatorning ish vaqti va dam olish kunini aniqlang.
- [ ] 2-bosqich uchun: Facebook sahifangiz uchun maxfiylik siyosati sahifasi kerak bo'ladi.
- [ ] Server (24/7): ma'lumot saqlash talabini yurist bilan aniqlang. 1-bosqich sinovi uchun shu kompyuter yetadi.

## 1-bosqich. Botni ishga tushirish
1. `.env` faylini Bloknotda oching, `TG_BOT_TOKEN=` dan keyin tokenni yozing va saqlang.
2. `ishga-tushirish.bat` ni ikki marta bosing. Oynada "bot ishga tushdi" chiqishi kerak. Oyna ochiq tursin.
3. Botga shaxsiy chatda `/id` yozing. `user_id` raqamini `.env` dagi `OWNER_ID=` ga yozing.
4. Guruhda `/id` yozing. `chat_id` raqamini (minus bilan) `TG_GROUP_ID=` ga yozing.
5. Oynani yopib, `ishga-tushirish.bat` ni qayta bosing.
6. Botga `/start` yozing. Guruhda `/setup` yozing: 9 ta bosqich mavzusi ochiladi.
7. Operator botga `/start` yozadi, siz **Tasdiqlash** ni bosasiz.

## Ishlatish
- Mijoz qo'shish (operator): `/yangi Ali Valiyev, 901234567, Instagram`
- Kartadagi tugma bilan bosqichni tanlang, xulosani matn yoki ovozli xabar qilib yuboring.
- Sanani `28.12 14:00` ko'rinishida yozing.
- Sotuvda kishi soni va komissiya: `2 70`
- Siz: `/hisobot`, `/eksport`. Operator: `/mening`, `/dam`, `/ish`.

Hozir Meta lidlari o'zi tushmaydi (2-bosqich). Kompyuter yoki oyna yopilsa, bot to'xtaydi.

## 1-bosqich tayyor mezoni
3 ish kuni haqiqiy mijozlar shu botda yuritiladi:
- [ ] har bir mijozning kartasi bor va guruhda to'g'ri mavzuda turibdi;
- [ ] eslatmalar vaqtida keldi;
- [ ] operator qiynalgan joylar yozib olindi;
- [ ] kechki hisobot haqiqatga mos.

Zaxira: `lids.db` faylida barcha ma'lumot turadi, har kuni nusxa oling.
