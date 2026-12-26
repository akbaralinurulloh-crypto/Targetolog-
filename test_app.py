import hashlib
import hmac
import json
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

from app import App, Config, make_server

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
        self.assertNotIn("+998901234567", " ".join(self.tg.texts(GROUP)))
        self.press(A, "acc:1")
        self.press(A, "st:1:willcome")
        self.msg(A, "Ertaga keladi, raqami +998 90 123 45 67")
        self.assertEqual(self.lead()["stage"], "willcome")  # tugma bosilishi bilan ko'chadi
        self.assertEqual(datetime.fromtimestamp(self.lead()["next_at"], TZ).hour, 10)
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

    def test_button_moves_card_at_once(self):
        self.new_lead()
        for stage in ("contacted", "rejected"):
            self.press(A, f"st:1:{stage}")
            self.app.sync_group()
            self.assertEqual(self.lead()["group_thread"], int(self.app.kv("topic:" + stage)))
        self.press(A, "why:1:price")  # yopiq bosqichda ham sabab yoziladi
        self.msg(A, "qimmat")
        self.assertEqual((self.lead()["reason"], self.lead()["note"]), ("price", "qimmat"))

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
