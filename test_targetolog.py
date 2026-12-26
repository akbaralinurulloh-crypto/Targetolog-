"""Targetolog va tuzatilgan xatolar uchun sinovlar (soxta Telegram va Meta)."""
import io
import json
import os
import tempfile
import unittest

from agent import Agent
from targetolog import Targetolog
from test_app import A, B, GROUP, OWNER, Flow, raw

H, DAY = 3600, 86400


class FakeAds:
    account = "act_1"

    def __init__(self):
        self.posts, self.n, self.rows, self.currency, self.video_ready = [], 0, [], "USD", True

    def post(self, path, token=None, files=None, **params):
        self.posts.append((path, params))
        self.n += 1
        if path.endswith("adimages"):
            return {"images": {"x.jpg": {"hash": "h"}}}
        return {"id": str(1000 + self.n)}

    def get(self, path, token=None, **params):
        if params.get("fields") == "currency,account_status":
            return {"currency": self.currency}
        if path.endswith("insights"):
            return {"data": []}
        return {"status": {"video_status": "ready" if self.video_ready else "processing"},
                "thumbnails": {"data": [{"uri": "https://thumb", "is_preferred": True}]}}

    def pages(self, path, **params):
        return iter(self.rows)

    def paths(self, end):
        return [p for path, p in self.posts if path.endswith(end)]


class Base(Flow):
    def setUp(self):
        super().setUp()
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        cfg = self.app.cfg
        cfg.ad_account, cfg.ads_token, cfg.page_id, cfg.page_token = "1", "t", "p", "pt"
        cfg.privacy_url, cfg.dataset_id, cfg.creatives_dir = "https://x/privacy", "55", self.dir.name
        self.ads = FakeAds()
        self.app.ads = Targetolog(self.app, self.ads)
        self.tg.download = lambda file_id: b"data"

    def creative(self, kind="video", caption="Umra 1200$", size=100):
        f = {"file_id": "f", "file_size": size}
        self.app.handle_update({"message": {"from": {"id": OWNER}, "chat": {"id": OWNER, "type": "private"},
                                            "caption": caption, kind: [f] if kind == "photo" else f}})
        d = self.app.one("SELECT MAX(id) i FROM creatives WHERE status='draft'")["i"]
        if d:
            self.msg(OWNER, f"/matn {d} {caption}")

    def launch(self, n=1):
        for _ in range(n):
            self.creative()
        self.msg(OWNER, "/byudjet 20")
        self.msg(OWNER, "/narx 2")
        self.msg(OWNER, "/reklama")
        self.press(OWNER, "ad:launch")
        self.app.ads.loop()

    def ad_lead(self, meta_id, ad_id, phone):
        data = raw(meta_id, phone=phone)
        data["ad_id"] = ad_id
        self.app.add_lead(data)
        return self.app.one("SELECT MAX(id) i FROM leads")["i"]

    def ad_of(self, creative):
        return self.app.one("SELECT ad_id FROM ads WHERE creative=?", creative)["ad_id"]

    def spend(self, ad_id, amount, back=0):
        day = self.app.local(self.now - back * DAY)
        self.app.q("INSERT OR REPLACE INTO spend VALUES(?,?,?)", f"{day:%Y-%m-%d}", ad_id, amount)

    def status(self, cid):
        return self.app.one("SELECT status FROM creatives WHERE id=?", cid)["status"]


