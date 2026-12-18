# -*- coding: utf-8 -*-
"""小鲸的「醒着时段」（awake.py）：解析、循环、收尾、发消息/想做、暂停、回退。

全离线：模型、记忆、通知都用替身，文件都落在临时目录，不碰线上。
"""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import awake as AW


class Clock:
    def __init__(self, t=1800000000.0):
        self.t = float(t)

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += max(0.001, float(s))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.aw_dir = os.path.join(self.tmp, "awake")
        self.sess_dir = os.path.join(self.aw_dir, "sessions")
        self.inbox = os.path.join(self.tmp, "inbox")
        os.makedirs(self.inbox)
        self.patches = [
            mock.patch.object(AW, "AWAKE_DIR", self.aw_dir),
            mock.patch.object(AW, "SESS_DIR", self.sess_dir),
            mock.patch.object(AW, "LOG", os.path.join(self.aw_dir, "awake.log")),
            mock.patch.object(AW, "LATEST", os.path.join(self.aw_dir, "latest.json")),
            mock.patch.object(AW, "ACTIVE", os.path.join(self.aw_dir, "active.json")),
            mock.patch.object(AW, "LOCKFILE", os.path.join(self.aw_dir, "run.lock")),
            mock.patch.object(AW, "LIFE_FILE", os.path.join(self.tmp, "life.json")),
            mock.patch.object(AW, "DISABLED", os.path.join(self.aw_dir, "disabled")),
            mock.patch.object(AW, "BUDGET", os.path.join(self.aw_dir, "budget.json")),
            mock.patch.object(AW, "DAY", os.path.join(self.aw_dir, "day.json")),
            mock.patch.object(AW, "GEAR_FILE", os.path.join(self.aw_dir, "gear.json")),
            mock.patch.object(AW, "MODEL_OFF", os.path.join(self.tmp, "model-off")),
            mock.patch.object(AW, "TURNS_FILE", os.path.join(self.tmp, "turns.jsonl")),
            mock.patch.object(AW.LT, "self_rows", lambda: []),
            mock.patch.object(AW.HW, "INBOX", self.inbox),
            mock.patch.object(AW.HW, "enabled", lambda: True),
            mock.patch.object(AW, "_state_block", lambda ctx, st, now: "- 测试状态：水里 吹泡泡"),
        ]
        for p in self.patches:
            p.start()
        self.clock = Clock()
        self.prompts = []
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        for p in reversed(self.patches):
            p.stop()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def ctx(self, **kw):
        base = {"asleep": False, "sleepy": 30, "lonely": 10, "belly": 70,
                "last_human": 0, "emotion": {}, "master_here": False}
        base.update(kw)
        return base

    def set_gear(self, n):
        AW.HW.write_json(AW.GEAR_FILE, {"gear": int(n), "at": self.clock.t})

    def set_budget(self, **kw):
        now = self.clock.t
        day = time.strftime("%Y-%m-%d", time.localtime(now))
        hk = time.strftime("%Y-%m-%dT%H", time.localtime(now))
        hc = kw.pop("hour_calls", 0)
        hch = kw.pop("hour_chars", 0)
        b = {"day": day, "calls": kw.get("calls", 0), "chars": kw.get("chars", 0),
             "says": kw.get("says", 0), "sessions": kw.get("sessions", 0),
             "hours": {hk: {"calls": hc, "chars": hch}}}
        AW.HW.write_json(AW.BUDGET, b)

    def fake_model(self, replies, step_sec=5.0):
        """按顺序吐 replies；每次调用把钟往前拨 step_sec 秒，并记下 prompt。"""
        it = iter(replies)
        calls = {"n": 0}

        def fn(msgs, **kw):
            calls["n"] += 1
            self.prompts.append(msgs[1]["content"])
            self.assertLessEqual(kw.get("max_tokens", AW.STEP_MAX_TOKENS), 250)
            self.assertEqual(kw.get("priority", AW.PRIORITY), 2)
            self.clock.t += step_sec
            try:
                r = next(it)
            except StopIteration:
                r = "最终输出：完了"
            if isinstance(r, Exception):
                raise r
            return r
        return fn, calls


