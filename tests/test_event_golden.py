# -*- coding: utf-8 -*-
"""四合一事件 golden set：喂饭只认“真喂”，比喻/条件/愿望/问句不加饱腹。"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import brain  # noqa: E402
import event_v2 as EV  # noqa: E402


ACTUAL_FEED = [
    "来，吃饭，这几天你做了什么呀",
    "来，给你吃大白饭，小鲸这几天过得怎么样呀",
    "来吃饭吧小鲸，这几天主人有点事，现在回来了",
    "好，姐姐喂你吃大白饭。",
    "来，姐姐喂你吃大白饭。",
    "给你大白饭",
    "给你白饭吃",
    "给你饭饭",
    "吃饭啦",
    "开饭",
    "喂你好多好多大白饭",
    "吃大白饭！",
    "来，赶紧吃饭",
    "再给你盛半碗，就半碗。",
    "给你端一碗来",
    "给你吃",
    "（喂饭）",
]

NOT_FEED = [
    "小馋鲸，抱一个就给你吃大白饭",
    "抱一下我就给你大白饭",
    "如果你乖就给你吃大白饭",
    "先抱抱再给你大白饭",
    "明天给你大白饭",
    "那就晚点吃吧",
    "晚点再吃吧",
    "过一会儿吃",
    "稍后再喂你",
    "给你吃大白饭，好吗？",
    "给你大白饭，要不要？",
    "还想吃东西啊",
    "想吃东西啊",
    "想吃大白饭",
    "小鲸想吃大白饭",
    "小鲸爱吃大白饭",
    "小鲸喜欢大白饭",
    "像大白饭呀。那一定亮晶晶的。",
    "亮晶晶的像大白饭",
    "像大白饭一样香",
    "小鲸吃白饭吗",
    "要不要再吃点",
    "再吃点？",
    "小鲸想不想吃白饭呀",
    "你要不要吃饭",
    "吃饭，好吗？",
    "吃掉小鲸😊！",
    "我要吃掉你",
    "吃亏了",
    "走运",
]


class EventGoldenTest(unittest.TestCase):
    def test_actual_feed_golden(self):
        for text in ACTUAL_FEED:
            with self.subTest(text=text):
                self.assertEqual(brain.infer_op(text, "主人"), "feed")

    def test_non_feed_golden(self):
        for text in NOT_FEED:
            with self.subTest(text=text):
                self.assertNotEqual(brain.infer_op(text, "主人"), "feed")

    def test_status_axis(self):
        cases = {
            "来，吃饭，这几天你做了什么呀": ("feed", "actual_action"),
            "小馋鲸，抱一个就给你吃大白饭": ("message", "conditional"),
            "那就晚点吃吧": ("message", "conditional"),
            "像大白饭呀。那一定亮晶晶的。": ("message", "simile"),
            "还想吃东西啊": ("message", "desire"),
            "小鲸吃白饭吗": ("message", "question"),
        }
        for text, (op, st) in cases.items():
            got = EV.classify(text, speaker="主人")
            self.assertEqual((got["main"], got["status"]), (op, st), text)

    def test_settle_ops_blocks_non_actual_feed(self):
        op, ops, st = brain.settle_ops("feed", [], "抱一个就给你吃大白饭", "主人")
        self.assertEqual(op, "message")
        self.assertNotIn("feed", ops)
        self.assertEqual(st, "conditional")
        op, ops, st = brain.settle_ops("feed", [], "像大白饭呀", "主人")
        self.assertNotIn("feed", ops)
        self.assertEqual(st, "simile")
        op, ops, st = brain.settle_ops("feed", [], "还想吃东西啊", "主人")
        self.assertNotIn("feed", ops)
        self.assertEqual(st, "desire")
        op, ops, st = brain.settle_ops("feed", [], "来，吃饭，这几天你做了什么呀", "主人")
        self.assertEqual(op, "feed")
        self.assertIn("feed", ops)
        self.assertEqual(st, "actual_action")
        self.assertIn("feed", brain.settle_ops("message", ["feed"], "（喂饭）", "主人")[1])


if __name__ == "__main__":
    unittest.main()