class Ads(Base):
    def test_nothing_spends_without_approval(self):
        self.creative()
        self.msg(OWNER, "/byudjet 20")
        self.msg(OWNER, "/narx 2")
        self.msg(OWNER, "/reklama")
        self.app.ads.loop()
        self.assertEqual(self.ads.posts, [])
        self.press(A, "ad:launch")  # operator tasdiqlay olmaydi
        self.app.ads.loop()
        self.assertEqual(self.ads.posts, [])

    def test_launch_builds_campaign_and_five_ads(self):
        self.launch(7)
        self.assertEqual(len(self.ads.paths("/ads")), 5)
        self.assertEqual(self.ads.paths("/adsets")[0]["daily_budget"], "2000")
        self.assertEqual(self.ads.paths("/campaigns")[0]["objective"], "OUTCOME_LEADS")
        self.assertEqual(self.app.one("SELECT COUNT(*) c FROM creatives WHERE status='queued'")["c"], 2)
        self.assertTrue(any(p.get("status") == "ACTIVE" for _, p in self.ads.posts))

    def test_video_processing_waits(self):
        self.ads.video_ready = False
        self.launch()
        self.assertEqual(len(self.ads.paths("/ads")), 0)
        self.ads.video_ready = True
        self.now += 200
        self.app.ads.loop()
        self.assertEqual(len(self.ads.paths("/ads")), 1)
        self.assertEqual(len(self.ads.paths("advideos")), 1)  # qayta yuklanmaydi

    def test_folder_video_copy_and_chunked_upload(self):
        class Writer:
            def write(self, brief, facts, image=None):
                return [{"sarlavha": "Umra safari", "trigger": brief, "matn": "Formani to'ldiring."}]

        sent = []
        self.ads.upload_video = lambda path: sent.append(path) or "555"
        t = self.app.ads
        t.writer, t.spawn = Writer(), lambda work: work()
        path = os.path.join(self.dir.name, "katta.mp4")
        with open(path, "wb") as f:
            f.truncate(30 * 1024 * 1024)
        with open(os.path.join(self.dir.name, "katta.txt"), "w", encoding="utf-8") as f:
            f.write("Mehmonxona haqida")
        t.scan_folder()
        self.assertIsNone(self.app.one("SELECT id FROM creatives"))  # hajm ikki marta tekshiriladi
        t.scan_folder()
        c = self.app.one("SELECT * FROM creatives")
        self.assertEqual(c["status"], "draft")
        t.on_button(OWNER, ["ad", "copy", str(c["id"]), "1"])
        t.scan_folder()
        self.assertEqual(self.app.one("SELECT COUNT(*) c FROM creatives")["c"], 1)
        self.msg(OWNER, "/byudjet 15")
        self.msg(OWNER, "/narx 2")
        self.msg(OWNER, "/reklama")
        t.on_button(OWNER, ["ad", "launch"])
        t.loop()
        self.assertEqual(sent, [path])
        spec = next(p for k, p in self.ads.posts if k.endswith("adcreatives"))["object_story_spec"]
        self.assertEqual(spec["video_data"]["title"], "Umra safari")

    def test_adds_to_existing_campaign(self):
        cfg = self.app.cfg
        cfg.campaign_id, cfg.adset_id, cfg.form_id = "C1", "S1", "F1"
        get = self.ads.get
        self.ads.get = lambda path, token=None, **p: ({"daily_budget": "1500"} if p.get("fields") == "daily_budget"
                                                      else get(path, token, **p))
        self.creative()
        self.msg(OWNER, "/byudjet 15")
        self.msg(OWNER, "/narx 2")
        self.msg(OWNER, "/reklama")
        self.assertEqual(self.ads.posts, [])  # tasdiqsiz hech narsa yuborilmaydi
        self.app.ads.on_button(OWNER, ["ad", "launch"])
        self.app.ads.loop()
        for end in ("campaigns", "adsets", "leadgen_forms"):
            self.assertEqual(self.ads.paths(end), [], end)
        self.assertEqual(self.ads.paths("/ads")[0]["adset_id"], "S1")
        self.assertIn(("C1", {"daily_budget": "1500"}), self.ads.posts)
        self.assertNotIn("S1", [p for p, v in self.ads.posts if "daily_budget" in v])

    def test_wrong_currency_blocks(self):
        self.ads.currency = "UZS"
        self.launch()
        self.assertEqual(self.ads.posts, [])
        self.assertTrue(any("valyutasi" in t for t in self.tg.texts(OWNER)))

    def test_big_file_and_no_caption_rejected(self):
        self.creative(size=30 * 1024 * 1024)
        self.creative(caption="")
        self.assertEqual(self.app.one("SELECT COUNT(*) c FROM creatives")["c"], 0)

    def test_budget_limit_and_increase_needs_button(self):
        self.launch()
        self.msg(OWNER, "/byudjet 500")
        self.msg(OWNER, "/byudjet 30")
        self.assertEqual(self.app.kv("budget"), "20.0")
        self.press(OWNER, "ad:budget:30")
        self.assertEqual(self.app.kv("budget"), "30.0")

    def test_stop(self):
        self.launch()
        campaign = self.app.kv("campaign")
        self.msg(OWNER, "/stop")
        self.assertEqual(self.ads.posts[-1], (campaign, {"status": "PAUSED"}))
        count = len(self.ads.posts)
        self.now += 300
        self.app.ads.loop()
        self.assertEqual(len(self.ads.posts), count)  # to'xtagach hech narsa yoqilmaydi

    def test_no_lead_creative_replaced(self):
        self.launch(6)
        self.spend(self.ad_of(1), 4.5)
        self.app.ads.daily_rules()
        self.assertEqual(self.status(1), "stopped")
        self.now += 200
        self.app.ads.loop()
        self.assertEqual(self.status(6), "active")

    def test_good_creative_kept_and_raise_needs_approval(self):
        self.launch()
        ad = self.ad_of(1)
        for back in (1, 2, 3):
            self.spend(ad, 1.5, back)
            i = self.ad_lead(f"10{back}", ad, f"90000000{back}")
            self.app.q("UPDATE leads SET created=? WHERE id=?", self.now - back * DAY, i)
        self.app.ads.daily_rules()
        self.assertEqual(self.status(1), "active")
        self.assertEqual(self.app.kv("budget"), "20.0")
        self.press(OWNER, "ad:raise:24")
        self.assertEqual(self.app.kv("budget"), "24.0")

    def test_retargeting(self):
        self.launch(2)
        self.press(OWNER, "ad:retarget")
        self.app.ads.loop()
        sets = self.ads.paths("/adsets")
        self.assertEqual(len(sets), 2)
        self.assertEqual(sets[1]["daily_budget"], "400")
        self.assertEqual(len(self.ads.paths("/ads")), 4)
        self.assertEqual(len(self.ads.paths("customaudiences")), 1)

    def test_sale_roi_and_capi(self):
        self.launch()
        ad = self.ad_of(1)
        self.spend(ad, 100)
        lead = self.ad_lead("777", ad, "901112233")
        self.app.tick()
        self.press(A, f"st:{lead}:sold")
        self.msg(A, "to'ladi")
        self.msg(A, "nimadir")  # son emas
        self.assertEqual(self.app.one("SELECT stage FROM leads WHERE id=?", lead)["stage"], "new")
        self.msg(A, "2 250")
        self.msg(OWNER, "/xarajat 50 oylik")
        report = self.app.ads.roi(30)
        self.assertIn("+150%", report)  # ROMI (250-100)/100
        self.assertIn("+67%", report)   # ROI (250-150)/150
        self.app.ads.send_capi()
        event = self.ads.paths("55/events")[0]["data"][0]
        self.assertEqual((event["event_name"], event["user_data"]["lead_id"]), ("Sotildi", 777))