class ParseTest(unittest.TestCase):
    def test_notes_and_markers(self):
        items = AW.parse_reply("水底的蓝石头今天亮亮的\n- 翻记忆：蓝石头\n想对主人说：主人我攒了七颗小石头～\n想做：draw\n最终输出：蓝石头亮亮的")
        self.assertEqual(items, [
            ("note", "水底的蓝石头今天亮亮的"),
            ("recall", "蓝石头"),
            ("say", "主人我攒了七颗小石头～"),
            ("do", "draw"),
            ("final", "蓝石头亮亮的"),
        ])

    def test_lenient_markers(self):
        items = AW.parse_reply("**最终输出**：想清楚了\n* 想做: bubble\n查记忆：大白饭\n对主人说：主人吃饭了吗\n想对主任说：主人来嘛～")
        self.assertEqual(items, [
            ("final", "想清楚了"), ("do", "bubble"), ("recall", "大白饭"),
            ("say", "主人吃饭了吗"), ("say", "主人来嘛～")])

    def test_wrapped_markers(self):
        # 小模型爱把标记套上引号/书名号，值里带尖括号
        items = AW.parse_reply("「翻记忆：<想问主人为什么总在夜里回来>」\n「想做: door等主人」\n«想对老板说：主人能摸摸小黄 duck吗？»\n「最终输出 ：主人摸摸鸭子」")
        self.assertEqual(items, [
            ("recall", "想问主人为什么总在夜里回来"),
            ("do", "door等主人"),
            ("say", "主人能摸摸小黄 duck吗？"),
            ("final", "主人摸摸鸭子"),
        ])

    def test_plain_sentence_not_marker(self):
        # 不是行首「对…说：」的普通句子不算标记
        self.assertEqual(AW.parse_reply("我想对你说一件事"), [("note", "我想对你说一件事")])

    def test_empty_final_ignored(self):
        items = AW.parse_reply("再想想\n最终输出：\n还有一句")
        self.assertEqual(items, [("note", "再想想"), ("note", "还有一句")])

    def test_empty_raw(self):
        self.assertEqual(AW.parse_reply("  \n\n"), [])
        self.assertEqual(AW.parse_reply(None), [])


