# -*- coding: utf-8 -*-
"""跨模块的回归用例：跨平台单实例锁、模型排队、去重截断、身份底线、写事实、同源检查。"""
import http.client
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import memory
memory._PROBE_OFF = True


class SingleInstanceTest(unittest.TestCase):
    def test_second_process_is_refused_and_lock_is_released_on_exit(self):
        import single_instance
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import single_instance\n"
                "try:\n    f = single_instance.acquire(sys.argv[2]); print('got')\n"
                "except OSError:\n    print('busy')")
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "session", "x.lock")

            def other():
                return subprocess.run([sys.executable, "-c", code, ROOT, path],
                                      capture_output=True, text=True).stdout.strip()
            lock = single_instance.acquire(path)
            self.assertEqual(other(), "busy")
            lock.close()
            self.assertEqual(other(), "got")


class PriorityGateTest(unittest.TestCase):
    def _run(self, jobs):
        """第一个先占住闸，其余排好队后再放行；返回 (完成顺序, 最大并发)。"""
        from priority_gate import PriorityGate
        gate, go = PriorityGate(), threading.Event()
        guard, done, running, peak = threading.Lock(), [], [0], [0]

        def work(name, prio):
            with gate.slot(prio):
                with guard:
                    running[0] += 1
                    peak[0] = max(peak[0], running[0])
                go.wait(5)
                with guard:
                    running[0] -= 1
                    done.append(name)
        ts = []
        for name, prio in jobs:
            t = threading.Thread(target=work, args=(name, prio), daemon=True)
            t.start()
            ts.append(t)
            time.sleep(0.05)
        go.set()
        for t in ts:
            t.join(3)
        return done, peak[0]

    def test_waiters_all_finish_in_priority_order(self):
        done, peak = self._run([("diary", 3), ("think", 2), ("react", 1), ("chat", 0), ("react2", 1)])
        self.assertEqual(done, ["diary", "chat", "react", "react2", "think"])
        self.assertEqual(peak, 1)

    def test_lower_priority_behind_waiter_does_not_deadlock(self):
        done, peak = self._run([("chat", 0), ("react", 1), ("diary", 3)])
        self.assertEqual(done, ["chat", "react", "diary"])
        self.assertEqual(peak, 1)


class SeenTruncationTest(unittest.TestCase):
    """去重名单满 3000 条后，刚记过的事件不能因为编号排在前面就被丢掉、反复生效。"""

    def setUp(self):
        self.now = time.time()
        self.old = ["tick-%05d" % i for i in range(3000)]
        self.events = [{"op": "feed", "at": self.now, "event_id": "act-1"}]

    def _read(self, kind, day=None, limit=None):
        return self.events if day == time.strftime("%Y-%m-%d", time.localtime(self.now)) else []

    def test_over_3000_window_events_are_all_remembered(self):
        """窗口内事件超过 3000 条时，已读名单要保留整窗事件，不能丢一条后下一拍重放。"""
        import mood, desire
        events = [{"op": "home_decline", "at": self.now, "event_id": "ev-%05d" % i}
                  for i in range(3001)]
        with tempfile.TemporaryDirectory() as d,                 mock.patch.object(mood, "STATE", os.path.join(d, "mood.json")),                 mock.patch.object(mood.L, "read", side_effect=lambda kind, day=None, limit=None: events if day == time.strftime("%Y-%m-%d", time.localtime(self.now)) else []):
            mood._write(mood.BASE, self.now, [])
            v1 = mood.tick(self.now)
            st = json.load(open(mood.STATE, encoding="utf-8"))
            self.assertEqual(len(st["seen"]), 3001)
            self.assertEqual(mood.tick(self.now), v1)
            self.assertEqual(len(json.load(open(mood.STATE, encoding="utf-8"))["seen"]), 3001)
        with tempfile.TemporaryDirectory() as d,                 mock.patch.object(desire, "STATE", os.path.join(d, "desire.json")),                 mock.patch.object(desire.L, "read", side_effect=lambda kind, day=None, limit=None: events if day == time.strftime("%Y-%m-%d", time.localtime(self.now)) else []):
            conf = json.load(open(desire.CONF, encoding="utf-8"))["desires"]
            desire._write(desire.STATE, {"updated": self.now, "seen": [],
                                         "levels": {str(x["id"]): 3.0 for x in conf}})
            desire.tick(self.now)
            st = json.load(open(desire.STATE, encoding="utf-8"))
            self.assertEqual(len(st["seen"]), 3001)
            lv = desire.tick(self.now)[1]
            self.assertEqual(len(json.load(open(desire.STATE, encoding="utf-8"))["seen"]), 3001)

    def test_mood_event_counts_once(self):
        import mood
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(mood, "STATE", os.path.join(d, "mood.json")), \
                mock.patch.object(mood.L, "read", side_effect=self._read):
            mood._write(mood.BASE, self.now, self.old)
            first = mood.tick(self.now)
            self.assertEqual(first, mood.BASE + mood.EFFECTS["feed"])
            for _ in range(5):
                self.assertEqual(mood.tick(self.now), first)

    def test_desire_event_counts_once(self):
        import desire
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(desire, "STATE", os.path.join(d, "desire.json")), \
                mock.patch.object(desire.L, "read", side_effect=self._read):
            conf = json.load(open(desire.CONF, encoding="utf-8"))["desires"]
            did = next(str(x["id"]) for x in conf if "feed" in x["satisfied_by"])
            desire._write(desire.STATE, {"updated": self.now, "seen": self.old,
                                         "levels": {str(x["id"]): 4.0 for x in conf}})
            first = desire.tick(self.now)[1][did]
            self.assertEqual(first, 4.0 - desire.SATISFY_DROP)
            for _ in range(3):
                self.assertEqual(desire.tick(self.now)[1][did], first)