class Phone(Base):
    def live(self, *ads):
        old = self.ads.get

        def get(path, token=None, **params):
            if path.endswith("/ads"):
                return {"data": [dict(id=i, name=n, status=s, effective_status=s) for i, n, s in ads]}
            return old(path, token, **params)

        self.ads.get = get

    def test_menu_lists_and_switches_videos(self):
        self.launch()
        ad = self.ad_of(1)
        self.live((ad, "VIDEO 2", "ACTIVE"))
        self.msg(OWNER, "/videolar")
        self.press(OWNER, f"ad:off:{ad}")
        self.assertEqual(self.ads.posts[-1], (ad, {"status": "PAUSED"}))
        self.assertEqual(self.status(1), "stopped")
        self.press(OWNER, f"ad:on:{ad}")
        self.assertEqual(self.ads.posts[-1], (ad, {"status": "ACTIVE"}))
        self.assertEqual(self.status(1), "active")

    def test_only_owner_and_known_ads(self):
        self.launch()
        self.live(("77", "VIDEO 2", "ACTIVE"))
        before = len(self.ads.posts)
        self.press(A, "ad:off:77")
        self.press(OWNER, "ad:off:999")
        self.press(A, "ad:stopall")
        self.assertEqual(len(self.ads.posts), before)

    def test_stop_all_asks_first(self):
        self.launch()
        before = len(self.ads.posts)
        self.msg(OWNER, "/menu")
        self.press(OWNER, "ad:menu:stop")
        self.assertEqual(len(self.ads.posts), before)
        self.press(OWNER, "ad:stopall")
        self.assertEqual(self.ads.posts[-1][1], {"status": "PAUSED"})

    def test_video_without_caption_is_watched(self):
        class Writer:
            watches_video = True
            seen = []

            def write(self, brief, facts, image=None, video=None):
                self.seen.append((brief, video))
                return [{"sarlavha": "s", "trigger": "t", "matn": "m"}]

        self.app.ads.writer = Writer()
        self.app.ads.spawn = lambda work: work()
        self.app.handle_update({"message": {"from": {"id": OWNER}, "chat": {"id": OWNER, "type": "private"},
                                            "video": {"file_id": "f", "file_size": 100}}})
        brief, video = Writer.seen[0]
        self.assertEqual(brief, "")
        self.assertTrue(video.endswith(".mp4"))
        self.assertIn("variantlar", " ".join(self.tg.texts(OWNER)))