class FlowTest(Base):
    def test_full_flow_final(self):
        self.set_gear(5)  # 5 步的流程要在小时预算内（档 3 每小时只 4 次）
        replies = [
            "水底的蓝石头今天亮亮的",
            "翻记忆：蓝石头",
            "想对主人说：主人，我攒了七颗小石头～",
            "想做：draw",
            "最终输出：蓝石头亮亮的，我想画下来",
        ]
        fn, calls = self.fake_model(replies)
        queries = []
        with mock.patch.object(AW, "_model", lambda prompt, **k: fn([{"role": "system", "content": ""}, {"role": "user", "content": prompt}], **k) or ""), \
             mock.patch.object(AW.HW, "read_context", lambda now: self.ctx()), \
             mock.patch.object(AW.HW, "load_state", lambda now: {"place": "水里", "doing": "吹泡泡"}), \
             mock.patch.object(AW, "_search_memory", lambda q: queries.append(q) or ["蓝石头在架子上", "12-16 主人送的小石头"]), \
             mock.patch.object(AW.LT, "last_self_texts", lambda n=3: []), \
             mock.patch.object(AW.LT, "too_similar", lambda t, r: False), \
             mock.patch.object(AW.LT, "record_self") as rec:
            sess = AW.run_session(minutes=5, clock=self.clock, sleeper=self.clock.sleep, quiet=True)
        self.assertEqual(sess["state"], "ended")
        self.assertEqual(sess["end_reason"], "final")
        self.assertEqual(sess["final_output"], "蓝石头亮亮的，我想画下来")
        self.assertEqual(calls["n"], 5)
        self.assertEqual(sess["draft"], ["水底的蓝石头今天亮亮的"])
        self.assertEqual(sess["counts"], {"recall": 1, "say": 1, "do": 1, "trim": 0})
        self.assertEqual(queries, ["蓝石头"])
        self.assertEqual(sess["recalled"], ["蓝石头在架子上", "12-16 主人送的小石头"])
        # 翻记忆的结果从下一步开始进 prompt
        self.assertNotIn("蓝石头在架子上", self.prompts[1])
        self.assertIn("蓝石头在架子上", self.prompts[2])
        self.assertIn("【草稿纸】", self.prompts[2])
        self.assertIn("水底的蓝石头今天亮亮的", self.prompts[2])
        # 发消息
        rec.assert_called_once_with("主人，我攒了七颗小石头～")
        # 想做 → 写进 home/inbox 的 intent
        files = [f for f in os.listdir(self.inbox) if f.endswith(".json")]
        self.assertEqual(len(files), 1)
        rec_in = json.load(open(os.path.join(self.inbox, files[0]), encoding="utf-8"))
        self.assertEqual((rec_in["kind"], rec_in["do"]), ("intent", "draw"))
        # 产物文件
        self.assertTrue(os.path.exists(os.path.join(self.sess_dir, "sess-%s.json" % sess["id"])))
        paper = open(os.path.join(self.sess_dir, "paper-%s.md" % sess["id"]), encoding="utf-8").read()
        self.assertIn("蓝石头亮亮的，我想画下来", paper)
        latest = json.load(open(AW.LATEST, encoding="utf-8"))
        self.assertEqual((latest["state"], latest["end_reason"]), ("ended", "final"))
        self.assertFalse(os.path.exists(AW.ACTIVE))

    def test_time_up(self):
        replies = ["第一句", "第二句", "第三句", "第四句", "第五句"]
        fn, calls = self.fake_model(replies, step_sec=25.0)  # 5 分钟 → 12 次上限，这里先给 5 句后 StopIteration 会出最终输出
        # 时间：每步 25s，1 分钟只够 2 步多；用 1 分钟
        with mock.patch.object(AW, "_model", lambda prompt, **k: fn([{"role": "system", "content": ""}, {"role": "user", "content": prompt}], **k) or ""), \
             mock.patch.object(AW.HW, "read_context", lambda now: self.ctx()), \
             mock.patch.object(AW.HW, "load_state", lambda now: {"place": "水里"}), \
             mock.patch.object(AW.LT, "last_self_texts", lambda n=3: []), \
             mock.patch.object(AW.LT, "too_similar", lambda t, r: False):
            sess = AW.run_session(minutes=1, clock=self.clock, sleeper=self.clock.sleep, quiet=True)
        self.assertEqual(sess["end_reason"], "time_up")
        self.assertIsNone(sess["final_output"])
        self.assertEqual(calls["n"], 3)  # 0s→25s→50s 各一次，75s 时到点
        self.assertEqual(sess["draft"], ["第一句", "第二句", "第三句"])

    def test_pause_while_master_talks(self):
        fn, calls = self.fake_model(["不该被叫到"])
        with mock.patch.object(AW, "_model", lambda prompt, **k: fn([{"role": "system", "content": ""}, {"role": "user", "content": prompt}], **k) or ""), \
             mock.patch.object(AW.HW, "read_context", lambda now: self.ctx(last_human=self.clock.t - 10)), \
             mock.patch.object(AW.HW, "load_state", lambda now: {"place": "水里"}):
            sess = AW.run_session(minutes=0.2, clock=self.clock, sleeper=self.clock.sleep, quiet=True)
        self.assertEqual(sess["end_reason"], "time_up")
        self.assertEqual(calls["n"], 0)  # 主人正在说话：一次模型都不调
        self.assertTrue(any(s.get("kind") == "pause" for s in sess["steps"]))

    def test_asleep_stops(self):
        fn, calls = self.fake_model(["不该被叫到"])
        with mock.patch.object(AW, "_model", lambda prompt, **k: fn([{"role": "system", "content": ""}, {"role": "user", "content": prompt}], **k) or ""), \
             mock.patch.object(AW.HW, "read_context", lambda now: self.ctx(asleep=True)), \
             mock.patch.object(AW.HW, "load_state", lambda now: {"place": "被窝"}):
            sess = AW.run_session(minutes=5, clock=self.clock, sleeper=self.clock.sleep, quiet=True)
        self.assertEqual(sess["end_reason"], "asleep")
        self.assertEqual(calls["n"], 0)

    def test_stuck_loop_stops(self):
        fn, calls = self.fake_model(["嗯……", "嗯……", "嗯……", "嗯……"], step_sec=3.0)
        with mock.patch.object(AW, "_model", lambda prompt, **k: fn([{"role": "system", "content": ""}, {"role": "user", "content": prompt}], **k) or ""), \
             mock.patch.object(AW.HW, "read_context", lambda now: self.ctx()), \
             mock.patch.object(AW.HW, "load_state", lambda now: {"place": "水里"}):
            sess = AW.run_session(minutes=5, clock=self.clock, sleeper=self.clock.sleep, quiet=True)
        self.assertEqual(sess["end_reason"], "stuck")
        self.assertEqual(calls["n"], 3)  # 1 次正常 + 2 次重复 → 收

    def test_model_failed(self):
        with mock.patch.object(AW, "_model", lambda prompt, **k: ""), \
             mock.patch.object(AW.HW, "read_context", lambda now: self.ctx()), \
             mock.patch.object(AW.HW, "load_state", lambda now: {"place": "水里"}):
            sess = AW.run_session(minutes=5, clock=self.clock, sleeper=self.clock.sleep, quiet=True)
        self.assertEqual(sess["end_reason"], "model_failed")
        self.assertEqual(len(sess["steps"]), 2)
        self.assertTrue(all(s.get("ok") is False for s in sess["steps"]))

    def test_trim_when_draft_grows(self):
        big = "\n".join("想法%d" % i for i in range(1, 13))
        items_seen = []

        def model(prompt, system=None, **k):
            items_seen.append(prompt)
            self.clock.t += 4
            if "修剪草稿纸" in prompt:
                return "想蓝石头\n想主人回来"
            if len(items_seen) <= 2:
                return big
            return "最终输出：好了"

        with mock.patch.object(AW, "_model", model), \
             mock.patch.object(AW.HW, "read_context", lambda now: self.ctx()), \
             mock.patch.object(AW.HW, "load_state", lambda now: {"place": "水里"}):
            sess = AW.run_session(minutes=5, clock=self.clock, sleeper=self.clock.sleep, quiet=True)
        self.assertEqual(sess["end_reason"], "final")
        self.assertEqual(sess["counts"]["trim"], 1)
        self.assertEqual(sess["draft"], ["想蓝石头", "想主人回来"])
        self.assertTrue(any("修剪草稿纸" in p for p in items_seen))

    def test_say_cap_and_dedupe(self):
        self.set_gear(5)
        replies = [
            "想对主人说：话一", "想对主人说：话二", "想对主人说：话三", "想对主人说：话四",
            "最终输出：好",
        ]
        fn, calls = self.fake_model(replies)
        with mock.patch.object(AW, "_model", lambda prompt, **k: fn([{"role": "system", "content": ""}, {"role": "user", "content": prompt}], **k) or ""), \
             mock.patch.object(AW.HW, "read_context", lambda now: self.ctx()), \
             mock.patch.object(AW.HW, "load_state", lambda now: {"place": "水里"}), \
             mock.patch.object(AW.LT, "last_self_texts", lambda n=3: ["话一"]), \
             mock.patch.object(AW.LT, "too_similar", lambda t, r: t in r), \
             mock.patch.object(AW.LT, "record_self") as rec:
            sess = AW.run_session(minutes=5, clock=self.clock, sleeper=self.clock.sleep, quiet=True)
        # 话一跟最近说过的一样被滤掉；其余真的记下来的才计数
        sent = [c.args[0] for c in rec.call_args_list]
        self.assertNotIn("话一", sent)
        self.assertIn("话二", sent)
        self.assertIn("话三", sent)
        self.assertLessEqual(len(sent), AW.MAX_SAY)

    def test_dry_writes_nothing_outside(self):
        replies = [
            "想法",
            "想做：draw",
            "想对主人说：主人呀",
            "最终输出：结束",
        ]
        fn, calls = self.fake_model(replies)
        with mock.patch.object(AW, "_model", lambda prompt, **k: fn([{"role": "system", "content": ""}, {"role": "user", "content": prompt}], **k) or ""), \
             mock.patch.object(AW.HW, "read_context", lambda now: self.ctx()), \
             mock.patch.object(AW.HW, "load_state", lambda now: {"place": "水里"}), \
             mock.patch.object(AW.LT, "last_self_texts", lambda n=3: []), \
             mock.patch.object(AW.LT, "too_similar", lambda t, r: False), \
             mock.patch.object(AW.LT, "record_self") as rec:
            sess = AW.run_session(minutes=5, dry=True, clock=self.clock, sleeper=self.clock.sleep, quiet=True)
        self.assertEqual(sess["end_reason"], "final")
        rec.assert_not_called()
        self.assertEqual(os.listdir(self.inbox), [])  # 不写 intent 进她的收件箱
        acts = [s.get("actions") or {} for s in sess["steps"]]
        self.assertTrue(any((a.get("想对主人说") or {}).get("why") == "dry" for a in acts))
        self.assertTrue(any((a.get("想做") or {}).get("dry") for a in acts))

    def test_disabled_switch(self):
        os.makedirs(self.aw_dir, exist_ok=True)
        open(AW.DISABLED, "w").close()
        sess = AW.run_session(minutes=1, clock=self.clock, sleeper=self.clock.sleep, quiet=True)
        self.assertEqual((sess["state"], sess["reason"]), ("refused", "disabled"))

    def test_bad_do_key_ignored(self):
        replies = ["想做：fly", "最终输出：好"]
        fn, calls = self.fake_model(replies)
        with mock.patch.object(AW, "_model", lambda prompt, **k: fn([{"role": "system", "content": ""}, {"role": "user", "content": prompt}], **k) or ""), \
             mock.patch.object(AW.HW, "read_context", lambda now: self.ctx()), \
             mock.patch.object(AW.HW, "load_state", lambda now: {"place": "水里"}):
            sess = AW.run_session(minutes=5, clock=self.clock, sleeper=self.clock.sleep, quiet=True)
        self.assertEqual(sess["counts"]["do"], 0)
        self.assertEqual(os.listdir(self.inbox), [])