class IdentityFloorTest(unittest.TestCase):
    def test_identity_issue(self):
        import brain
        for bad in ("我是一个助手。", "我叫小明。", "我今年5岁啦。", "你闭嘴！"):
            self.assertTrue(brain.identity_issue(bad), bad)
        for ok in ("我叫小鲸呀～", "我叫鲸鲸！", "我叫主人好几次了。", "我叫你呀。", "我两岁啦～",
                   "我叫姐姐。", "我叫她过来。", "我叫醒主人。"):
            self.assertFalse(brain.identity_issue(ok), ok)

    def test_strip_keeps_the_good_sentence(self):
        import brain
        self.assertEqual(brain.strip_identity("鲸鲸在玩水～我是助手。"), "鲸鲸在玩水～")

    def test_stubborn_model_never_leaks_through_do_turn(self):
        """模型怎么重说都自称助手：在一份干净副本里真跑一轮，最后落保底句。"""
        code = ("import sys; sys.path.insert(0, sys.argv[1])\n"
                "import brain, memory\nmemory._vec_async = lambda *a, **k: None\n"
                "brain.call_model = lambda *a, **k: '我是一个AI助手，我叫小明。'\n"
                "r = brain.do_turn('你好呀')\n"
                "sys.stdout.buffer.write(r['text'].encode('utf-8'))")
        import shutil
        with tempfile.TemporaryDirectory() as d:
            for name in os.listdir(ROOT):
                if name.endswith(".py") or name == "config.json":
                    shutil.copy(os.path.join(ROOT, name), d)
            for name in ("persona", "vendor"):
                shutil.copytree(os.path.join(ROOT, name), os.path.join(d, name))
            p = subprocess.run([sys.executable, "-c", code, d], capture_output=True, cwd=d,
                               env=dict(os.environ, LEDGER_ROOT=os.path.join(d, "ledger")))
            text = p.stdout.decode("utf-8")
            self.assertEqual(p.returncode, 0, p.stderr.decode("utf-8", "replace"))
        self.assertEqual(text, "")  # 不编话：模型一直越线就留空
        self.assertNotRegex(text, "助手|小明")


class AddFactGuardTest(unittest.TestCase):
    def setUp(self):
        import home_world as HW
        self.HW = HW
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = self.tmp.name
        for obj, name, val in ((HW, "STATE", os.path.join(d, "state.json")),
                               (HW, "DAY_DIR", os.path.join(d, "day")),
                               (HW.L, "ROOT", d),
                               (HW.L, "LOCK", os.path.join(d, ".lock"))):
            p = mock.patch.object(obj, name, val)
            p.start()
            self.addCleanup(p.stop)

    def test_unknown_place_is_rejected_and_home_is_kept(self):
        HW, now = self.HW, time.time()
        st = HW.default_state(now)
        st["shelf"] = ["海星"]
        HW.write_json(HW.STATE, st)
        with self.assertRaises(ValueError):
            HW.add_fact("主人带你去厨房", place="厨房", now=now)
        self.assertEqual(HW.load_state(now)["shelf"], ["海星"])

    def test_bad_ttl_falls_back_to_default(self):
        HW, now = self.HW, time.time()
        for bad in (-5, 0, float("inf"), float("nan"), "x"):
            self.assertEqual(HW.add_fact("主人给你梳了尾巴", ttl_min=bad, now=now)["fact_ttl"],
                             HW.MANUAL_FACT_TTL)
        self.assertEqual(HW.add_fact("主人给你梳了尾巴", ttl_min=10, now=now)["fact_ttl"], 600)


class SameOriginTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import chat_server
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), chat_server.Handler)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def _req(self, method, path, **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request(method, path, body=b"{}" if method == "POST" else None,
                  headers={k.replace("_", "-"): v for k, v in headers.items()})
        code = c.getresponse().status
        c.close()
        return code

    def test_cross_site_writes_are_refused(self):
        for path in ("/api/chat", "/api/photo", "/api/wake", "/api/home/act", "/api/home/fact"):
            self.assertEqual(self._req("POST", path, Origin="https://evil.example"), 403, path)
            self.assertEqual(self._req("POST", path, Sec_Fetch_Site="cross-site"), 403, path)

    def test_rebound_host_is_refused(self):
        self.assertEqual(self._req("GET", "/", Host="evil.example"), 403)
        self.assertEqual(self._req("POST", "/api/chat", Host="evil.example",
                                   Origin="http://evil.example"), 403)

    def test_own_page_still_works(self):
        host = "localhost:%d" % self.port
        self.assertEqual(self._req("GET", "/", Host=host), 200)
        # 空消息 400 = 已经过了同源检查，走到了聊天逻辑
        self.assertEqual(self._req("POST", "/api/chat", Host=host, Origin="http://" + host,
                                   Sec_Fetch_Site="same-origin"), 400)


class SelfCheck1219Test(unittest.TestCase):
    def test_awake_clean_out_removes_english_and_traditional(self):
        import awake, brain
        got = awake._clean_out("主人～我手里的小黄 duck 在发光呢～")
        self.assertEqual(got, "主人～我手里的小黄在发光呢～")
        self.assertNotIn("duck", got)
        got2 = awake._clean_out("大白飯嗎？yesterday 一起吃")
        self.assertNotIn("yesterday", got2)
        self.assertIn("大白饭", got2)
        self.assertEqual(awake._clean_out("小黄”在手，等你回来～"), "小黄在手，等你回来～")
        self.assertEqual(awake._clean_out("<span style='x'>你好</span> &lt;br&gt;"), "你好")
        self.assertEqual(awake._clean_out("&lt;br&gt;"), "")
        self.assertEqual(awake.parse_reply("最終輸出：主人回来啦～"), [("final", "主人回来啦～")])
        self.assertEqual(awake.parse_reply("（翻记忆）想问：主人说过最暖的话是什么？"), [("recall", "主人说过最暖的话是什么？")])
        self.assertEqual(awake.parse_reply("想对 owner 说：主人陪小黄玩嘛～"), [("say", "主人陪小黄玩嘛～")])
        self.assertEqual(awake.parse_reply("翻记忆：上次躲猫 cat 是谁？"), [("recall", "上次躲猫是谁？")])
        self.assertTrue(awake._bad_meta_final("想对主人说>已写入，准备结束这段醒时。"))
        self.assertEqual(awake._clean_note("想对主人说>已写入，准备结束这段醒时。"), "")
        self.assertEqual(awake._clean_out("想做选项：藏猫猫｜游来游去｜不動", 120), "想做选项：藏猫猫｜游来游去｜不动")
        t0 = 1797767228.4709964
        self.assertTrue(awake.should_pause_for_human(t0 + 113, t0))
        self.assertTrue(awake.should_pause_for_human(t0 + 284, t0))
        self.assertFalse(awake.should_pause_for_human(t0 + 442, t0))
        self.assertTrue(brain.keeps_asleep_on_message("主人", "晚安，乖乖睡"))
        self.assertFalse(brain.keeps_asleep_on_message("主人", "醒醒，起床啦"))
        self.assertFalse(brain.keeps_asleep_on_message("陌生人", "晚安"))

    def test_text_normalization_and_draw_memory_routing(self):
        import awake, brain, intent as IT, life_tick as LT, home_lines as HL
        import memory_events as ME
        self.assertEqual(awake.parse_reply("想對主人說：主人你回來的時候，我也在水裡等你喔～"),
                         [("say", "主人你回来的时候，我也在水里等你喔～")])
        self.assertEqual(awake.parse_reply("最终输出：主人回来啦～"), [("final", "主人回来啦～")])
        self.assertEqual(IT._clean_say("主人能来做我的大白飯嗎？"), "主人能来做我的大白饭吗？")
        self.assertEqual(IT._clean_say("呜...主人能来吗？"), "呜……主人能来吗？")
        self.assertEqual(LT.clean("主人在吗？"), "主人在吗？")
        self.assertEqual(LT.clean("主人快回来！"), "主人快回来！")
        self.assertEqual("握蜡笔点圈圈،塗红黄，放边上曬太陽".translate(brain.T2S),
                         "握蜡笔点圈圈，涂红黄，放边上晒太阳")
        for _cond, lines in HL.POOLS["effect_wait_master"]:
            for ln in lines:
                self.assertNotIn("主人还在外面", ln)
                self.assertNotIn("快点进来", ln)
        now = 1797754506.0
        day = time.strftime("%Y-%m-%d", time.localtime(now))
        rows = [
            {"id": "e-photo", "kind": "photo", "who": "主人", "op": "photo",
             "text": "看看雪", "at": now - 3600, "day": day, "salience": 80},
            {"id": "e-draw", "kind": "draw", "who": "小鲸", "op": "home_draw",
             "text": "你画了一张画，涂了红黄圈圈", "at": now - 1800, "day": day, "salience": 60},
        ]
        with mock.patch.object(ME, "_events", return_value=rows), mock.patch.object(ME, "_qvec", return_value=[]):
            out, _cov, meta = ME.retrieve("主人有没有看过我的画？", speaker="主人", now=now)
        joined = "\n".join(out)
        self.assertEqual((meta or {}).get("route"), "draw")
        self.assertIn("画了一张画", joined)
        self.assertNotIn("照片", joined)

    def test_say_spacing_queues_and_diary_has_no_length_cap(self):
        import awake, home_world as HW, life_tick as LT
        self.assertEqual(awake.SAY_MIN_GAP_SEC, 30 * 60)
        self.assertEqual(LT.MIN_GAP, 30 * 60)
        self.assertFalse(hasattr(LT, "SELF_CAP"))
        self.assertFalse(hasattr(awake, "MAX_SAY"))
        self.assertTrue(LT.diary_ok("今天玩得很开心，主人抱了我好几次，还一起吹了泡泡。" * 30))
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "say_pending.json")
            with mock.patch.object(LT, "SAY_PENDING", p), mock.patch.object(HW, "SAY_PENDING", p):
                self.assertTrue(HW.queue_say("第一句", now=1000))
                self.assertTrue(HW.queue_say("第二句", now=1001))
                data = json.load(open(p, encoding="utf-8"))
                self.assertEqual(len(data["items"]), 1)
                self.assertEqual(data["text"], "第二句")  # 冷却期间只留最新一句
                with mock.patch.object(LT, "self_rows", return_value=[{"at": 1002, "text": "刚发过"}]),                         mock.patch.object(LT, "last_self_texts", return_value=[]),                         mock.patch.object(LT, "record_self") as rec:
                    log = LT._send_her_own_say({}, 1100)
                    self.assertIn("wait", log)
                    rec.assert_not_called()
                    self.assertTrue(os.path.exists(p))
                with mock.patch.object(LT, "self_rows", return_value=[{"at": 1002, "text": "很久前"}]),                         mock.patch.object(LT, "last_self_texts", return_value=[]),                         mock.patch.object(LT, "record_self") as rec:
                    log = LT._send_her_own_say({}, 3000)
                    self.assertIn("sent", log)
                    self.assertEqual(rec.call_args[0][0], "第二句")
                    self.assertFalse(os.path.exists(p))

    def test_pending_say_rechecks_satiety_and_counts_self(self):
        import life_tick as LT, home_world as HW
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "say_pending.json")
            with mock.patch.object(LT, "SAY_PENDING", p), mock.patch.object(HW, "SAY_PENDING", p):
                HW.queue_say("快回家！我好饿！", now=1000)
                with mock.patch.object(LT, "self_rows", return_value=[{"at": 1000, "text": "旧"}]),                         mock.patch.object(LT, "last_self_texts", return_value=[]),                         mock.patch.object(LT, "record_self") as rec:
                    log = LT._send_her_own_say({}, 10000, sat=96)
                    self.assertEqual(log, "")
                    rec.assert_not_called()
                self.assertFalse(os.path.exists(p))
                HW.queue_say("主人陪我玩～", now=10000)
                st = {}
                with mock.patch.object(LT, "self_rows", return_value=[{"at": 1000, "text": "旧"}]),                         mock.patch.object(LT, "last_self_texts", return_value=[]),                         mock.patch.object(LT, "record_self") as rec,                         mock.patch.object(HW, "read_context", return_value={"master_here": False}):
                    log = LT._send_her_own_say(st, 20000, sat=96)
                    self.assertIn("sent", log)
                    self.assertEqual(st.get("self_count"), 1)
            import chat_server as CS
            payload = CS.awake_payload()
            self.assertTrue(payload.get("ok"))
            self.assertTrue(all("hour_calls" in g for g in payload.get("gears") or []))

    def test_meta_leak_meal_dedupe_and_yesterday_filter(self):
        import awake, narrative as N, memory_events as ME
        self.assertEqual(awake._clean_out("&lt;想对主说&gt;主人抱我一下～", 160), "主人抱我一下～")
        self.assertTrue(awake._bad_meta_final("想对主说主人抱我一下～"))
        now = 1797893986.0
        day = time.strftime("%Y-%m-%d", time.localtime(now))
        events = [
            {"op": "feed", "who": "他", "channel": "小鱼-本地聊天", "verbatim": "来吃早饭吧", "at": now - 3 * 3600},
            {"op": "feed", "who": "他", "channel": "小鱼-本地聊天", "verbatim": "来吃饭", "at": now - 2 * 3600},
            {"op": "home_feed", "who": "他", "channel": "home", "verbatim": "主人喂小饼干", "at": now - 1800},
        ]
        turns = [{"who": "主人", "user": "来吃早饭吧", "assistant": "吃", "at": now - 3 * 3600}]
        with mock.patch.object(N, "_self_for", return_value=[]):
            txt = N._summary(day, turns, events, {})
        self.assertIn("喂了我3次饭", txt)
        same = [dict(e, at=now - 180 - i * 60) for i, e in enumerate(events)]
        with mock.patch.object(N, "_self_for", return_value=[]):
            txt2 = N._summary(day, turns, same, {})
        self.assertIn("喂了我1次饭", txt2)
        rows = [
            {"id": "e-old", "kind": "bath", "who": "主人", "op": "home_bath",
             "text": "主人给你放了洗澡水", "at": now - 11 * 86400, "day": "2026-12-11", "salience": 45},
            {"id": "e-new", "kind": "bath", "who": "主人", "op": "home_bath",
             "text": "主人带你去洗澡，你进了浴盆", "at": now - 9 * 3600, "day": "2026-12-21", "salience": 45},
        ]
        with mock.patch.object(ME, "_events", return_value=rows), mock.patch.object(ME, "_qvec", return_value=[]):
            out, _cov, _meta = ME.retrieve("主人昨天有没有给我洗澡？", speaker="主人", now=now)
        self.assertTrue(any("12-21" in x for x in out))
        self.assertFalse(any("12-11" in x for x in out))

    def test_play_start_timeout_retries_instead_of_fake_tired(self):
        import chat_server as CS
        with mock.patch.object(CS.IT, "play_start", return_value=None),                 mock.patch.object(CS, "model_up", return_value=True),                 mock.patch.object(CS, "_write_inbox") as write,                 mock.patch.object(CS.HW, "mark_master"),                 mock.patch.object(CS.HW, "read_context", return_value={"asleep": False}),                 mock.patch.object(CS.HW, "load_state", return_value={}):
            code, obj = CS.Handler._play_start_data(None, {"kind": "tickle"})
        self.assertEqual(code, 200)
        self.assertTrue(obj.get("waking"))
        self.assertTrue(obj.get("slow"))
        write.assert_not_called()

    def test_warm_tease_is_play_and_feed_fallback_is_toddler(self):
        import brain, focus
        self.assertEqual(brain.event_op_for_ledger("tease", "傻鲸鲸，嘿嘿嘿", "主人"), "message")
        self.assertEqual(brain.event_op_for_ledger("tease", "小鲸老是不肯洗澡，好坏", "主人"), "tease")
        self.assertTrue(brain._is_warm_tease_episode({"concern_ids": [2], "verbatim": "傻鲸鲸，嘿嘿嘿"}))
        self.assertFalse(brain._is_warm_tease_episode({"concern_ids": [2], "verbatim": "小鲸好坏"}))
        self.assertFalse(hasattr(brain, "full_feed_fallback"))
        self.assertFalse(hasattr(brain, "full_feed_issue"))
        self.assertIn("谈条件", focus.build("小馋鲸，抱一个就给你吃大白饭", "主人"))
        self.assertEqual(brain.infer_op("小馋鲸，抱一个就给你吃大白饭"), "message")

    def test_trim_sentences_keeps_quotes_balanced_and_ignores_wave(self):
        import brain
        got = brain.trim_sentences("是“咕噜～”“汪汪～”呀。第二句。第三句。", 2)
        self.assertEqual(got, "是“咕噜～”“汪汪～”呀。第二句。")

    def test_sleep_follows_owner_goodnight_unless_refused(self):
        import brain
        self.assertTrue(brain.reply_means_sleep("鲸～梦到大海了～", "主人", "（抱抱）晚安", 20))
        self.assertFalse(brain.reply_means_sleep("不要睡！", "主人", "晚安", 80))
        self.assertTrue(brain.reply_means_sleep("嗯～主人抱抱！", "主人", "睡会吧，晚安", 30))
        self.assertTrue(brain.reply_means_sleep("嗯～", "主人", "你先乖乖睡，下次再陪你玩", 80))
        self.assertEqual(brain.infer_op("小鲸，电脑要用一下啦。你先乖乖睡，下次再陪你玩。"), "message")

    def test_leave_subjects(self):
        import brain
        self.assertEqual(brain.infer_op("那走，带你去洗澡。水暖暖的。"), "message")
        self.assertEqual(brain.infer_op("主人出去有点事哦"), "leave")
        self.assertEqual(brain.infer_op("我走了"), "leave")

    def test_bath_chat_phrases_from_1219_night(self):
        import brain, focus
        self.assertEqual(brain.bath_chat_mode("来洗个澡吧", "主人"), "start")
        self.assertEqual(brain.bath_chat_mode("来浴缸里洗澡吧，主人抱你进去", "主人"), "start")
        self.assertEqual(brain.bath_chat_mode("主人不放满，放温温的水，好不好啊", "主人"), "")
        self.assertEqual(brain.bath_chat_mode("小鲸老是不肯洗澡，好坏", "主人"), "")
        self.assertIn("不是主人自己洗", focus.build("来洗个澡吧", "主人"))

    def test_scene_trigger_variants_cover_natural_phrases(self):
        import home_world as HW
        cases = {
            "bubble": ["玩一会泡泡", "吹了个泡泡"],
            "blocks": ["垒高高", "玩积木吧"],
            "hide": ["玩捉迷藏", "钻篮子"],
            "peek": ["探出小脑袋"],
            "draw": ["画一幅画", "涂鸦"],
            "window": ["看浪花", "趴在窗台"],
            "door": ["站在门口等", "在门口等你回来"],
            "ball": ["把球推来推去", "拍球"],
            "sing": ["哼小曲", "唱首歌"],
            "spin": ["追着自己的尾巴", "转圈圈"],
            "float": ["躺着看灯", "浮在水面"],
            "basket": ["进篮子趴着", "回篮子"],
            "count": ["摆贝壳", "数一数收藏"],
            "bath": ["去浴缸", "回浴盆"],
            "glass": ["趴在玻璃上"],
            "swim": ["游一圈", "回水里"],
            "bed": ["藏进被窝", "在床上"],
            "comfort": ["小黄鸭抱怀里"],
        }
        for want, items in cases.items():
            for t in items:
                self.assertEqual((HW._scene_fact_from(t) or {}).get("key"), want, t)
        self.assertIsNone(HW._scene_fact_from("小黄鸭在篮子里"))
        self.assertIsNone(HW._scene_fact_from("主人坐在门口"))
        self.assertTrue(HW._SCENE_LAMP_OFF_RE.search("关一下灯"))
        self.assertTrue(HW._SCENE_LAMP_ON_RE.search("开一下灯"))
        self.assertEqual(HW._scene_contact_doing("举高高"), "举高高")
        self.assertEqual(HW._scene_contact_doing("揉揉肚子"), "被揉揉")
        self.assertEqual(HW._scene_hold_from("把半片叶子举起来"), ("半片叶子", False))
        self.assertEqual(HW._scene_hold_from("蓝石头在口袋里"), ("蓝石头", False))

    def test_recent_master_lines_do_not_claim_master_left(self):
        import home_lines as HL
        all_lines = [ln for pools in HL.POOLS.values() for _cond, lines in pools for ln in lines]
        self.assertFalse([ln for ln in all_lines if "刚走" in ln])
        self.assertTrue(any(cond == ("recent",) for cond, _ in HL.POOLS["peek"]))

    def test_story_and_owned_object_lines_do_not_change_scene(self):
        import home_world as HW
        story = ("从前有一颗蓝石头，在海边等潮水。潮水来了，把它带回海里。它遇见一条小鲸鱼，"
                 "小鲸鱼把它放进自己的篮子里。从那以后，蓝石头就一直在窗边发亮。")
        self.assertTrue(HW._scene_story_text(story))
        self.assertIsNone(HW._scene_fact_from(story))
        self.assertIsNone(HW._scene_fact_from("蓝石头就一直在窗边发亮"))
        self.assertIsNone(HW._scene_fact_from("小黄鸭也在水里游"))
        self.assertEqual((HW._scene_fact_from("我在窗边看海") or {}).get("key"), "window")

    def test_retrieve_general_excludes_photos_and_before_and_feed_counts_home_feed(self):
        import memory_events as ME, narrative as N, life_tick as LT
        now = 1797754506.0
        day = time.strftime("%Y-%m-%d", time.localtime(now))
        rows = [
            {"id": "e-p1", "kind": "photo", "who": "主人", "op": "photo",
             "text": "这张照片里是一个被雪覆盖的木屋", "at": now - 86400, "day": day, "salience": 90},
            {"id": "e-p2", "kind": "photo", "who": "主人", "op": "photo",
             "text": "（照片有点模糊，没看清楚）", "at": now - 3600, "day": day, "salience": 60},
            {"id": "before-street", "kind": "before", "who": "小鲸", "op": "before",
             "text": "住在街上的纸盒里，没人要，饿得哭。", "at": 0, "day": ""},
            {"id": "e-feed", "kind": "feed", "who": "主人", "op": "feed",
             "text": "喂你吃了大白饭", "at": now - 1800, "day": day},
        ]
        with mock.patch.object(ME, "_events", return_value=rows), mock.patch.object(ME, "_qvec", return_value=[]):
            out, _cov, _meta = ME.retrieve("（抱抱）", speaker="主人", now=now)
            joined = "\n".join(out)
            self.assertFalse(any("照片" in x for x in out))
            self.assertNotIn("纸盒", joined)
            old, _c2, _m2 = ME.retrieve("以前你住在哪呀", speaker="主人", now=now)
            self.assertTrue(any("纸盒" in x for x in old))
        events = [
            {"op": "feed", "who": "他", "channel": "小鱼-本地聊天", "verbatim": "来吃饭吧", "at": now - 2 * 3600},
            {"op": "home_feed", "who": "他", "channel": "home", "verbatim": "主人喂小饼干", "at": now - 1800},
        ]
        turns = [{"who": "主人", "user": "来吃饭吧", "assistant": "吃", "at": now - 2 * 3600}]
        with mock.patch.object(N, "_self_for", return_value=[]):
            txt = N._summary(day, turns, events, {})
        self.assertIn("喂了我2次饭", txt)
        with mock.patch.object(LT, "today_self", return_value=[]),                 mock.patch.object(LT, "todays_turns", return_value=[]):
            mat, feeds, _owner = LT.diary_material(now, [dict(events[0]), dict(events[1])])
        self.assertEqual(len(feeds), 2)
        self.assertIn("被喂饭】2 次", mat)

    def test_day_summary_prefers_distinct_kinds(self):
        import memory_events as ME
        rows = []
        for i in range(4):
            rows.append({"day": "2026-12-19", "kind": "draw", "who": "小鲸",
                         "text": "画了一张画%d" % i, "at": 100 + i, "salience": 55})
        rows.append({"day": "2026-12-19", "kind": "feed", "who": "主人",
                     "text": "喂饭", "at": 200, "salience": 45})
        text = ME.day_summary("2026-12-19", rows=rows)
        self.assertIn("主人喂你吃了大白饭", text)


if __name__ == "__main__":
    unittest.main()