class Drive(Base):
    def serve(self, name, data=b"video-bytes"):
        urls = []

        def open_url(url):
            urls.append(url)
            body = io.BytesIO(data)
            body.headers = {"Content-Disposition": f'attachment; filename="{name}"'}
            return body

        self.app.ads.open_url, self.app.ads.spawn = open_url, lambda work: work()
        return urls

    def test_link_downloads_and_registers(self):
        urls = self.serve("umra.MP4")
        self.msg(OWNER, "https://drive.google.com/file/d/" + "a" * 30 + "/view?usp=sharing Makka mehmonxonasi")
        row = self.app.one("SELECT * FROM creatives")
        self.assertEqual((row["kind"], row["brief"]), ("video", "Makka mehmonxonasi"))
        self.assertTrue(row["path"].endswith(".mp4"))
        self.assertTrue(urls[0].startswith("https://drive.usercontent.google.com/download?id=aaa"))

    def test_private_link_and_other_people_are_ignored(self):
        self.serve("page.html")
        self.msg(OWNER, "https://drive.google.com/file/d/" + "b" * 30)
        self.msg(A, "https://drive.google.com/file/d/" + "c" * 30)
        self.assertIsNone(self.app.one("SELECT * FROM creatives"))
        self.assertEqual(os.listdir(self.dir.name), [])


class Brain(Base):
    def setUp(self):
        super().setUp()
        self.launch()
        self.ad = self.ad_of(1)
        self.replies, self.seen = [], []
        old = self.ads.get

        def get(path, token=None, **params):
            if path.endswith("/ads"):
                return {"data": [{"id": self.ad, "name": "VIDEO 2", "status": "ACTIVE", "effective_status": "ACTIVE"}]}
            if path.endswith("/campaigns"):
                return {"data": [{"id": self.app.kv("campaign"), "effective_status": "ACTIVE", "daily_budget": "2000"}]}
            return old(path, token, **params)

        def model(body):
            self.seen.append(json.dumps(body["contents"], ensure_ascii=False))
            return {"candidates": [{"content": {"role": "model", "parts": [self.replies.pop(0)]}}]}

        self.ads.get = get
        self.app.ads.spawn = lambda work: work()
        self.app.ads.agent = Agent(self.app.ads, model)

    def call(self, **args):
        return {"functionCall": {"name": "propose_action", "args": args}}

    def test_action_waits_for_owner_button(self):
        self.replies = [self.call(kind="pause_ad", ad_id=self.ad, reason="qimmat"), {"text": "Taklif yubordim"}]
        before = len(self.ads.posts)
        self.msg(OWNER, "qimmat videoni o'chir +998901234567")
        self.assertEqual(len(self.ads.posts), before)
        self.assertNotIn("901234567", self.seen[0])
        self.press(A, "ad:act:1")
        self.assertEqual(len(self.ads.posts), before)
        self.press(OWNER, "ad:act:1")
        self.assertEqual(self.ads.posts[-1], (self.ad, {"status": "PAUSED"}))
        self.press(OWNER, "ad:act:1")
        self.assertEqual(len(self.ads.posts), before + 1)

    def test_new_campaign_cannot_exceed_budget(self):
        self.replies = [self.call(kind="launch_campaign", from_ad_id=self.ad, daily_usd=10, reason="x"),
                        {"text": "Chegaradan oshadi"}]
        self.msg(OWNER, "yangi kampaniya och")
        self.assertIsNone(self.app.one("SELECT 1 FROM proposals"))
        self.assertIn("chegara", self.seen[-1])

    def test_stop_pauses_extra_campaigns(self):
        self.app.kv("extra", json.dumps([["c2", "a2"]]))
        self.press(OWNER, "ad:stopall")
        self.assertIn(("c2", {"status": "PAUSED"}), self.ads.posts)