class BudgetTest(Base):
    def _run(self, model):
        ps = [mock.patch.object(AW, "_model", model),
              mock.patch.object(AW.HW, "read_context", lambda now: self.ctx()),
              mock.patch.object(AW.HW, "load_state", lambda now: {"place": "水里"})]
        for p in ps:
            p.start()
        try:
            return AW.run_session(minutes=5, clock=self.clock, sleeper=self.clock.sleep, quiet=True)
        finally:
            for p in reversed(ps):
                p.stop()

    def _counting_model(self):
        n = {"i": 0}

        def model(prompt, system=None, **k):
            n["i"] += 1
            self.clock.t += 3
            return "想法%d" % n["i"]
        return model, n

    def test_daily_call_cap(self):
        cfg = AW.GEAR_BY_N[3]
        self.set_budget(calls=cfg["day_calls"] - 1)
        model, n = self._counting_model()
        sess = self._run(model)
        self.assertEqual(sess["end_reason"], "budget:daily_calls")
        self.assertEqual(n["i"], 1)
        b = json.load(open(AW.BUDGET, encoding="utf-8"))
        self.assertEqual(b["calls"], cfg["day_calls"])

    def test_hourly_call_cap(self):
        cfg = AW.GEAR_BY_N[3]
        self.set_budget(hour_calls=cfg["hour_calls"] - 1)
        model, n = self._counting_model()
        sess = self._run(model)
        self.assertEqual(sess["end_reason"], "budget:hourly_calls")
        self.assertEqual(n["i"], 1)

    def test_daily_chars_cap(self):
        cfg = AW.GEAR_BY_N[3]
        self.set_budget(chars=cfg["day_chars"] - 1)
        model, n = self._counting_model()
        sess = self._run(model)
        self.assertEqual(sess["end_reason"], "budget:daily_chars")
        self.assertEqual(n["i"], 1)

    def test_gear_lower_caps_tighter(self):
        self.assertLess(AW.GEAR_BY_N[1]["day_calls"], AW.GEAR_BY_N[3]["day_calls"])
        self.assertLess(AW.GEAR_BY_N[3]["day_calls"], AW.GEAR_BY_N[7]["day_calls"])
        self.set_gear(1)
        self.set_budget(calls=AW.GEAR_BY_N[1]["day_calls"])
        self.assertEqual(AW.budget_block(self.clock.t), "daily_calls")

    def test_gear_zero_manual_uses_top_budget(self):
        self.set_gear(0)
        self.assertEqual(AW.gear_cfg()["n"], 7)

    def test_daily_say_cap(self):
        self.set_gear(5)
        cap = AW.GEAR_BY_N[5]["day_say"]
        self.set_budget(says=cap - 1)  # 造一次真实发送就到当天上限
        replies = ["想对主人说：第一句", "想对主人说：第二句", "最终输出：好"]
        fn, calls = self.fake_model(replies)
        with mock.patch.object(AW, "_model", lambda prompt, **k: fn([{"role": "system", "content": ""}, {"role": "user", "content": prompt}], **k) or ""), \
             mock.patch.object(AW.HW, "read_context", lambda now: self.ctx()), \
             mock.patch.object(AW.HW, "load_state", lambda now: {"place": "水里"}), \
             mock.patch.object(AW.LT, "last_self_texts", lambda n=3: []), \
             mock.patch.object(AW.LT, "too_similar", lambda t, r: False), \
             mock.patch.object(AW.LT, "record_self") as rec:
            sess = AW.run_session(minutes=5, clock=self.clock, sleeper=self.clock.sleep, quiet=True)
        rec.assert_called_once_with("第一句")
        ways = [(s.get("actions") or {}).get("想对主人说", {}).get("why") for s in sess["steps"] if s.get("actions")]
        self.assertIn("day_say_cap", ways)
        b = json.load(open(AW.BUDGET, encoding="utf-8"))
        self.assertEqual(b["says"], cap)
        self.assertEqual(sess["counts"]["say"], 1)  # 只有真发出去的才计数

    def test_say_min_gap_any_gear(self):
        self.set_gear(7)  # 就算一直醒，也不能短时间连着找主人
        replies = ["想对主人说：主人～", "最终输出：好"]
        fn, calls = self.fake_model(replies)
        with mock.patch.object(AW, "_model", lambda prompt, **k: fn([{"role": "system", "content": ""}, {"role": "user", "content": prompt}], **k) or ""), \
             mock.patch.object(AW.HW, "read_context", lambda now: self.ctx()), \
             mock.patch.object(AW.HW, "load_state", lambda now: {"place": "水里"}), \
             mock.patch.object(AW.LT, "last_self_texts", lambda n=3: []), \
             mock.patch.object(AW.LT, "too_similar", lambda t, r: False), \
             mock.patch.object(AW.LT, "self_rows", lambda: [{"at": self.clock.t - 600, "text": "刚才找过"}]), \
             mock.patch.object(AW.LT, "record_self"):
            sess = AW.run_session(minutes=5, clock=self.clock, sleeper=self.clock.sleep, quiet=True)
        ways = [(s.get("actions") or {}).get("想对主人说", {}).get("why") for s in sess["steps"] if s.get("actions")]
        self.assertIn("too_soon", ways)


