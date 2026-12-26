# -*- coding: utf-8 -*-
"""P1 CPU 轻量事件判别器：只在规则拿不准时兜底，超时/低置信回退规则。"""
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import event_ai  # noqa: E402
import event_v2 as EV  # noqa: E402


class EventAITest(unittest.TestCase):
    def test_model_artifact_exists_and_loadable(self):
        self.assertTrue(os.path.isfile(event_ai.MODEL))
        self.assertTrue(os.path.isfile(event_ai.EVENT_MODEL))
        import numpy as np
        m = np.load(event_ai.MODEL)
        self.assertEqual(m["w"].ndim, 1)
        self.assertGreater(m["w"].shape[0], 100)
        em = np.load(event_ai.EVENT_MODEL)
        self.assertEqual(em["W"].ndim, 2)
        cls = {str(x) for x in em["classes"].tolist()}
        for name in ("feed", "pet", "leave", "tease", "praise", "repair", "play"):
            self.assertIn(name, cls)

    def test_missing_model_and_timeout_return_none(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(event_ai, "MODEL", os.path.join(d, "none.npz")):
                self.assertIsNone(event_ai.predict_feed("饭在碗里了"))
        with mock.patch.object(event_ai, "_embed", side_effect=TimeoutError("slow")):
            t0 = time.time()
            self.assertIsNone(event_ai.predict_feed("饭在碗里了"))
            self.assertLess(time.time() - t0, 0.2)

    def test_candidate_only_for_ambiguous_food_text(self):
        self.assertTrue(EV._ai_feed_candidate("饭在碗里了"))
        for t in ("想吃大白饭", "像大白饭一样香", "给你吃大白饭，好吗？",
                  "抱一个就给你吃大白饭", "刚才吃过了吗？", "小鲸吃白饭吗"):
            self.assertFalse(EV._ai_feed_candidate(t), t)

    def test_ai_high_confidence_can_only_fill_rule_fallback(self):
        with mock.patch.object(event_ai, "predict_feed",
                               return_value={"label": True, "score": 0.9, "ms": 1}):
            self.assertEqual(EV.classify_spoken("饭在碗里了", "主人"), ("feed", "ai"))
        with mock.patch.object(event_ai, "predict_feed",
                               return_value={"label": True, "score": 0.4, "ms": 1}):
            self.assertEqual(EV.classify_spoken("饭在碗里了", "主人"), ("message", "rule"))
        with mock.patch.object(event_ai, "predict_feed") as pred:
            self.assertEqual(EV.classify_spoken("小鲸吃白饭吗", "主人"), ("message", "rule"))
            pred.assert_not_called()

    def test_multi_event_candidate_and_fallback(self):
        self.assertTrue(EV._ai_event_candidate("好棒呀"))
        for t in ("想抱主人", "抱一下好不好", "明天陪我玩", "你好呀", "小鲸"):
            self.assertFalse(EV._ai_event_candidate(t), t)
        with mock.patch.object(event_ai, "predict_event",
                               return_value={"op": "praise", "score": 0.9, "margin": 0.6, "ms": 1}):
            self.assertEqual(EV.classify_spoken("好棒呀", "主人"), ("praise", "ai"))
        with mock.patch.object(event_ai, "predict_event",
                               return_value={"op": "praise", "score": 0.5, "margin": 0.6, "ms": 1}):
            self.assertEqual(EV.classify_spoken("好棒呀", "主人"), ("message", "rule"))
        with mock.patch.object(event_ai, "predict_event",
                               return_value={"op": "feed", "score": 0.99, "margin": 0.9, "ms": 1}):
            self.assertEqual(EV.classify_spoken("好棒呀", "主人"), ("message", "rule"))

    def test_take_food_verbs_are_not_leave(self):
        self.assertEqual(EV.classify_spoken("饭被收走啦", "主人")[0], "take_food")
        self.assertEqual(EV.classify_spoken("把饭端走了", "主人")[0], "take_food")
        self.assertEqual(EV.classify_spoken("我走了", "主人")[0], "leave")


if __name__ == "__main__":
    unittest.main()
