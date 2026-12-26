# -*- coding: utf-8 -*-
"""CPU 常驻的轻量事件判别器：只用现有 bge 向量服务 + 逻辑回归，不占显存。

- 只在规则拿不准时被 event_v2 调用；超时/异常直接返回 None，由规则兜底；
- 两个模型：feed_classifier.npz（喂饭二分类，高召回兜底）与 event_classifier.npz（多事件 op，高置信兜底）；
- 模型由 scripts/train_feed_classifier.py / train_event_classifier.py 生成，均为 bge 向量 + 逻辑回归。
"""
import json
import math
import os
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
EMBED_URL = "http://127.0.0.1:8793/embed"
MODEL = os.path.join(HERE, "persona", "feed_classifier.npz")
EVENT_MODEL = os.path.join(HERE, "persona", "event_classifier.npz")
LOG = os.path.join(HERE, "ping", "event-ai.jsonl")


def _log(row):
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _embed(text, timeout):
    body = json.dumps({"texts": [str(text or "")[:200]]}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(EMBED_URL, data=body, method="POST")
    req.add_header("Content-Type", "application/json; charset=utf-8")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as r:
        data = json.loads(r.read().decode("utf-8"))
    vecs = data.get("vectors") or []
    return vecs[0] if vecs else None


def predict_feed(text, timeout=0.25):
    """返回 {'label': bool, 'score': float, 'ms': int}；不可用/超时返回 None。"""
    t0 = time.time()
    try:
        if not os.path.isfile(MODEL):
            return None
        import numpy as np
        m = np.load(MODEL)
        w = np.asarray(m["w"], dtype=np.float32)
        b = float(m["b"].ravel()[0]) if m["b"].size else 0.0
        vec = _embed(text, timeout)
        if not vec:
            return None
        v = np.asarray(vec, dtype=np.float32)
        if v.shape != w.shape:
            return None
        z = float(np.dot(v, w) + b)
        z = max(-50.0, min(50.0, z))
        score = 1.0 / (1.0 + math.exp(-z))
        out = {"label": score >= 0.5, "score": round(score, 3),
               "ms": int((time.time() - t0) * 1000)}
        _log(dict(out, at=time.time(), text=str(text or "")[:60]))
        return out
    except Exception as e:
        _log({"at": time.time(), "ok": False, "err": str(e)[:80],
              "ms": int((time.time() - t0) * 1000)})
        return None


def predict_event(text, timeout=0.25):
    """多事件 op 分类（feed/pet/leave/tease/praise/repair/play/take_food/rice_out/message）；失败返回 None。"""
    t0 = time.time()
    try:
        if not os.path.isfile(EVENT_MODEL):
            return None
        import numpy as np
        m = np.load(EVENT_MODEL)
        W = np.asarray(m["W"], dtype=np.float32)
        b = np.asarray(m["b"], dtype=np.float32)
        classes = []
        for x in m["classes"].tolist():
            classes.append(x.decode("utf-8") if isinstance(x, bytes) else str(x))
        vec = _embed(text, timeout)
        if not vec:
            return None
        v = np.asarray(vec, dtype=np.float32)
        if v.shape[0] != W.shape[1]:
            return None
        z = W.dot(v) + b
        z = np.clip(z, -50.0, 50.0)
        p = np.exp(z - z.max())
        p = p / p.sum()
        order = np.argsort(-p)
        top, second = int(order[0]), int(order[1]) if len(order) > 1 else int(order[0])
        out = {"op": classes[top], "score": round(float(p[top]), 3),
               "second": classes[second], "margin": round(float(p[top] - p[second]), 3),
               "ms": int((time.time() - t0) * 1000)}
        _log(dict(out, at=time.time(), text=str(text or "")[:60]))
        return out
    except Exception as e:
        _log({"at": time.time(), "ok": False, "err": str(e)[:80],
              "ms": int((time.time() - t0) * 1000)})
        return None