class GearTest(Base):
    def test_default_and_set(self):
        self.assertEqual(AW.get_gear(), AW.DEFAULT_GEAR)
        self.assertEqual(AW.set_gear(7)["name"], "一直醒")
        self.assertEqual(AW.get_gear(), 7)
        with self.assertRaises(ValueError):
            AW.set_gear(99)
        self.assertEqual(AW.get_gear(), 7)

    def test_many_gears_ordered(self):
        gs = [g for g in AW.GEARS if g["n"] > 0]
        self.assertGreaterEqual(len(gs), 6)
        self.assertEqual(AW.GEARS[0]["n"], 0)
        self.assertIsNone(AW.GEARS[0]["gap"])
        for a, b in zip(gs, gs[1:]):
            self.assertLessEqual(b["gap"][0], a["gap"][0])
            self.assertLessEqual(b["gap"][1], a["gap"][1])
            self.assertGreaterEqual(b["day_calls"], a["day_calls"])
            self.assertGreaterEqual(b["day_say"], a["day_say"])
            self.assertLessEqual(b["day_say"], 12)  # 最高档也不能太频繁找主人


class NewMessagesTest(Base):
    def test_reads_new_chat_messages_while_awake(self):
        turns = AW.TURNS_FILE
        os.makedirs(os.path.dirname(turns), exist_ok=True)

        def app(user, assistant="", who=""):
            with open(turns, "a", encoding="utf-8") as f:
                f.write(json.dumps({"at": self.clock.t, "user": user, "assistant": assistant,
                                    "who": who}, ensure_ascii=False) + "\n")

        app("旧消息（醒之前）", "嗯")

        def model(prompt, system=None, **k):
            self.prompts.append(prompt)
            self.clock.t += 5
            if len(self.prompts) == 1:
                app("在干嘛呀", "在想你")
                app("", "我自己说的不算")
                return "先看看"
            return "最终输出：好了"

        with mock.patch.object(AW, "_model", model), \
             mock.patch.object(AW.HW, "read_context", lambda now: self.ctx()), \
             mock.patch.object(AW.HW, "load_state", lambda now: {"place": "水里"}):
            sess = AW.run_session(minutes=5, clock=self.clock, sleeper=self.clock.sleep, quiet=True)
        self.assertEqual(sess["end_reason"], "final")
        self.assertNotIn("旧消息", self.prompts[0])
        self.assertEqual([m["seq"] for m in sess["new_messages"]], [2])
        self.assertEqual(sess["seen_seq"], 3)
        s2 = self.prompts[1]
        self.assertIn("房间里新来的消息", s2)
        self.assertIn("主人：在干嘛呀", s2)
        self.assertNotIn("我自己说的", s2)