class OwnPage(Brain):
    def test_chosen_text_proposes_campaign_on_bot_page(self):
        cfg = self.app.cfg
        cfg.ad_page_id, cfg.ad_form_id, cfg.campaign_id, cfg.adset_id = "own", "form2", self.app.kv("campaign"), "a"
        self.app.q("INSERT INTO creatives(kind,path,caption,variants,status) VALUES('video',?,'',?,'draft')",
                   os.path.join(self.dir.name, "v.mp4"),
                   json.dumps([{"sarlavha": "s", "trigger": "t", "matn": "m"}]))
        cid = self.app.one("SELECT MAX(id) i FROM creatives")["i"]
        open(os.path.join(self.dir.name, "v.mp4"), "wb").write(b"x")
        before = len(self.ads.posts)
        self.press(OWNER, f"ad:copy:{cid}:1")
        self.assertEqual(len(self.ads.posts), before)
        self.press(OWNER, "ad:act:1")
        new = self.ads.posts[before:]
        spec = next(p["object_story_spec"] for path, p in new if path.endswith("adcreatives"))
        self.assertEqual(spec["page_id"], "own")
        self.assertEqual(spec["video_data"]["call_to_action"]["value"]["lead_gen_form_id"], "form2")
        budgets = [p["daily_budget"] for _, p in new if "daily_budget" in p]
        self.assertEqual(budgets, ["500", "1500"])
        self.assertEqual(self.status(cid), "active")


class Watch(Brain):
    def test_wasteful_ad_is_proposed_not_paused(self):
        other = {"id": "x2", "name": "VIDEO 3", "status": "ACTIVE", "effective_status": "ACTIVE"}
        live = self.app.ads.live_ads
        self.app.ads.live_ads = lambda: live() + [other]
        rows = [{"ad_id": self.ad, "sarf_usd": 9.0, "lid": 0}, {"ad_id": "x2", "sarf_usd": 10.0, "lid": 10}]
        self.app.ads.agent.results = lambda days, by: rows
        before = len(self.ads.posts)
        self.app.ads.agent.watch()
        self.app.ads.agent.watch()
        self.assertEqual(len(self.ads.posts), before)
        self.assertEqual(self.app.one("SELECT COUNT(*) c FROM proposals")["c"], 1)
        self.press(OWNER, "ad:act:1")
        self.assertEqual(self.ads.posts[-1], (self.ad, {"status": "PAUSED"}))


