# -*- coding: utf-8 -*-
"""12-22～12-25 同步回归：不编话、条件/愿望/晚点不喂饭、隔天才来的回答事实、夜间/早安/主题避重、醒着清洗、模型关着可发消息。"""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


class LatestSyncTest(unittest.TestCase):
    def test_condition_desire_future_not_feed_and_mixed_feed(self):
        import brain, event_v2 as EV
        for t in ("来，给你吃大白饭，小鲸这几天过得怎么样呀",
                  "来，吃饭，这几天你做了什么呀",
                  "来吃饭吧小鲸，这几天主人有点事，现在回来了"):
            self.assertEqual(brain.infer_op(t), "feed", t)
        for t in ("小馋鲸，抱一个就给你吃大白饭", "还想吃东西啊", "像大白饭呀。那一定亮晶晶的。",
                  "那就晚点吃吧", "晚点再吃吧", "想吃大白饭", "给你吃大白饭，好吗？"):
            self.assertEqual(brain.infer_op(t), "message", t)
        self.assertEqual(EV.classify("抱一个就给你吃大白饭", speaker="主人")["status"], "conditional")
        self.assertEqual(EV.classify("还想吃东西啊", speaker="主人")["status"], "desire")
        self.assertEqual(EV.classify("像大白饭呀。那一定亮晶晶的。", speaker="主人")["status"], "simile")
        op, ops, st = brain.settle_ops("feed", [], "抱一个就给你吃大白饭", "主人")
        self.assertEqual((op, st), ("message", "conditional"))
        self.assertNotIn("feed", ops)

    def test_take_food_verbs_not_leave(self):
        import event_v2 as EV
        self.assertEqual(EV.classify_spoken("饭被收走啦", "主人")[0], "take_food")
        self.assertEqual(EV.classify_spoken("把饭端走了", "主人")[0], "take_food")
        self.assertEqual(EV.classify_spoken("我走了", "主人")[0], "leave")

    def test_no_fake_and_bad_char_guard(self):
        import brain
        self.assertFalse(hasattr(brain, "fallback_reply"))
        self.assertFalse(hasattr(brain, "full_feed_fallback"))
        self.assertEqual(brain.polish("亮晶\ufffd的，像星星～"), "")
        self.assertTrue(any("乱码" in x for x in brain.check_reply("亮晶\ufffd的")))
        self.assertEqual(brain.polish("姊姊在吗"), "姐姐在吗")

    def test_away_days_answer_grounded(self):
        import brain, life, focus
        with tempfile.TemporaryDirectory() as d:
            turns = os.path.join(d, "turns.jsonl")
            now = time.mktime((2026, 12, 25, 15, 5, 0, 0, 0, -1))
            old = time.mktime((2026, 12, 22, 19, 30, 0, 0, 0, -1))
            rows = [{"at": old, "user": "（摸摸头）", "assistant": "呼噜～", "who": "主人"},
                    {"at": now - 240, "user": "小鲸？", "assistant": "…", "who": "主人"},
                    {"at": now - 236, "user": "小鲸你在吗", "assistant": "…", "who": "主人"}]
            with open(turns, "w", encoding="utf-8") as f:
                for r in rows:
                    f.write(json.dumps(r, ensure_ascii=False) + "\n")
            with mock.patch.object(life, "TURNS", turns), \
                    mock.patch.object(life, "last_user_at", return_value=now - 240):
                vg = life.visit_gap(now)
                self.assertIsNotNone(vg)
                self.assertGreater(vg[1], 2 * 86400)
                self.assertIn("隔了", life.now_line(now, sat=0, timeline=True))
        q = "来，给你吃大白饭，小鲸这几天过得怎么样呀"
        bad = "每天都在水缸里打滚，主人摸我尾巴我就笑～"
        self.assertTrue(brain.away_claim_issue(bad, q, vg))
        self.assertFalse(brain.away_claim_issue("主人不在，我好饿，好想主人～", q, vg))
        self.assertFalse(brain.away_claim_issue("每天都在想主人，想被主人摸尾巴～", q, vg))
        self.assertIn("这几天", focus.build(q, "主人"))

    def test_awake_html_reference_and_meta_clean(self):
        import awake
        raw = '想对主机说：主人陪我去吹泡泡嘛～\n\n最终输出：<span style="color:gold">鲸～想和主人一起吹泡泡</span>'
        items = awake.parse_reply(raw)
        val = [v for k, v in items if k == "final"][-1]
        self.assertEqual(awake._clean_out(val), "鲸～想和主人一起吹泡泡")
        self.assertEqual(awake._clean_out("&lt;想对主说&gt;主人抱我一下～"), "主人抱我一下～")
        self.assertTrue(awake._bad_meta_final("想做选项：吹泡泡"))

    def test_night_time_topic_morning_and_diary(self):
        import life_tick as LT
        night = time.mktime((2026, 12, 25, 20, 50, 0, 0, 0, -1))
        noon = time.mktime((2026, 12, 25, 12, 0, 0, 0, 0, -1))
        self.assertFalse(LT.time_ok("主人猜我是不是在晒太阳呀？", night))
        self.assertTrue(LT.time_ok("主人猜我是不是在晒太阳呀？", noon))
        self.assertTrue(LT.topic_echo("主人快回来嘛～我们一起追光吧！",
                                      ["主人快回来摸摸尾巴～我还在追光呀"]))
        self.assertFalse(LT.topic_echo("主人快来看我叠的积木呜～", ["主人快看！我吹泡泡！"]))
        now = time.mktime((2026, 12, 26, 7, 58, 0, 0, 0, -1))
        old = time.mktime((2026, 12, 26, 5, 3, 0, 0, 0, -1))
        fresh = time.mktime((2026, 12, 26, 7, 0, 0, 0, 0, -1))
        with mock.patch.object(LT.SL, "get", return_value={"asleep": False, "wake_at": old}):
            self.assertFalse(LT.morning_window(now))
            self.assertFalse(LT.recent_wake(now, 600))
        with mock.patch.object(LT.SL, "get", return_value={"asleep": False, "wake_at": fresh}):
            self.assertTrue(LT.morning_window(now))
        early = time.mktime((2026, 12, 11, 19, 30, 0, 0, 0, -1))
        self.assertEqual(time.strftime("%Y-%m-%d", time.localtime(LT.diary_target_for_onset(early))), "2026-12-10")
        fb = LT.fallback_diary(now, [], [], [], [], None)
        self.assertNotIn("一直叫", fb)
        self.assertNotIn("想贴着主人睡觉", fb)

    def test_voice_and_model_off_guards(self):
        import life_tick as LT
        with tempfile.TemporaryDirectory() as d:
            flag = os.path.join(d, "model-off")
            with open(flag, "w", encoding="utf-8") as f:
                f.write("x")
            with mock.patch.object(LT, "MODEL_OFF", flag), mock.patch.object(LT, "call_model") as cm:
                self.assertFalse(LT.model_up())
                self.assertEqual(LT.home_voice(time.time(), {}), "")
                self.assertEqual(LT.sleep_voice(time.time(), {}, []), "")
                cm.assert_not_called()

    def test_home_page_refresh_and_no_fake_talk(self):
        p = os.path.join(ROOT, "static", "home.html")
        s = open(p, encoding="utf-8").read()
        self.assertIn('id="refreshBtn"', s)
        self.assertIn("location.reload()", s)
        self.assertIn("talkReady = !!d.model || !!d.off;", s)
        self.assertIn("她这次啥也没说。", s)
        self.assertNotIn("呜……还没醒过来", s)
        self.assertNotIn("呜……我卡了一下", s)

    def test_home_sleep_greet_and_bath_refusal(self):
        import home_world as HW
        now = time.time()
        st = HW.load_state(now)
        st.update({"place": "被窝", "doing": "睡觉", "master_seen_at": now - 8 * 3600})
        ctx = HW.read_context(now)
        ctx.update({"asleep": True, "master_here": True, "last_human": now})
        rng = __import__("random").Random(1)
        self.assertEqual(HW._greet_if_needed(st, ctx, now, rng), "")
        self.assertTrue(HW.bath_line_refuses("呜……水好凉啊，想先看看天空的云～"))
        self.assertFalse(HW.bath_line_refuses("暖暖水～尾巴舒服地卷起来！"))


if __name__ == "__main__":
    unittest.main()