class DayModeTest(Base):
    def _stub_session(self, log):
        def fake(**kw):
            log.append(dict(kw))
            self.clock.t += 30
            return {"state": "ended", "id": "stub", "end_reason": "final",
                    "final_output": "好", "steps": [{"kind": "call"}]}
        return fake

    def test_day_loop_sleeps_then_wakes_and_runs(self):
        log = []
        t0 = self.clock.t
        self.set_gear(5)
        cfg = AW.GEAR_BY_N[5]
        with mock.patch.object(AW, "run_session", self._stub_session(log)), \
             mock.patch.object(AW.HW, "read_context", lambda now: self.ctx(asleep=(now < t0 + 25))), \
             mock.patch.object(AW, "DAY_FIRST_DELAY", 20):
            r = AW.run_day(clock=self.clock, sleeper=self.clock.sleep, quiet=True, max_loops=6)
        self.assertEqual(r["state"], "stopped")
        self.assertEqual(len(log), 1)  # 睡着时不动；醒了且到点才跑一段
        self.assertEqual(log[0]["source"], "day")
        self.assertEqual(log[0]["max_steps"], cfg["steps"])
        self.assertEqual(log[0]["minutes"], cfg["minutes"])
        self.assertGreaterEqual(self.clock.t, t0 + 25)
        day = json.load(open(AW.DAY, encoding="utf-8"))
        self.assertEqual(day["state"], "stopped")

    def test_day_skips_when_budget_exhausted(self):
        log = []
        self.set_gear(1)
        self.set_budget(calls=AW.GEAR_BY_N[1]["day_calls"])
        with mock.patch.object(AW, "run_session", self._stub_session(log)), \
             mock.patch.object(AW.HW, "read_context", lambda now: self.ctx()), \
             mock.patch.object(AW, "DAY_FIRST_DELAY", 0):
            r = AW.run_day(clock=self.clock, sleeper=self.clock.sleep, quiet=True, max_loops=1)
        self.assertEqual(len(log), 0)
        self.assertEqual(r["last_state"], "budget:daily_calls")
        day = json.load(open(AW.DAY, encoding="utf-8"))
        self.assertEqual(day["state"], "stopped")

    def test_day_survives_tick_exception(self):
        log = []
        calls = {"n": 0}

        def ctx(now):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("boom")
            return self.ctx(asleep=True)

        self.set_gear(3)
        with mock.patch.object(AW, "run_session", self._stub_session(log)), \
             mock.patch.object(AW.HW, "read_context", ctx):
            r = AW.run_day(clock=self.clock, sleeper=self.clock.sleep, quiet=True, max_loops=3)
        self.assertEqual(r["state"], "stopped")
        self.assertEqual(r["last_state"], "asleep")  # 第一拍抛异常也没退出守护，下一拍照常
        self.assertGreaterEqual(calls["n"], 2)

    def test_day_gear_zero_off(self):
        log = []
        self.set_gear(0)
        with mock.patch.object(AW, "run_session", self._stub_session(log)), \
             mock.patch.object(AW.HW, "read_context", lambda now: self.ctx()), \
             mock.patch.object(AW, "DAY_FIRST_DELAY", 0):
            r = AW.run_day(clock=self.clock, sleeper=self.clock.sleep, quiet=True, max_loops=2)
        self.assertEqual(len(log), 0)
        self.assertEqual(r["last_state"], "off")

    def test_day_model_off_idle(self):
        log = []
        open(AW.MODEL_OFF, "w").close()
        with mock.patch.object(AW, "run_session", self._stub_session(log)), \
             mock.patch.object(AW.HW, "read_context", lambda now: self.ctx()):
            r = AW.run_day(clock=self.clock, sleeper=self.clock.sleep, quiet=True, max_loops=2)
        self.assertEqual(len(log), 0)
        self.assertEqual(r["last_state"], "model_off")

    def test_day_disabled(self):
        os.makedirs(self.aw_dir, exist_ok=True)
        open(AW.DISABLED, "w").close()
        r = AW.run_day(clock=self.clock, sleeper=self.clock.sleep, quiet=True, max_loops=1)
        self.assertEqual(r["state"], "disabled")