class DayLimit(Base):
    def setUp(self):
        super().setUp()
        self.app.kv("budget", 15)
        self.spent, old = "21", self.ads.get

        def get(path, token=None, **params):
            if path.endswith("/insights"):
                return {"data": [{"spend": self.spent}]}
            if path.endswith("/campaigns"):
                return {"data": [{"id": "c1", "effective_status": "ACTIVE"}, {"id": "c2", "effective_status": "PAUSED"}]}
            return old(path, token, **params)

        self.ads.get = get

    def test_pauses_at_limit_and_resumes_next_day_only_its_own(self):
        self.spent = "13"
        self.app.ads.guard_day()
        self.assertEqual(self.ads.posts, [])
        self.spent = "14.2"
        self.app.ads.guard_day()
        self.assertEqual(self.ads.posts, [("c1", {"status": "PAUSED"})])
        self.spent = "0"
        now = self.app.clock()
        self.app.clock = lambda: now + 86400
        self.app.ads.guard_day()
        self.assertEqual(self.ads.posts[-1], ("c1", {"status": "ACTIVE"}))
        self.assertEqual(len(self.ads.posts), 2)

    def test_stop_cancels_auto_resume(self):
        self.app.ads.guard_day()
        self.app.ads.cmd_stop("")
        before = len(self.ads.posts)
        now = self.app.clock()
        self.app.clock = lambda: now + 86400
        self.spent = "0"
        self.app.ads.guard_day()
        self.assertEqual(len(self.ads.posts), before)


class Fixes(Flow):
    def owner(self, word):
        return [t for t in self.tg.texts(OWNER) if word in t and "Hisobot" not in t]

    def run_hours(self, hours):
        for _ in range(int(hours * 60)):
            self.now += 60
            self.app.tick()

    def test_accepted_lead_is_reminded(self):
        self.new_lead()
        self.press(A, "acc:1")
        self.run_hours(3.2)
        self.assertTrue(any("Eslatma" in t for t in self.tg.texts(A)))
        self.assertTrue(self.owner("muddati"))

    def test_status_button_keeps_lead(self):
        self.new_lead()
        self.press(A, "st:1:thinking")
        self.run_hours(0.5)
        self.assertEqual(self.lead()["operator_id"], A)

    def test_no_pingpong(self):
        self.new_lead()
        self.run_hours(3)
        self.assertLessEqual(len(self.owner("Lid #1")), 2)

    def test_deleted_card_does_not_block(self):
        self.new_lead()
        original = self.tg.call

        def call(method, **p):
            if method == "editMessageText":
                raise RuntimeError("Bad Request: message to edit not found")
            return original(method, **p)

        self.tg.call = call
        self.press(A, "acc:1")
        self.app.sync_group()
        self.new_lead("m2", phone="931112233")
        self.app.sync_group()
        self.assertIsNotNone(self.lead(2)["group_msg"])
        self.assertEqual(self.lead(1)["dirty"], 0)

    def test_meta_failure_alerts_once(self):
        self.app.cfg.page_token = self.app.cfg.page_id = "x"
        self.meta.recent = lambda since: (_ for _ in ()).throw(RuntimeError("190"))
        for _ in range(10):
            self.app.poll_meta()
        self.assertEqual(len(self.owner("aloqa yo'q")), 1)

    def test_passport_does_not_replace_phone(self):
        from app import parse_fields
        out = parse_fields({"field_data": [{"name": "phone_number", "values": ["901234567"]},
                                           {"name": "pasport_raqami", "values": ["AB1234567"]}]})
        self.assertEqual(out["phone"], "+998901234567")

    def test_remove_operator_and_revisit_rejected(self):
        self.new_lead()
        self.press(OWNER, f"remove:{A}")
        self.assertEqual(self.lead()["operator_id"], B)
        self.press(B, "st:1:rejected")
        self.press(B, "why:1:price")
        self.msg(B, "qimmat")
        self.now += 30 * DAY + H
        self.app.tick()
        self.assertTrue(any("qayta ko'ring" in t for t in self.tg.texts(B)))

    def test_old_database_gets_new_columns(self):
        import sqlite3
        from app import App, Config
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "old.db")
            db = sqlite3.connect(path)
            db.execute("CREATE TABLE leads(id INTEGER PRIMARY KEY, meta_id TEXT)")
            db.close()
            app = App(Config({"DB_PATH": path}), self.tg, self.meta)
            self.assertIn("profit", {r["name"] for r in app.q("PRAGMA table_info(leads)")})
            app.db.close()


# Flow'dagi eski testlar test_app'da ishlaydi, bu yerda takrorlanmasin.
for name in [n for n in dir(Flow) if n.startswith("test_")]:
    for cls in (Base, Ads, Fixes):
        setattr(cls, name, None)
del Flow

if __name__ == "__main__":
    unittest.main()
