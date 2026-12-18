# -*- coding: utf-8 -*-
"""自我档 + 成长档（小鲸）：抽取、跨天门槛、候选/审批、注入相关性、锁与并发。全部沙盒临时目录。"""
import json
import os
import sys
import tempfile
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import growth as G
import selfview as SV
import safestore as SS


def _ts(day, hh=12, mm=0):
    return time.mktime(time.strptime("%s %02d:%02d" % (day, hh, mm), "%Y-%m-%d %H:%M"))


class _Sandbox(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        for d in ("persona", "memory", "ping", "账本", "session"):
            os.makedirs(os.path.join(self.root, d), exist_ok=True)
        self.old = (SV.FILE, SV.LEDGER, SV.ROOT, G.FILE, G.LOG, G.LEDGER, G.ROOT, G.PARTNERS)
        G.PARTNERS = ("伙伴",)
        SV.ROOT = G.ROOT = self.root
        SV.FILE = os.path.join(self.root, "persona", "self.json")
        G.FILE = os.path.join(self.root, "persona", "growth.json")
        G.LOG = os.path.join(self.root, "ping", "growth-log.jsonl")
        SV.LEDGER = G.LEDGER = os.path.join(self.root, "账本")

    def tearDown(self):
        SV.FILE, SV.LEDGER, SV.ROOT, G.FILE, G.LOG, G.LEDGER, G.ROOT, G.PARTNERS = self.old
        self.tmp.cleanup()

    def ledger(self, day, rows):
        fp = os.path.join(SV.LEDGER, "events-%s.jsonl" % day)
        with open(fp, "a", encoding="utf-8", newline="\n") as f:
            for i, r in enumerate(rows):
                r = dict(r)
                r.setdefault("channel", "home")
                r.setdefault("day", day)
                r.setdefault("who", "小鲸")
                r.setdefault("at", _ts(day) + i)
                r.setdefault("event_id", "ev%d-%s" % (i, day))
                f.write(json.dumps(r, ensure_ascii=False) + "\n")

    def turn(self, day, user, assistant, who="主人", hh=12):
        fp = os.path.join(self.root, "memory", "turns.jsonl")
        row = {"at": _ts(day, hh), "user": user, "assistant": assistant, "who": who}
        with open(fp, "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


class ExtractTest(unittest.TestCase):
    def test_extract_said_positives_and_filters(self):
        got = [e["fact"] for e in SV.extract_said("我不喜欢被笑。我是聪明鲸！我会保护自己的。")]
        self.assertIn("不喜欢被笑", got)
        self.assertIn("是聪明鲸", got)
        self.assertIn("会保护自己的", got)
        for bad in ("我喜欢这个。", "我喜欢你。", "我喜欢什么？", "主人说我是乖宝宝。", "我会去找主人的。",
                    "我不喜欢。", "我最喜欢了。", "我怕他生气。", "我是不好的。"):
            self.assertEqual(SV.extract_said(bad), [], bad)

    def test_extract_growth(self):
        got = G.extract_growth("我现在会自己穿袜子了。我学会找主人了！我不再怕黑了。")
        facts = [e["fact"] for e in got]
        self.assertTrue(any("现在会自己穿" in f for f in facts), facts)
        self.assertTrue(any("学会找主人" in f for f in facts), facts)
        self.assertTrue(any("不再怕黑" in f for f in facts), facts)
        self.assertEqual(G.extract_growth("主人说我会飞了。"), [])
        self.assertEqual(G.extract_growth("我会去玩。"), [])


class SelfObserveTest(_Sandbox):
    def test_notice_reply_skips_reactive_and_needs_two_days(self):
        t1 = _ts("2026-12-18", 10)
        self.assertEqual(SV.notice_reply("我不喜欢被笑。", t1, user="不笑小鲸，小鲸最可爱"), 0)
        self.assertEqual(SV.active(), [])
        self.assertEqual(SV.notice_reply("我不喜欢被笑。", t1, user="今天我们一起玩吧"), 1)
        self.assertEqual(SV.active(), [])  # 只有一天：候选，不注入
        self.assertIn("不喜欢被笑", [c["fact"] for c in SV.candidates()])
        self.assertEqual(SV.recall_lines("你喜欢什么呀？", t1), "")
        t2 = t1 + 86400
        SV.notice_reply("我不喜欢被笑。", t2, user="今天我们一起玩吧")
        act = SV.active()
        self.assertEqual(len(act), 1)
        self.assertEqual(act[0]["fact"], "不喜欢被笑")
        out = SV.recall_lines("你喜欢什么呀？", t2)
        self.assertIn("不喜欢被笑", out)
        self.assertNotIn("我喜欢", out)
        self.assertNotIn("我常常", out)

    def test_observe_only_her_choice_and_thresholds(self):
        for i, day in enumerate(("2026-12-16", "2026-12-17", "2026-12-18")):
            rows = [{"op": "home_wait", "her": "door", "doing": "等主人", "verbatim": "游到门口等着"},
                    {"op": "home_wait", "her": "door", "doing": "等主人", "verbatim": "游到门口等着"},
                    {"op": "home_decline", "her": "refuse", "doing": "不吃", "verbatim": "你摇摇头，尾巴甩了一下"}]
            rows += [{"op": "home_play", "doing": "吹泡泡", "verbatim": "吹泡泡"}] * 5
            self.ledger(day, rows)
        now = _ts("2026-12-18", 20)
        res = SV.observe(now)
        self.assertTrue(res.get("ok"), res)
        act = SV.active()
        self.assertEqual([it["fact"] for it in act if it["kind"] == "pick"], ["等主人"])
        # 不吃只有 3 次（<4）→ 候选，不 active
        self.assertNotIn("摇头", [it["fact"] for it in act])
        self.assertIn("摇头", [c["fact"] for c in SV.candidates()])
        allfacts = [it["fact"] for it in SV._load()["items"]]
        self.assertNotIn("吹泡泡", allfacts)  # 没带 her 的采样不算她的选择
        self.assertIn("等主人", SV.recall_lines("你平时在家爱干嘛呀？", now))
        self.assertEqual(SV.recall_lines("今天天气真好", now), "")

        # 第 4 天再拒一次 → active
        self.ledger("2026-12-19", [{"op": "home_decline", "her": "refuse", "doing": "不吃",
                                    "verbatim": "你摇摇头"}])
        now2 = _ts("2026-12-19", 20)
        SV.observe(now2)
        self.assertIn("摇头", [it["fact"] for it in SV.active() if it["kind"] == "refuse"])
        out = SV.recall_lines("你自己不要的时候会怎么样？", now2)
        self.assertIn("摇头", out)

    def test_observe_stale_retire(self):
        for day in ("2026-12-16", "2026-12-17", "2026-12-18"):
            self.ledger(day, [{"op": "home_wait", "her": "door", "doing": "等主人",
                               "verbatim": "游到门口等着"}] * 2)
        now = _ts("2026-12-18", 20)
        SV.observe(now)
        self.assertEqual(len(SV.active()), 1)
        later = now + 15 * 86400
        SV.observe(later)
        self.assertEqual(SV.active(), [])
        retired = [it for it in SV._load()["items"] if it.get("status") == "retired"]
        self.assertEqual(len(retired), 1)
        self.assertEqual(retired[0].get("retire_reason"), SV.AUTO_RETIRE)


class GrowthFlowTest(_Sandbox):
    def test_refresh_candidates_idempotent_approve_and_pick(self):
        now = _ts("2026-12-18", 20)
        for day in ("2026-12-16", "2026-12-17", "2026-12-18"):
            self.ledger(day, [{"op": "home_decline", "her": "refuse", "doing": "不吃",
                               "verbatim": "你摇摇头"}])
        self.turn("2026-12-17", "伙伴来啦", "姐姐好呀", who="伙伴")
        self.turn("2026-12-18", "一起玩", "好呀", who="伙伴")
        r1 = G.refresh(now)
        self.assertTrue(r1.get("ok"), r1)
        cands = G.candidates()
        facts = [c["fact"] for c in cands]
        self.assertIn("摇头、游开", facts)
        self.assertIn("和伙伴说话", facts)
        self.assertEqual(G.active(), [])
        self.assertEqual(G.pick_text("你最近学会什么了吗？", now), "")
        snap1 = json.dumps(cands, ensure_ascii=False, sort_keys=True)
        r2 = G.refresh(now)
        self.assertTrue(r2.get("ok"), r2)
        snap2 = json.dumps(G.candidates(), ensure_ascii=False, sort_keys=True)
        self.assertEqual(snap1, snap2)  # 幂等：不重复、hits 不膨胀
        cid = [c for c in cands if c["fact"] == "摇头、游开"][0]["id"]
        rec = G.approve(cid, "会摇头说不要了。")
        self.assertEqual(rec["status"], "active")
        got = G.pick_text("你现在学会什么了吗？", now)
        self.assertIn("会摇头说不要了", got)
        self.assertEqual(G.pick_text("今天天气好", now), "")
        self.assertIn("会摇头说不要了", G.prompt_text())
        self.assertTrue(G.retire(cid, "测试"))
        self.assertEqual(G.pick_text("你现在学会什么了吗？", now), "")
        with open(G.LOG, encoding="utf-8") as f:
            log = f.read()
        self.assertIn("propose", log)
        self.assertIn("approve", log)

    def test_new_habit_needs_previous_coverage(self):
        # 前窗只有 1 天数据 → 不产新习惯
        now = _ts("2026-12-18", 20)
        self.ledger("2026-12-11", [{"op": "home_play", "her": "hide", "doing": "藏猫猫"}])
        for day in ("2026-12-16", "2026-12-17", "2026-12-18"):
            self.ledger(day, [{"op": "home_play", "her": "hide", "doing": "藏猫猫"}] * 2)
        G.refresh(now)
        self.assertEqual(G.candidates(), [])
        # 前窗补够 3 天覆盖后 → 产候选（仍不 active）
        for day in ("2026-12-08", "2026-12-09", "2026-12-10"):
            self.ledger(day, [{"op": "home_play", "hot": 1, "doing": "游来游去"}])
        G.refresh(now)
        facts = [c["fact"] for c in G.candidates()]
        self.assertIn("藏猫猫", facts)
        self.assertEqual(G.active(), [])

    def test_growth_self_statement_from_turns(self):
        now = _ts("2026-12-18", 20)
        self.turn("2026-12-16", "今天真好啊", "我学会穿袜子了！")
        self.turn("2026-12-17", "晚安", "晚安主人")
        G.refresh(now)
        facts = [c["fact"] for c in G.candidates()]
        self.assertTrue(any("学会穿袜子" in f for f in facts), facts)
        # 被逗/被问语境里的不抽
        self.turn("2026-12-18", "哈哈小傻鱼", "我学会飞了")
        G.refresh(now)
        self.assertFalse(any("学会飞" in c["fact"] for c in G.candidates()))

    def test_change_of_mind_links_and_proposes_growth(self):
        t1 = _ts("2026-12-16", 10)
        t2, t3, t4 = t1 + 86400, t1 + 2 * 86400, t1 + 3 * 86400
        for t in (t1, t2):
            SV.notice_reply("我喜欢小黄鸭。", t, user="今天我们一起玩吧")
        self.assertIn("喜欢小黄鸭", [it["fact"] for it in SV.active()])
        for t in (t3, t4):
            SV.notice_reply("我不喜欢小黄鸭。", t, user="今天我们一起玩吧")
        items = SV._load()["items"]
        old = [it for it in items if it.get("fact") == "喜欢小黄鸭"][0]
        new = [it for it in items if it.get("fact") == "不喜欢小黄鸭"][0]
        self.assertEqual(new.get("status"), "active")
        self.assertEqual(old.get("status"), "retired")
        self.assertEqual(old.get("retire_reason"), "后来说法变了")
        self.assertEqual(old.get("superseded_by"), new.get("id"))
        self.assertIn(old.get("id"), new.get("supersedes") or [])
        r = G.refresh(t4)
        self.assertTrue(r.get("ok"), r)
        changes = [c for c in G.candidates() if c.get("kind") == "change"]
        self.assertTrue(any("以前喜欢小黄鸭" in c["fact"] and "后来不喜欢小黄鸭" in c["fact"] for c in changes), changes)
        snap = json.dumps(changes, ensure_ascii=False, sort_keys=True)
        G.refresh(t4)
        changes2 = [c for c in G.candidates() if c.get("kind") == "change"]
        self.assertEqual(snap, json.dumps(changes2, ensure_ascii=False, sort_keys=True))


class PromptAndCompatTest(_Sandbox):
    def test_system_prompt_and_growth_compat(self):
        import brain
        p0 = brain.system_prompt("现在没有压着的事。", "没有额外限制，正常说话。")
        self.assertNotIn("后来长出来的", p0)
        G.add("relationship", "朋友也会来看她。")
        p1 = brain.system_prompt("现在没有压着的事。", "没有额外限制，正常说话。")
        self.assertIn("后来长出来的", p1)
        self.assertIn("不要背出来", p1)
        self.assertIn("朋友也会来看她。", p1)
        p2 = brain.system_prompt("现在没有压着的事。", "没有额外限制，正常说话。", growth_text="")
        self.assertNotIn("后来长出来的", p2)
        p3 = brain.system_prompt("现在没有压着的事。", "没有额外限制，正常说话。", growth_text="· 测试行。")
        self.assertIn("测试行", p3)

    def test_system_prompt_includes_self_lines_via_mem(self):
        import brain
        p = brain.system_prompt("现在没有压着的事。", "没有额外限制，正常说话。",
                                memory_text="- 你自己挑的常做：等主人")
        self.assertIn("你自己挑的常做", p)
        self.assertIn("你记得", p)

    def test_rice_gate_only_real_hunger(self):
        import brain
        self.assertTrue(brain.rice_hungry(30))
        self.assertFalse(brain.rice_hungry(99))
        self.assertFalse(brain.rice_hungry(50))
        self.assertTrue(brain.rice_issue("要不姐姐喂我大白饭？", [], "好，我等着看你的大水花。", hungry=False))
        self.assertFalse(brain.rice_issue("要不姐姐喂我大白饭？", [], "来，姐姐喂你吃大白饭。", hungry=False))


class LockConcurrencyTest(_Sandbox):
    def test_lock_timeout_and_release(self):
        lk = os.path.join(self.root, "x.lock")
        with SS.FileLock(lk, 1.0):
            t0 = time.time()
            with self.assertRaises(TimeoutError):
                with SS.FileLock(lk, 0.1):
                    pass
            self.assertLess(time.time() - t0, 1.0)
        self.assertFalse(os.path.exists(lk))
        with SS.FileLock(lk, 1.0):
            pass

    def test_concurrent_notice_and_add(self):
        t = _ts("2026-12-18", 12)
        errs = []

        def worker(i):
            try:
                SV.notice_reply("我喜欢小黄鸭%d。" % i, t + i, user="今天我们一起玩吧")
                G.add("habit", "习惯%d" % i)
            except Exception as e:
                errs.append(e)

        ths = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
        for x in ths:
            x.start()
        for x in ths:
            x.join()
        self.assertEqual(errs, [])
        with open(SV.FILE, encoding="utf-8") as f:
            self.assertIsInstance(json.load(f), dict)
        with open(G.FILE, encoding="utf-8") as f:
            self.assertIsInstance(json.load(f), dict)
        self.assertEqual(len(G.active()), 4)


if __name__ == "__main__":
    unittest.main()