class SpeechTest(Base):
    """说话就走对话区（self_msgs → 家里「说话」标签），不往事件区写孤零零一条；
    最终输出只留在草稿纸/会话记录里。"""

    def _run(self, replies, dry=False, minutes=5, extra=None):
        fn, calls = self.fake_model(replies)
        patches = [
            mock.patch.object(AW, "_model", lambda prompt, **k: fn([{"role": "system", "content": ""}, {"role": "user", "content": prompt}], **k) or ""),
            mock.patch.object(AW.HW, "read_context", lambda now: self.ctx()),
            mock.patch.object(AW.HW, "load_state", lambda now: {"place": "水里", "doing": "吹泡泡"}),
            mock.patch.object(AW.LT, "last_self_texts", lambda n=3: []),
            mock.patch.object(AW.LT, "too_similar", lambda t, r: False),
        ]
        for p in patches:
            p.start()
        try:
            with mock.patch.object(AW.LT, "record_self") as rec:
                sess = AW.run_session(minutes=minutes, dry=dry, clock=self.clock, sleeper=self.clock.sleep, quiet=True)
                return sess, rec
        finally:
            for p in reversed(patches):
                p.stop()

    def test_say_goes_to_chat_selfmsgs_only(self):
        sess, rec = self._run(["想法", "想对主人说：主人呀", "最终输出：今天想清楚了"])
        self.assertEqual(sess["end_reason"], "final")
        rec.assert_called_once_with("主人呀")
        self.assertEqual(sess["counts"]["say"], 1)
        # 家里「说话」标签读 /api/history（turns + self_msgs）；这里不写任何账本/事件
        self.assertFalse(hasattr(AW, "_record_ledger"))
        self.assertNotIn("home_awake", AW.HW.HIGHLIGHT_OPS)
        self.assertNotIn("home_awake", AW.HW._PAGE_KEEP)

    def test_say_bumps_life_self_counters(self):
        # 发了之后 life.json 的 last_self_at/self_count 跟着走，life_tick 的 90 分钟/每天 4 条闸能看到
        self._run(["想对主人说：主人呀", "最终输出：好"])
        life = json.load(open(AW.LIFE_FILE, encoding="utf-8"))
        self.assertEqual(life["self_count"], 1)
        self.assertGreater(life["last_self_at"], 0)

    def test_final_output_stays_on_paper(self):
        sess, rec = self._run(["最终输出：主人，我想你了，能抱抱吗？"])
        self.assertEqual(sess["end_reason"], "final")
        paper = open(os.path.join(self.sess_dir, "paper-%s.md" % sess["id"]), encoding="utf-8").read()
        self.assertIn("主人，我想你了，能抱抱吗？", paper)

    def test_dry_sends_nothing_and_no_budget(self):
        sess, rec = self._run(["想法", "想对主人说：主人呀", "最终输出：好了"], dry=True)
        rec.assert_not_called()
        self.assertEqual(sess["counts"]["say"], 0)
        self.assertFalse(os.path.exists(AW.BUDGET))  # 演练不花预算、不建 budget.json
        self.assertFalse(os.path.exists(AW.LOCKFILE))  # 锁也收干净了

    def test_mid_session_disabled_stops(self):
        def model(prompt, system=None, **k):
            self.prompts.append(prompt)
            self.clock.t += 3
            if len(self.prompts) == 1:
                os.makedirs(self.aw_dir, exist_ok=True)
                open(AW.DISABLED, "w").close()  # 跑到一半被禁用
                return "第一句"
            return "第二句"
        ps = [mock.patch.object(AW, "_model", model),
              mock.patch.object(AW.HW, "read_context", lambda now: self.ctx()),
              mock.patch.object(AW.HW, "load_state", lambda now: {"place": "水里"})]
        for p in ps:
            p.start()
        try:
            sess = AW.run_session(minutes=5, clock=self.clock, sleeper=self.clock.sleep, quiet=True)
        finally:
            for p in reversed(ps):
                p.stop()
        self.assertEqual(sess["end_reason"], "disabled")
        self.assertEqual(len(self.prompts), 1)

    def test_multiple_intents_same_step_get_distinct_ids(self):
        sess, rec = self._run(["想做：draw\n想做：swim", "最终输出：好"])
        files = sorted(f for f in os.listdir(self.inbox) if f.endswith(".json"))
        self.assertEqual(len(files), 2)
        dos = sorted(json.load(open(os.path.join(self.inbox, f), encoding="utf-8"))["do"] for f in files)
        self.assertEqual(dos, ["draw", "swim"])
        self.assertEqual(sess["counts"]["do"], 2)

    def test_budget_resets_next_day(self):
        self.set_budget(calls=999, chars=999999, says=99, hour_calls=99)
        self.clock.t += 2 * 86400
        b = AW._budget_load(self.clock.t)
        self.assertEqual((b["calls"], b["chars"], b["says"]), (0, 0, 0))
        self.assertEqual(AW.budget_block(self.clock.t), "")


