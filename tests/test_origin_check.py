# -*- coding: utf-8 -*-
"""家页面写接口的同源校验：手机公网 https（Host 不带端口）也要认。"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import chat_server as CS


class OriginCheckTest(unittest.TestCase):
    def test_https_public_host_without_port(self):
        f = CS.Handler._origin_matches_host
        # 手机通过 https://zhaozhao-whale.top 打开 /home：Origin 带 https，Host 不带端口
        self.assertTrue(f("https://zhaozhao-whale.top", "zhaozhao-whale.top"))
        self.assertTrue(f("https://zhaozhao-whale.top", "zhaozhao-whale.top:443"))
        self.assertFalse(f("https://zhaozhao-whale.top", "zhaozhao-whale.top:8899"))  # 端口对不上还是不认

    def test_http_cases(self):
        f = CS.Handler._origin_matches_host
        self.assertTrue(f("http://127.0.0.1:8799", "127.0.0.1:8799"))
        self.assertTrue(f("http://zhaozhao-whale.top", "zhaozhao-whale.top"))
        self.assertFalse(f("http://127.0.0.1:8799", "127.0.0.1:8791"))
        self.assertFalse(f("https://evil.example", "zhaozhao-whale.top"))
        self.assertFalse(f("https://zhaozhao-whale.top", "zhaozhao-whale.top.evil.com"))
        self.assertFalse(f("", "zhaozhao-whale.top"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
