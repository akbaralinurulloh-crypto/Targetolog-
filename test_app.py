import hashlib
import hmac
import json
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

import dashboard
from app import App, Config, make_server, parse_fields

TZ = timezone(timedelta(hours=5))


class FakeTG:
    def __init__(self):
        self.calls, self.n = [], 100

    def call(self, method, **p):
        self.calls.append((method, p))
        self.n += 1
        return {"message_id": self.n, "message_thread_id": self.n}

    def texts(self, chat):
        return [p["text"] for m, p in self.calls if m == "sendMessage" and p["chat_id"] == chat]


class FakeMeta:
    def __init__(self):
        self.data, self.fail = {}, False

    def lead(self, i):
        if self.fail:
            raise RuntimeError("down")
        return self.data[str(i)]

    def recent(self, since):
        return list(self.data.values())


def raw(i, phone="901234567", name="Ali"):
    return {"id": i, "ad_name": "video 2", "field_data": [
        {"name": "full_name", "values": [name]}, {"name": "phone_number", "values": [phone]},
        {"name": "qaysi_shahardan", "values": ["Namangan"]}, {"name": "qachon_bormoqchisiz", "values": ["Yanvar"]}]}


OWNER, A, B, GROUP = 1, 11, 12, -100


class Flow(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 24, 12, 0, tzinfo=TZ).timestamp()
        cfg = Config({"DB_PATH": ":memory:", "OWNER_ID": str(OWNER), "TG_GROUP_ID": str(GROUP),
                      "META_APP_SECRET": "s", "META_VERIFY_TOKEN": "v"})
        self.tg, self.meta = FakeTG(), FakeMeta()
        self.app = App(cfg, self.tg, self.meta, clock=lambda: self.now)
        for uid in (A, B):
            self.msg(uid, "/start")
            self.press(OWNER, f"approve:{uid}")
        self.msg(OWNER, "/setup", chat={"id": GROUP, "type": "supergroup"})

    def msg(self, uid, text, chat=None):
        self.app.handle_update({"message": {"from": {"id": uid, "first_name": f"op{uid}"},
                                            "chat": chat or {"id": uid, "type": "private"}, "text": text}})

    def press(self, uid, data):
        self.app.handle_update({"callback_query": {"id": "c", "from": {"id": uid}, "data": data}})

    def test_owner_sentence_is_not_swallowed_by_a_pending_date(self):
        asked = []
        self.app.ads = type("Ads", (), {"agent": type("Bot", (), {"ask": lambda _, t: asked.append(t)})()})()
        self.app.q("INSERT INTO pending VALUES(?,?,?,NULL,NULL,?)", OWNER, 1, "contacted", "date")
        self.app.handle_text(OWNER, "budjetni 10$ qil")
        self.assertEqual(asked, ["budjetni 10$ qil"])
        self.assertIn("/bekor", self.tg.texts(OWNER)[-1])
        self.assertEqual(self.app.one("SELECT step FROM pending WHERE tg_id=?", OWNER)["step"], "date")

    def test_date_in_plain_uzbek(self):
        when = lambda text: (lambda ts: ts and f"{self.app.local(ts):%d.%m %H:%M}")(self.app.parse_when(text))
        for text, want in (("Ertaga soat 10:00 da", "25.12 10:00"), ("ertaga 10 da", "25.12 10:00"),
                           ("ertaga", "25.12 10:00"), ("bugun soat 15 da", "24.12 15:00"),
                           ("indinga 9:30", "26.12 09:30"), ("soat 15:00", "24.12 15:00"),
                           ("soat 9 da", "25.12 09:00"), ("28.12 14:00", "28.12 14:00"),
                           ("28.12 soat 14 da.", "28.12 14:00"), ("3 kundan keyin", "27.12 10:00"),
                           ("2 soatdan keyin", "24.12 14:00")):
            self.assertEqual(when(text), want, text)
        for text in ("10", "budjetni 10$ qil", "ertaga kechroq", "bugun 9:00", "45.13", ""):
            self.assertIsNone(when(text), text)

    def test_plain_date_saves_the_lead_and_is_not_sent_to_the_agent(self):
        asked = []
        self.new_lead()
        self.app.ads = type("Ads", (), {"agent": type("Bot", (), {"ask": lambda _, t: asked.append(t)})(),
                                        "on_stage": lambda *a: None})()
        self.app.q("INSERT OR REPLACE INTO pending VALUES(?,?,?,NULL,NULL,?)", OWNER, 1, "sent", "date")
        self.app.handle_text(OWNER, "ertaga kechroq")
        self.assertEqual(asked, [])
        self.app.handle_text(OWNER, "Ertaga soat 10:00 da")
        self.assertEqual(asked, [])
        self.assertEqual(self.lead()["stage"], "sent")
        self.assertIsNone(self.app.one("SELECT 1 FROM pending WHERE tg_id=?", OWNER))

    def fake_ai(self, **answer):
        reply = dict(is_note=True, summary="Bahorda boradi", stage="thinking", date=None, repeat_days=None)
        reply.update(answer)
        self.app.ai = lambda body: {"candidates": [{"content": {"parts": [{"text": json.dumps(reply)}]}}]}
        self.app.spawn = lambda work: work()

    def test_note_is_read_and_the_pressed_stage_button_moves_the_card(self):
        self.new_lead()
        self.fake_ai(repeat_days=7, date="2030-01-01 10:00")
        self.press(OWNER, "st:1:contacted")
        self.app.handle_text(OWNER, "Bahorga kerak ekan haftada bir eslatib turish kerak")
        self.assertEqual(self.lead()["stage"], "new")  # tugma bosilmaguncha ko'chmaydi
        self.assertIn("Taklif", self.tg.texts(OWNER)[-1])
        self.press(OWNER, "go:1:thinking")
        lead = self.lead()
        self.assertEqual((lead["stage"], lead["repeat_days"]), ("thinking", 7))
        self.assertGreater(lead["next_at"], self.app.clock())
        self.assertIsNone(self.app.one("SELECT 1 FROM pending WHERE tg_id=?", OWNER))

    def test_stage_that_needs_a_date_asks_for_it(self):
        self.new_lead()
        self.fake_ai()
        self.press(OWNER, "st:1:contacted")
        self.app.handle_text(OWNER, "o'ylab ko'radi")
        self.press(OWNER, "go:1:thinking")
        self.app.handle_text(OWNER, "bir haftadan song")
        self.assertEqual(self.lead()["stage"], "thinking")

    def test_text_written_after_a_voice_note_becomes_the_note(self):
        self.new_lead()
        self.fake_ai(stage="willcome", repeat_days=1)
        self.press(OWNER, "st:1:willcome")
        self.app.q("UPDATE pending SET note='🎤 ovozli xulosa', step='date' WHERE tg_id=?", OWNER)
        self.app.handle_text(OWNER, "ertalab onasi bilan ofisga keladi")
        self.press(OWNER, "go:1:willcome")
        self.assertEqual(self.lead()["note"], "ertalab onasi bilan ofisga keladi")

    def test_reply_to_the_bot_question_is_the_note_of_that_lead(self):
        self.new_lead()
        self.new_lead("m2", phone="901111111")
        self.fake_ai(stage="willcome", repeat_days=1)
        self.press(OWNER, "st:2:contacted")  # hozirgi ish boshqa lid bo'lsa ham javob qilingani olinadi
        self.app.handle_update({"message": {"from": {"id": OWNER}, "chat": {"id": OWNER, "type": "private"},
                                            "text": "onasi bilan keladi", "reply_to_message": {
                                                "text": "Lid #1: suhbat xulosasini yozing yoki ovozli xabar yuboring."}}})
        self.assertEqual(self.lead(1)["note"], "onasi bilan keladi")
        self.assertIsNone(self.lead(2)["note"])
        self.press(OWNER, "go:1:willcome")
        self.assertEqual(self.lead(1)["stage"], "willcome")

    def test_plain_command_moves_the_lead_without_buttons(self):
        self.new_lead()
        self.new_lead("m2", phone="901111111")
        self.app.spawn = lambda f: f()
        self.app.ai = lambda body: {"candidates": [{"content": {"parts": [{"text": json.dumps(
            {"move": True, "lids": [1, 2], "stage": "willcome", "date": "", "repeat_days": 0})}]}}]}
        self.msg(OWNER, "1 va 2 lidni ofisga keladiga o'tkaz")
        self.assertEqual([self.lead(1)["stage"], self.lead(2)["stage"]], ["willcome", "willcome"])

    def test_weekly_reminder_is_moved_forward(self):
        self.new_lead()
        self.press(OWNER, "st:1:thinking")
        self.app.set_stage(1, OWNER, "thinking", "x", self.app.clock() - 60, repeat_days=7)
        self.app.tick()
        self.assertGreater(self.lead()["next_at"], self.app.clock() + 6 * 86400)
        self.assertEqual(self.lead()["reminded"], 0)

    def test_asking_for_a_lead_shows_its_card(self):
        self.new_lead()
        self.fake_ai()
        self.msg(OWNER, "1 lid ni ber")
        self.assertTrue(any("#1" in t for t in self.tg.texts(OWNER)[-2:]))
        self.app.handle_text(OWNER, "gaplashdim, o'ylayapti")
        self.press(OWNER, "go:1:rejected")
        self.press(OWNER, "why:1:price")
        self.assertEqual(self.lead()["stage"], "rejected")

    def lead(self, i=1):
        return self.app.one("SELECT * FROM leads WHERE id=?", i)

    def new_lead(self, meta_id="m1", **kw):
        self.meta.data[meta_id] = raw(meta_id, **kw)
        self.app.enqueue(meta_id)
        self.app.process_incoming()
        self.app.tick()
        self.app.sync_group()

    def test_full_sale_and_masking(self):
        self.new_lead()
        self.assertEqual(self.lead()["operator_id"], A)
        self.assertIn("+998901234567", self.tg.texts(A)[-1])
        self.assertIn("+998901234567", " ".join(self.tg.texts(GROUP)))
        self.press(A, "acc:1")
        self.press(A, "st:1:willcome")
        self.msg(A, "Ertaga keladi, raqami +998 90 123 45 67")
        self.assertEqual(self.lead()["stage"], "new")  # sana berilmaguncha o'zgarmaydi
        self.msg(A, "nimadir")
        self.msg(A, "25.12 15:00")
        self.assertEqual(self.lead()["stage"], "willcome")
        self.app.sync_group()
        self.assertNotIn("123 45 67", self.tg.texts(GROUP)[-1])
        self.assertIn("deleteMessage", [m for m, _ in self.tg.calls])
        self.press(A, "st:1:sold")
        self.msg(A, "To'liq to'ladi")
        self.msg(A, "2 150")
        self.assertEqual(self.lead()["stage"], "sold")
        self.assertIn("video 2: 1 / 1 / 1", self.app.report())

    def test_info_sent_stage_and_late_topic(self):
        self.new_lead()
        self.app.q("DELETE FROM kv WHERE k='topic:sent'")  # guruh oldin sozlangan, bosqich yangi
        made = len([1 for m, _ in self.tg.calls if m == "createForumTopic"])
        self.press(A, "st:1:sent")
        self.msg(A, "narx va dastur yuborildi")
        self.msg(A, "25.12 15:00")
        self.assertEqual(self.lead()["stage"], "sent")
        self.app.sync_group()
        self.assertEqual(len([1 for m, _ in self.tg.calls if m == "createForumTopic"]), made + 1)
        self.assertEqual(self.lead()["group_thread"], int(self.app.kv("topic:sent")))

    def test_name_from_uzbek_form_field(self):
        data = {"id": "u1", "field_data": [{"name": "ismingiz:", "values": ["Vali"]},
                                           {"name": "telefon_raqamingiz:", "values": ["901112233"]}]}
        self.assertEqual(parse_fields(data)["name"], "Vali")
        self.app.add_lead(data)
        self.app.q("UPDATE leads SET name='', extra='ismingiz:: Vali; inbox_url: x'")  # eski yozuv
        self.app._fill_names()
        self.assertEqual((self.lead()["name"], self.lead()["extra"]), ("Vali", "inbox_url: x"))

    def test_dashboard_auth_and_numbers(self):
        def signed(uid, token="T", when=None):
            data = {"auth_date": str(int(when or time.time())), "user": json.dumps({"id": uid})}
            secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
            line = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
            data["hash"] = hmac.new(secret, line.encode(), hashlib.sha256).hexdigest()
            return urllib.parse.urlencode(data)

        self.assertTrue(dashboard.check_init_data(signed(OWNER), "T", OWNER))
        for bad in (signed(A), signed(OWNER, "boshqa"), signed(OWNER, when=time.time() - 90000), "", "hash=1"):
            self.assertFalse(dashboard.check_init_data(bad, "T", OWNER))
        self.new_lead()
        self.press(A, "st:1:sold")
        self.msg(A, "to'ladi")
        self.msg(A, "2 100")
        data = dashboard.snapshot(self.app, "today")
        self.assertEqual((data["crm"]["total"], data["money"]["sales"], data["money"]["commission"]), (1, 1, 100))
        self.assertEqual([f["n"] for f in data["crm"]["funnel"]], [1] * 7)
        self.assertIsNone(data["meta"])
        json.dumps(data)

    def test_password_login_lock_and_revoke(self):
        self.app.cfg.tg_token = "T"
        self.assertEqual(dashboard.sign_in(self.app, "x")[0], 409)
        self.assertFalse(dashboard.set_password(self.app, "qisqa"))
        self.assertTrue(dashboard.set_password(self.app, "uzun-parol-1"))
        status, answer = dashboard.sign_in(self.app, " uzun-parol-1 ")
        self.assertEqual(status, 200)
        header = "Bearer " + answer["token"]
        self.assertTrue(dashboard.check_session(self.app, header))
        for bad in ("", "Bearer x.y.z", header[:-1] + ("0" if header[-1] != "0" else "1")):
            self.assertFalse(dashboard.check_session(self.app, bad))
        dashboard.logout_all(self.app)
        self.assertFalse(dashboard.check_session(self.app, header))
        for _ in range(dashboard.TRIES):
            self.assertEqual(dashboard.sign_in(self.app, "boshqa-parol")[0], 403)
        self.assertEqual(dashboard.sign_in(self.app, "uzun-parol-1")[0], 429)

    def test_group_reply_counts_as_contact(self):
        self.new_lead()
        lead = self.lead()
        self.assertTrue(lead["group_msg"])

        def reply(uid, text, to):
            self.app.handle_update({"message": {"from": {"id": uid}, "text": text,
                                                "chat": {"id": GROUP, "type": "supergroup"},
                                                "reply_to_message": {"message_id": to}}})
        reply(999, "begona", lead["group_msg"])
        reply(A, "boshqa gap", 1)
        self.assertEqual(self.lead()["stage"], "new")
        reply(A, "gaplashdim", lead["group_msg"])
        self.assertEqual((self.lead()["stage"], self.lead()["note"]), ("contacted", "gaplashdim"))
        today = self.app.local().date()
        crm = dashboard.crm_data(self.app, today - timedelta(days=6), today + timedelta(days=1))
        self.assertEqual(crm["funnel"][1]["n"], 1)
        self.assertEqual(crm["feed"][0]["text"], "gaplashdim")

    def test_unfinished_summary_counts_as_contact(self):
        self.new_lead()
        self.press(A, "st:1:thinking")
        self.msg(A, "o'ylab ko'radi")
        today = self.app.local().date()
        crm = dashboard.crm_data(self.app, today - timedelta(days=6), today + timedelta(days=1))
        self.assertEqual((crm["funnel"][1]["n"], crm["waiting"], crm["leads"][0]["note"]), (1, 1, "o'ylab ko'radi"))

    def test_rejected_after_talk_counts_as_contact(self):
        self.new_lead()
        self.press(A, "st:1:rejected")
        self.press(A, "why:1:price")
        self.msg(A, "qimmat dedi")
        today = self.app.local().date()
        crm = dashboard.crm_data(self.app, today - timedelta(days=6), today + timedelta(days=1))
        self.assertEqual(crm["funnel"][1]["n"], 1)

    def test_stranger_cannot_touch(self):
        self.new_lead()
        self.press(B, "st:1:sold")
        self.press(999, "noans:1")
        self.assertEqual(self.lead()["stage"], "new")
        self.assertIsNone(self.app.one("SELECT * FROM pending"))

    def test_timeout_reassigns(self):
        self.new_lead()
        self.now += 9 * 60
        self.app.tick()
        self.assertEqual(self.lead()["operator_id"], A)
        self.now += 2 * 60
        self.app.tick()
        self.assertEqual(self.lead()["operator_id"], B)
        self.assertTrue(any("qabul qilmadi" in t for t in self.tg.texts(OWNER)))

    def test_night_lead_waits_for_morning(self):
        self.now = datetime(2026, 12, 24, 23, 0, tzinfo=TZ).timestamp()
        self.new_lead()
        self.assertIsNone(self.lead()["operator_id"])
        self.now = datetime(2026, 12, 25, 9, 1, tzinfo=TZ).timestamp()
        self.app.tick()
        self.assertEqual(self.lead()["operator_id"], A)

    def test_duplicate_phone(self):
        self.new_lead()
        self.new_lead("m2", phone="+998 90 123-45-67")
        self.assertEqual(self.app.one("SELECT COUNT(*) c FROM leads")["c"], 1)
        before = len(self.tg.texts(A))
        self.app.poll_meta()
        self.app.poll_meta()
        self.assertEqual(len(self.tg.texts(A)), before)  # zaxira so'rovi qayta xabar bermaydi

    def test_no_answer_chain(self):
        self.new_lead()
        for _ in range(3):
            self.press(A, "noans:1")
            self.press(A, "noans:1")  # tasodifiy ikkinchi bosish sanalmaydi
            self.now += 61
        t = datetime.fromtimestamp(self.lead()["next_at"], TZ)
        self.assertEqual((t.day, t.hour), (25, 10))
        self.press(A, "noans:1")
        self.assertEqual((self.lead()["stage"], self.lead()["reason"]), ("rejected", "silent"))

    def test_reject_reason_and_reminder(self):
        self.new_lead()
        self.press(A, "st:1:thinking")
        self.msg(A, "o'ylaydi")
        self.msg(A, "24.12 13:00")
        self.now += 3601
        self.app.tick()
        self.assertTrue(any("Eslatma" in t for t in self.tg.texts(A)))
        self.now += 3700
        self.app.tick()
        self.assertTrue(any("muddati" in t for t in self.tg.texts(OWNER)))
        self.press(A, "st:1:rejected")
        self.press(A, "why:1:price")
        self.msg(A, "qimmat dedi")
        self.assertEqual(self.lead()["reason"], "price")

    def test_meta_outage_keeps_lead(self):
        self.meta.fail = True
        self.new_lead()
        self.assertEqual(self.app.one("SELECT attempts FROM incoming")["attempts"], 1)
        self.meta.fail = False
        self.now += 120
        self.app.process_incoming()
        self.assertIsNotNone(self.lead())

    def test_manual_lead_and_export(self):
        self.msg(A, "/yangi =Vali, 93 111 22 33, Instagram")
        self.assertEqual(self.lead()["operator_id"], A)
        self.msg(B, "/yangi Boshqa, 931112233")
        self.assertIn("bazada bor", self.tg.texts(B)[-1])
        text = self.app.export_csv().decode("utf-8-sig")
        self.assertIn("'=Vali;998931112233", text)

    def test_single_operator_timeout_alerts_owner_once(self):
        self.msg(B, "/dam")
        self.new_lead()
        self.now += 11 * 60
        self.app.tick()
        self.app.tick()
        self.assertEqual(sum("operator yo'q" in x for x in self.tg.texts(OWNER)), 1)

    def test_webhook_signature(self):
        server = make_server(self.app, 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_address[1]}/webhook"
        body = json.dumps({"entry": [{"changes": [{"field": "leadgen", "value": {"leadgen_id": "77"}}]}]}).encode()
        try:
            with self.assertRaises(urllib.error.HTTPError):
                urllib.request.urlopen(urllib.request.Request(url, body, {"X-Hub-Signature-256": "sha256=bad"}))
            sign = "sha256=" + hmac.new(b"s", body, hashlib.sha256).hexdigest()
            urllib.request.urlopen(urllib.request.Request(url, body, {"X-Hub-Signature-256": sign}))
            self.assertEqual(self.app.one("SELECT meta_id FROM incoming")["meta_id"], "77")
            got = urllib.request.urlopen(url + "?hub.verify_token=v&hub.challenge=42").read()
            self.assertEqual(got, b"42")
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