class LockTest(Base):
    def test_busy_when_lock_held_by_live_awake_process(self):
        os.makedirs(self.aw_dir, exist_ok=True)
        open(AW.LOCKFILE, "w").write(str(os.getpid()))
        with mock.patch.object(AW, "_pid_is_awake", lambda pid: True):
            r = AW.run_session(minutes=1, clock=self.clock, sleeper=self.clock.sleep, quiet=True)
        self.assertEqual((r["state"], r["reason"]), ("busy", "already_running"))

    def test_stale_lock_is_replaced(self):
        os.makedirs(self.aw_dir, exist_ok=True)
        open(AW.LOCKFILE, "w").write("999999")
        with mock.patch.object(AW, "_pid_is_awake", lambda pid: False):
            ok = AW._acquire_lock()
        self.assertTrue(ok)
        self.assertEqual(int(open(AW.LOCKFILE).read().strip()), os.getpid())
        AW._release_lock()
        self.assertFalse(os.path.exists(AW.LOCKFILE))

    def test_empty_lock_treated_as_busy(self):
        # 别人刚建锁还没写 pid 的空文件窗：当被占着，别删
        os.makedirs(self.aw_dir, exist_ok=True)
        open(AW.LOCKFILE, "w").close()
        with mock.patch.object(AW, "_pid_is_awake", lambda pid: False):
            ok = AW._acquire_lock()
        self.assertFalse(ok)
        self.assertTrue(os.path.exists(AW.LOCKFILE))


class LifeMergeTest(Base):
    def test_write_life_keeps_awake_bump(self):
        day = time.strftime("%Y-%m-%d", time.localtime(self.clock.t))
        AW.HW.write_json(AW.LIFE_FILE, {"day": day, "self_count": 1, "last_self_at": self.clock.t})
        with mock.patch.object(AW.LT, "LIFE", AW.LIFE_FILE), \
             mock.patch.object(AW.LT, "PING", os.path.dirname(AW.LIFE_FILE)):
            st = {"day": day, "self_count": 1, "last_self_at": 0}
            AW.LT.write_life(st, self0=0)  # 本拍自己发了一条（delta=1），期间 awake 也加了一条
        cur = json.load(open(AW.LIFE_FILE, encoding="utf-8"))
        self.assertEqual(cur["self_count"], 2)
        self.assertGreater(cur["last_self_at"], 0)


class GearOffTest(Base):
    def test_gear_off_mid_day_session_stops(self):
        self.set_gear(7)

        def model(prompt, system=None, **k):
            self.prompts.append(prompt)
            self.clock.t += 3
            if len(self.prompts) == 1:
                self.set_gear(0)  # 跑到一半，界面上选了「关掉」
                return "第一句"
            return "第二句"

        ps = [mock.patch.object(AW, "_model", model),
              mock.patch.object(AW.HW, "read_context", lambda now: self.ctx()),
              mock.patch.object(AW.HW, "load_state", lambda now: {"place": "水里"})]
        for p in ps:
            p.start()
        try:
            sess = AW.run_session(minutes=5, source="day", clock=self.clock, sleeper=self.clock.sleep, quiet=True)
        finally:
            for p in reversed(ps):
                p.stop()
        self.assertEqual(sess["end_reason"], "gear_off")
        self.assertEqual(len(self.prompts), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
