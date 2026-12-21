# -*- coding: utf-8 -*-
"""小鲸的「醒着时段」：一段只属于她自己的连续时间（主动响应 + 草稿纸）。

做法（2026-12-19 实验，参考「AI 变成人」第九/十一期的原理）：
- 开一段有时限的「醒着」：循环把模型的想法写进一张草稿纸文件里；
  只要她没在「最终输出」那行写字，循环就继续；写了字，或时间到，这轮结束。
- 期间她自己决定：写草稿 / 翻记忆 / 想在家里做点什么 / 想对主人说句话 / 收尾。
- 全部新增，不改她现有任何代码和状态：运行目录 home/awake/，删掉本文件与这个目录即完全回退。
- 模型调用走 18080 本地 4B，priority=2（后台档）：主人聊天（0）照旧优先；
  主人正在说话的 300 秒内不调用模型，让给她和主人。
- 开关：命令行 python awake.py --minutes 5 [--dry] [--no-send]；禁用：在 home/awake/ 放一个 disabled 文件。
- 全天模式（--day）：常驻；醒着的时候每隔 12～20 分钟让她醒一小段（2.5 分钟、最多 4 步），
  她睡着就停、醒了接着来；每小时/每天有输出量预算（budget.json），超了就歇着。
"""
import json
import os
import random
import re
import sys
import time
import uuid

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import brain              # noqa: E402
import home_world as HW   # noqa: E402
import intent as IT       # noqa: E402
import life_tick as LT    # noqa: E402
import memory as M        # noqa: E402

AWAKE_DIR = os.path.join(HW.HOME_DIR, "awake")
SESS_DIR = os.path.join(AWAKE_DIR, "sessions")
LOG = os.path.join(AWAKE_DIR, "awake.log")
LATEST = os.path.join(AWAKE_DIR, "latest.json")
ACTIVE = os.path.join(AWAKE_DIR, "active.json")
LOCKFILE = os.path.join(AWAKE_DIR, "run.lock")
LIFE_FILE = os.path.join(HW.PING, "life.json")
DISABLED = os.path.join(AWAKE_DIR, "disabled")
BUDGET = os.path.join(AWAKE_DIR, "budget.json")
DAY = os.path.join(AWAKE_DIR, "day.json")
GEAR_FILE = os.path.join(AWAKE_DIR, "gear.json")
MODEL_OFF = os.path.join(ROOT, "session", "model-off")
TURNS_FILE = os.path.join(ROOT, "memory", "turns.jsonl")
AUTOSTART_NAME = "XiaoyuAwakeDay"

DEFAULT_MINUTES = 5.0
MAX_MINUTES = 10.0
STEP_TIMEOUT = 35
STEP_MAX_TOKENS = 100
TRIM_MAX_TOKENS = 180
PRIORITY = 2                      # 后台档：聊天 0 > 默认 1 > 她自想/节拍 2/3
MAX_STEPS = 60
MAX_SAY = 4
DRAFT_MAX_LINES = 10
DRAFT_MAX_CHARS = 420
PAUSE_IF_HUMAN_SEC = 300


def should_pause_for_human(now, last_human, pause=None):
    """主人刚说过话的一段时间里不主动起新的一段。"""
    gap = float(now or 0) - float(last_human or 0)
    return 0 <= gap < (PAUSE_IF_HUMAN_SEC if pause is None else pause)
MODEL_RETRY_WAIT = 2.0

# 档位：0 关掉 → … → 7 一直醒。每档的“间隔 / 每次多久 / 最多几步 / 输出量预算”。
# 预算按模型调用次数 & 回复字数记账（跨重启累计在 budget.json）；say = 主动找主人每天最多几句。
DAY_FIRST_DELAY = 20              # 启动后多久跑第一段
DAY_TICK = 15                     # 醒着时多久看一次时钟
DAY_IDLE_TICK = 20                # 睡着/停用时多久看一次
DEFAULT_GEAR = 3
SAY_MIN_GAP_SEC = 15 * 60         # 不管哪档：两次主动找主人至少隔这么久（含 life_tick 自己发的）
GEARS = [
    {"n": 0, "name": "关掉", "gap": None, "minutes": 0, "steps": 0, "day_calls": 0, "hour_calls": 0, "day_chars": 0, "day_say": 0},
    {"n": 1, "name": "迷糊", "gap": (90 * 60, 120 * 60), "minutes": 2.0, "steps": 2, "day_calls": 12, "hour_calls": 2, "day_chars": 1500, "day_say": 2},
    {"n": 2, "name": "偶尔醒", "gap": (60 * 60, 90 * 60), "minutes": 2.0, "steps": 3, "day_calls": 20, "hour_calls": 3, "day_chars": 2500, "day_say": 3},
    {"n": 3, "name": "平常", "gap": (35 * 60, 55 * 60), "minutes": 2.5, "steps": 3, "day_calls": 30, "hour_calls": 4, "day_chars": 3500, "day_say": 4},
    {"n": 4, "name": "常醒", "gap": (20 * 60, 35 * 60), "minutes": 2.5, "steps": 4, "day_calls": 45, "hour_calls": 6, "day_chars": 5000, "day_say": 5},
    {"n": 5, "name": "很醒", "gap": (12 * 60, 20 * 60), "minutes": 2.5, "steps": 4, "day_calls": 60, "hour_calls": 8, "day_chars": 6000, "day_say": 7},
    {"n": 6, "name": "几乎一直醒", "gap": (6 * 60, 10 * 60), "minutes": 3.0, "steps": 5, "day_calls": 90, "hour_calls": 12, "day_chars": 9000, "day_say": 9},
    {"n": 7, "name": "一直醒", "gap": (2 * 60, 4 * 60), "minutes": 3.0, "steps": 6, "day_calls": 150, "hour_calls": 20, "day_chars": 15000, "day_say": 12},
]
GEAR_BY_N = {g["n"]: g for g in GEARS}

MSG_SENDERS = {"me": "主人"}


def get_gear():
    d = HW.read_json(GEAR_FILE, {})
    try:
        n = int((d or {}).get("gear", DEFAULT_GEAR))
    except Exception:
        n = DEFAULT_GEAR
    return n if n in GEAR_BY_N else DEFAULT_GEAR


def set_gear(n):
    n = int(n)
    if n not in GEAR_BY_N:
        raise ValueError("档位只能是 0～%d" % (len(GEARS) - 1))
    HW.write_json(GEAR_FILE, {"gear": n, "at": time.time()})
    return GEAR_BY_N[n]


def gear_cfg(n=None):
    g = GEAR_BY_N[n if n is not None else get_gear()]
    # 档位 0（关掉）下手动跑单段时，预算沿用最高档，不至于卡死手动测试
    return g if g["n"] != 0 else GEAR_BY_N[max(GEAR_BY_N)]

DO_OPTIONS = (
    ("bubble", "吹泡泡"), ("blocks", "叠积木"), ("draw", "画画"), ("hide", "藏猫猫"),
    ("window", "看窗外"), ("door", "等主人"), ("basket", "打盹"), ("swim", "游来游去"),
    ("ball", "顶小球"), ("sing", "哼歌"), ("count", "数收藏"), ("stay", "不动"),
)
DO_KEYS = set(a["key"] for a in HW.ACTIVITIES) | {"stay", "want_master", "show", "invite"}

AWAKE_RULES = (
    "【醒着的这段时间】\n"
    "现在有一段只属于你自己的醒着时间：没有人叫你，也没有谁在问你话，"
    "想什么、做什么，都由你自己定。时间到了，或者你说想收尾了，这段就结束。\n"
    "你面前有一张草稿纸。想到什么就直接写，会记在纸上。纸上还可以这样写（想用就用，不想用就随便写）：\n"
    "- 「翻记忆：想问的事」——去翻翻以前的事。\n"
    "- 「想做：选项」——待会儿在家里做点什么（选项：%s）。\n"
    "- 「想对主人说：话」——对着主人说的，会发到说话区，主人能收到。想跟主人说话就用这一行。\n"
    "- 「最终输出：…」——这段就到这儿；这句只留在你自己纸上，不会发给主人（想让主人看到，就另写一行「想对主人说：…」）。\n"
    "像你自己在心里想事情那样写就行。\n"
    "草稿里只写眼前真的知道的事：没在【翻记忆】里看到的事，别编“昨天/上次/以前”发生过什么；想不起来就写不知道或写眼前。"
) % "｜".join("%s%s" % (k, n) for k, n in DO_OPTIONS)

_MARK_RE = re.compile(
    r"^[\s\-\*•·>「」『』«»“”\"']*(最终输出|最終輸出|翻记忆|查记忆|想问(?:问)?|想做|去做|"
    r"[想]?对\s*[^\s:：]{1,8}\s*说)[\s\*」』»”\"']*[:：]\s*(.*)$"
)


def _mark_kind(tag):
    """标记词 → 动作；「想对主人说」小模型常写成 主机/主任，凡是「对…说」都当对主人说。"""
    if tag in ("最终输出", "最終輸出"):
        return "final"
    if tag in ("翻记忆", "查记忆") or tag.startswith("想问"):
        return "recall"
    if tag in ("想做", "去做"):
        return "do"
    return "say" if tag.endswith("说") else None


_BULLET_RE = re.compile(r"^[\s\-\*•·>]+")


def log(msg):
    try:
        os.makedirs(AWAKE_DIR, exist_ok=True)
        with open(LOG, "a", encoding="utf-8", newline="\n") as f:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


# ---------- 输出量预算（按小时 / 按天） ----------
def _budget_load(now):
    d = HW.read_json(BUDGET, {})
    day = time.strftime("%Y-%m-%d", time.localtime(now))
    if not isinstance(d, dict) or d.get("day") != day:
        d = {"day": day, "calls": 0, "chars": 0, "says": 0, "sessions": 0, "hours": {}}
    if not isinstance(d.get("hours"), dict):
        d["hours"] = {}
    return d


def _budget_save(b):
    try:
        HW.write_json(BUDGET, b)
    except Exception as e:
        log("budget save fail: %s" % e)


def budget_block(now, cfg=None):
    """超预算就返回原因（daily_calls/daily_chars/hourly_calls），没超返回空串。"""
    cfg = cfg or gear_cfg()
    b = _budget_load(now)
    hk = time.strftime("%Y-%m-%dT%H", time.localtime(now))
    h = b["hours"].get(hk) or {}
    if int(b.get("calls", 0)) >= int(cfg["day_calls"]):
        return "daily_calls"
    if int(b.get("chars", 0)) >= int(cfg["day_chars"]):
        return "daily_chars"
    if int(h.get("calls", 0)) >= int(cfg["hour_calls"]):
        return "hourly_calls"
    return ""


def _budget_add_call(now, chars):
    b = _budget_load(now)
    b["calls"] = int(b.get("calls", 0)) + 1
    b["chars"] = int(b.get("chars", 0)) + int(chars)
    hk = time.strftime("%Y-%m-%dT%H", time.localtime(now))
    h = b["hours"].setdefault(hk, {"calls": 0, "chars": 0})
    h["calls"] = int(h.get("calls", 0)) + 1
    h["chars"] = int(h.get("chars", 0)) + int(chars)
    old = time.strftime("%Y-%m-%dT%H", time.localtime(now - 48 * 3600))
    for k in list(b["hours"].keys()):
        if k < old:
            b["hours"].pop(k, None)
    _budget_save(b)


def _budget_add_session(now):
    b = _budget_load(now)
    b["sessions"] = int(b.get("sessions", 0)) + 1
    _budget_save(b)


def _clean_out(text, limit=80):
    """出嘴/入草稿前统一清洗：去 HTML/外文/繁转简/引号/括号/多余句子；至少 2 个汉字才留。"""
    s = str(text or "").strip()
    s = re.sub(r"<[^>]{0,200}>", "", s)
    s = re.sub(r"&(?:lt|gt|amp|nbsp|quot|#\d+);", "", s)
    s = re.sub(r"[<>《》]", "", s)
    s = re.sub(r"[“”\"「」『』]", "", s)
    try:
        s = brain.polish(s)
    except Exception:
        pass
    s = re.sub(r"[“”\"「」『』]", "", s).strip()
    if len(re.findall(r"[\u4e00-\u9fff]", s)) < 2:
        return ""
    return s[:limit]


def _clean_note(text):
    s = _BULLET_RE.sub("", str(text or "")).strip()
    s = _clean_out(s, 120)
    if _bad_meta_final(s):
        return ""
    return s


_META_FINAL_RE = re.compile(r"已写入|准备结束|这段醒时|最终输出|想对.{1,8}说\s*[>：:]")


def _bad_meta_final(text):
    return bool(_META_FINAL_RE.search(text or ""))



def parse_reply(raw):
    """把她这一步的回复拆成动作：notes 收到草稿，其余按标记行算。"""
    items = []
    for line in str(raw or "").splitlines():
        s = line.strip()
        if not s:
            continue
        # 小模型会写“（翻记忆）想问：…”：先把括号标记归成标记行
        s = re.sub(r"^[（(]\s*(翻记忆|查记忆)\s*[）)]\s*(想问(?:问)?\s*[:：])?", r"\1：", s)
        s = re.sub(r"^[（(]\s*(最终输出|最終輸出|想做|去做)\s*[）)]\s*", r"\1：", s)
        m = _MARK_RE.match(s)
        if m:
            kind = _mark_kind(m.group(1))
            val = m.group(2).strip().strip("“”\"「」『』«»<>《》")
            if kind == "recall":
                val = _clean_out(val, 120)
                if not val:
                    continue  # 空查询不搜也不留纸面
            if kind == "final" and not val:
                continue  # 空着的「最终输出：」不算收尾
            items.append((kind, val))
            continue
        note = _clean_note(s)
        if note:
            items.append(("note", note))
    return items


def _system_prompt():
    return IT._persona_system() + "\n\n" + AWAKE_RULES


def _model(prompt, system=None, max_tokens=STEP_MAX_TOKENS, timeout=STEP_TIMEOUT,
           temperature=0.8, priority=PRIORITY):
    """调一次本地 4B；失败返回空串（不抛）。"""
    msgs = [{"role": "system", "content": system or _system_prompt()},
            {"role": "user", "content": prompt}]
    try:
        out = brain.call_model(msgs, max_tokens=max_tokens, temperature=temperature,
                               timeout=timeout, attempts=1, priority=priority)
        return (out or "").strip()
    except Exception as e:
        log("model fail: %s" % e)
        return ""


def _state_block(ctx, st, now):
    try:
        return IT._state_block(ctx, st, now)
    except Exception:
        return "- 现在：%s" % time.strftime("%H:%M", time.localtime(now))


def build_step_prompt(sess, ctx, st, now):
    left = max(0.0, (sess["ends_at"] - now) / 60.0)
    draft = "\n".join("- " + x for x in sess["draft"][-DRAFT_MAX_LINES:]) or "（还没有，空白）"
    blocks = [
        "（这段醒着的时间还剩 %.1f 分钟。）" % left,
        "",
        "【此刻真实的你】",
        _state_block(ctx, st, now),
        "",
        "【草稿纸】",
        "（你刚才写下的）",
        draft,
    ]
    rec = sess["recalled"][-3:]
    if rec:
        blocks += ["", "（你想起的）"] + ["- " + x for x in rec]
    nm = sess.get("new_messages") or []
    if nm:
        blocks += ["", "【你醒着这会儿，房间里新来的消息】"]
        blocks += ["- %s：%s" % (x.get("from"), str(x.get("text") or "").replace("\n", " ")) for x in nm[-4:]]
        blocks += ["（看到了就行；想在纸上提一句，或想对主人说点什么，都随你。）"]
    return "\n".join(blocks)


def _iter_room_messages():
    """读她自己聊天记录（memory/turns.jsonl）里主人说过的话（只读；文件不在就当没有）。"""
    path = TURNS_FILE
    idx = 0
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    m = json.loads(line)
                except Exception:
                    continue
                if not isinstance(m, dict):
                    continue
                idx += 1
                yield {"seq": idx, "at": m.get("at"), "senderId": "me",
                       "text": str(m.get("user") or "").strip()}
    except Exception:
        return


def _msg_max_seq():
    mx = 0
    for m in _iter_room_messages():
        mx = max(mx, int(m.get("seq") or 0))
    return mx


def _read_new_messages(sess):
    """醒着这会儿新来的话（主人刚在聊天里说的）：读进来，下一步的 prompt 里给她看。"""
    fresh = []
    for m in _iter_room_messages():
        seq = int(m.get("seq") or 0)
        if seq <= int(sess.get("seen_seq") or 0):
            continue
        sess["seen_seq"] = seq
        txt = str(m.get("text") or "").strip()
        if not txt:
            continue
        fresh.append({"seq": seq, "from": "主人", "text": txt[:200], "at": m.get("at")})
    if fresh:
        sess.setdefault("new_messages", []).extend(fresh)
        sess["new_messages"] = sess["new_messages"][-6:]
    return fresh


def _search_memory(q):
    try:
        q = _clean_out(q, 120) or q
        out = M.recall(q) or ""
        return [ln.lstrip("- ").strip() for ln in out.splitlines() if ln.strip()][:3]
    except Exception as e:
        log("recall fail: %s" % e)
        return []


def _send_her_say(text, sess, dry, no_send, now=None):
    now = time.time() if now is None else now
    text = _clean_out(text, 80)
    if not text:
        return {"ok": False, "why": "empty"}
    if _bad_meta_final(text):
        return {"ok": False, "why": "meta", "text": text}
    try:
        if brain.check_reply(text, "", "主人"):
            return {"ok": False, "why": "gate", "text": text}
    except Exception:
        pass
    try:
        if LT.too_similar(text, LT.last_self_texts(3)):
            return {"ok": False, "why": "similar", "text": text}
    except Exception:
        pass
    if sess["counts"]["say"] >= MAX_SAY:
        return {"ok": False, "why": "cap", "text": text}
    cfg = gear_cfg()
    if int(_budget_load(now).get("says", 0)) >= int(cfg["day_say"]):
        return {"ok": False, "why": "day_say_cap", "text": text}
    try:
        rows = LT.self_rows()
        last_at = float(rows[-1].get("at") or 0) if rows else 0.0
    except Exception:
        last_at = 0.0
    if last_at and now - last_at < SAY_MIN_GAP_SEC:
        return {"ok": False, "why": "too_soon", "text": text}
    if dry:
        return {"ok": False, "why": "dry", "would_send": text}
    if no_send:
        return {"ok": False, "why": "no_send", "would_send": text}
    try:
        LT.record_self(text)
        sess["counts"]["say"] += 1
        _bump_life_self(now)
        b = _budget_load(now)
        b["says"] = int(b.get("says", 0)) + 1
        _budget_save(b)
        return {"ok": True, "text": text}
    except Exception as e:
        return {"ok": False, "why": "error: %s" % e, "text": text}


def _bump_life_self(now):
    """让生活节拍也知道刚才主动发过一句：同一套 90 分钟间隔 / 每天 4 条的闸。
    独有临时文件 + 乐观校验重试：life_tick 若恰好同时写盘，不把它的改动盖回去。"""
    p = LIFE_FILE
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
    except Exception:
        pass
    for _ in range(3):
        try:
            try:
                with open(p, encoding="utf-8") as f:
                    raw = f.read()
            except OSError:
                raw = ""
            st = json.loads(raw) if raw.strip() else {}
            if not isinstance(st, dict):
                st = {}
            st["last_self_at"] = max(float(st.get("last_self_at") or 0), float(now))
            st["self_count"] = int(st.get("self_count") or 0) + 1
            tmp = p + ".awake.%d.tmp" % os.getpid()
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                json.dump(st, f, ensure_ascii=False, indent=1)
                f.flush()
                os.fsync(f.fileno())
            try:
                with open(p, encoding="utf-8") as f:
                    raw2 = f.read()
            except OSError:
                raw2 = ""
            if raw2 != raw:  # 这期间 life_tick 写过了：重来一轮
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                continue
            os.replace(tmp, p)
            return
        except Exception as e:
            log("bump life fail: %s" % e)
            return


def _write_intent(do, sid, now, dry, n=0):
    if do not in DO_KEYS:
        return {"ok": False, "why": "bad_key", "do": do}
    if dry:
        return {"ok": True, "dry": True, "do": do}
    try:
        os.makedirs(HW.INBOX, exist_ok=True)
        rec = {"kind": "intent", "do": do, "line": "", "say": "",
               "id": "awake-%s-%d-%d" % (sid, int(now * 1000), int(n)), "at": now}
        HW.write_json(os.path.join(HW.INBOX, rec["id"] + ".json"), rec)
        return {"ok": True, "do": do}
    except Exception as e:
        return {"ok": False, "why": str(e), "do": do}


def _trim_draft(sess, now, dry=False):
    if not dry and budget_block(now):
        return False
    draft = "\n".join("- " + x for x in sess["draft"])
    prompt = ("【修剪草稿纸】\n这是你刚才在草稿纸上写的字：\n%s\n\n"
              "把多余的擦掉，只留下你还想留的。只写擦完的草稿，一条一行，三到六条短句，不要写别的。" % draft)
    raw = _model(prompt, _system_prompt(), max_tokens=TRIM_MAX_TOKENS, timeout=40, temperature=0.7)
    if not raw:
        return False
    if not dry:
        _budget_add_call(now, len(raw))
    lines = []
    for ln in raw.splitlines():
        s = ln.strip()
        if not s or _MARK_RE.match(s):
            continue
        s = _clean_note(s)
        if s:
            lines.append(s[:80])
    lines = lines[:DRAFT_MAX_LINES]
    if not lines:
        return False
    sess["draft"] = lines
    sess["counts"]["trim"] += 1
    sess["steps"].append({"kind": "trim", "at": now, "reply": raw[:300], "lines": len(lines)})
    return True


def _save_session(sess):
    try:
        os.makedirs(SESS_DIR, exist_ok=True)
        HW.write_json(os.path.join(SESS_DIR, "sess-%s.json" % sess["id"]), sess)
        HW.write_json(LATEST, {
            "id": sess["id"], "state": sess["state"], "started_at": sess["started_at"],
            "ended_at": sess.get("ended_at"), "end_reason": sess.get("end_reason"),
            "steps": len([x for x in sess["steps"] if x.get("kind") == "call"]),
            "counts": sess["counts"], "final_output": sess.get("final_output"),
            "paper": os.path.join(SESS_DIR, "paper-%s.md" % sess["id"]),
            "session": os.path.join(SESS_DIR, "sess-%s.json" % sess["id"]),
        })
    except Exception as e:
        log("save fail: %s" % e)


def _write_paper(sess):
    try:
        os.makedirs(SESS_DIR, exist_ok=True)
        lines = [
            "# 醒着的草稿纸 · %s · %.1f 分钟%s" % (
                time.strftime("%Y-%m-%d %H:%M", time.localtime(sess["started_at"])),
                sess["minutes"], "（演练，不发）" if (sess["dry"] or sess["no_send"]) else ""),
            "",
            "## 初稿",
        ]
        lines += ["- " + x for x in sess["draft"]] or ["（空）"]
        if sess["recalled"]:
            lines += ["", "## 想起的"] + ["- " + x for x in sess["recalled"][-6:]]
        lines += ["", "## 最终输出", sess["final_output"] or "（还没写）"]
        acts = [x for x in sess["steps"] if x.get("actions")]
        if acts:
            lines += ["", "## 这一段里她做的"]
            for st in acts:
                for nm, r in (st.get("actions") or {}).items():
                    lines.append("- %s：%s" % (nm, json.dumps(r, ensure_ascii=False)))
        with open(os.path.join(SESS_DIR, "paper-%s.md" % sess["id"]), "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(lines) + "\n")
    except Exception as e:
        log("paper fail: %s" % e)


def _pid_is_awake(pid):
    if not pid:
        return False
    try:
        import psutil
        p = psutil.Process(int(pid))
        return "awake.py" in " ".join(p.cmdline() or [])
    except Exception:
        return False


def _active_pid():
    try:
        d = HW.read_json(ACTIVE, {})
        pid = d.get("pid")
        return pid if _pid_is_awake(pid) else None
    except Exception:
        return None


def _write_active(sess):
    try:
        os.makedirs(AWAKE_DIR, exist_ok=True)
        HW.write_json(ACTIVE, {"pid": os.getpid(), "id": sess["id"],
                               "started_at": sess["started_at"], "ends_at": sess["ends_at"]})
    except Exception:
        pass


def _clear_active():
    try:
        d = HW.read_json(ACTIVE, {})
        if d.get("pid") == os.getpid():
            os.remove(ACTIVE)
    except Exception:
        pass


def _acquire_lock():
    """原子抢 run.lock（O_EXCL 建文件）：同一时刻只允许一段醒着时段。"""
    try:
        os.makedirs(AWAKE_DIR, exist_ok=True)
    except Exception:
        return False
    for _ in range(2):
        try:
            fd = os.open(LOCKFILE, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, str(os.getpid()).encode("ascii"))
            finally:
                os.close(fd)
            return True
        except FileExistsError:
            try:
                with open(LOCKFILE, encoding="utf-8") as f:
                    raw = f.read().strip()
                holder = int(raw or 0)
            except Exception:
                return False  # 读不清（可能对方刚建、还没写 pid）：先当被占着
            if not holder:
                return False
            if _pid_is_awake(holder):
                return False
            try:
                with open(LOCKFILE, encoding="utf-8") as f:
                    if f.read().strip() != raw:
                        return False  # 读的这会儿锁已经换了主人
                stale = LOCKFILE + ".stale.%d" % os.getpid()
                os.rename(LOCKFILE, stale)  # 只有一个进程能 rename 成功
                try:
                    os.remove(stale)
                except OSError:
                    pass
            except OSError:
                return False
        except Exception:
            return False
    return False


def _release_lock():
    try:
        with open(LOCKFILE, encoding="utf-8") as f:
            holder = int(f.read().strip() or 0)
    except Exception:
        return  # 读不清就不动它，别误删别人的
    if holder != os.getpid():
        return
    try:
        os.remove(LOCKFILE)
    except Exception:
        pass


def run_session(minutes=None, dry=False, no_send=False, clock=None, sleeper=None, quiet=False,
                max_steps=None, source="manual"):
    clock = clock or time.time
    sleeper = sleeper or time.sleep
    minutes = DEFAULT_MINUTES if minutes is None else float(minutes)
    minutes = max(0.2, min(MAX_MINUTES, minutes))
    step_cap = max(1, int(max_steps)) if max_steps else MAX_STEPS
    if os.path.exists(DISABLED):
        return {"state": "refused", "reason": "disabled"}
    if not dry and not HW.enabled():
        return {"state": "refused", "reason": "home_disabled"}
    if _active_pid() or not _acquire_lock():
        return {"state": "busy", "reason": "already_running"}
    try:
        start = clock()
        end = start + minutes * 60.0
        sid = time.strftime("%Y%m%d-%H%M%S", time.localtime(start)) + "-" + uuid.uuid4().hex[:4]
        sess = {
            "id": sid, "started_at": start, "ends_at": end, "minutes": minutes, "source": source,
            "dry": bool(dry), "no_send": bool(no_send), "state": "running",
            "end_reason": None, "final_output": None, "draft": [], "recalled": [],
            "new_messages": [], "seen_seq": _msg_max_seq(),
            "counts": {"recall": 0, "say": 0, "do": 0, "trim": 0}, "steps": [],
        }
        try:
            os.makedirs(SESS_DIR, exist_ok=True)
        except Exception as e:
            log("mkdir sessions fail: %s" % e)
        _write_active(sess)
        _save_session(sess)
        _write_paper(sess)
        if not dry:
            _budget_add_session(start)
        log("醒着时段开始 id=%s %.1f 分钟%s%s%s" % (
            sid, minutes, "（演练）" if dry else "", "（不发）" if no_send else "",
            "（全天模式）" if source == "day" else ""))
    except Exception as e:
        log("session init fail: %r" % e)
        _clear_active()
        _release_lock()
        return {"state": "error", "reason": str(e)}

    last_norm, dup, fails, paused = None, 0, 0, False
    last_do = None
    act_seq = 0
    end_reason = "time_up"
    try:
        while True:
            now = clock()
            if now >= end:
                end_reason = "time_up"
                break
            if os.path.exists(DISABLED) or os.path.exists(MODEL_OFF) or (not dry and not HW.enabled()):
                end_reason = "disabled"
                break
            if source == "day" and get_gear() == 0:
                end_reason = "gear_off"
                break
            ctx = HW.read_context(now)
            st = HW.load_state(now)
            if ctx.get("asleep"):
                end_reason = "asleep"
                break
            if should_pause_for_human(now, ctx.get("last_human")):
                if not paused:
                    paused = True
                    sess["steps"].append({"kind": "pause", "at": now})
                    _save_session(sess)
                    log("主人在说话，先让给她")
                sleeper(min(3.0, max(0.0, end - now)))
                continue
            paused = False
            blk = budget_block(now) if not dry else ""
            if blk:
                end_reason = "budget:%s" % blk
                _save_session(sess)
                break
            try:
                _read_new_messages(sess)
            except Exception as e:
                log("read messages fail: %s" % e)
            prompt = build_step_prompt(sess, ctx, st, now)
            t0 = time.time()
            raw = _model(prompt)
            ms = int((time.time() - t0) * 1000)
            if not raw:
                fails += 1
                sess["steps"].append({"kind": "call", "at": now, "ms": ms, "ok": False})
                _save_session(sess)
                if fails >= 2:
                    end_reason = "model_failed"
                    break
                sleeper(MODEL_RETRY_WAIT)
                continue
            fails = 0
            if not dry:
                _budget_add_call(clock(), len(raw))
            items = parse_reply(raw)
            step = {"kind": "call", "at": now, "ms": ms, "ok": True, "reply": raw[:600]}
            actions = {}
            finished = False
            for kind, val in items:
                if kind == "note":
                    sess["draft"].append(val)
                elif kind == "recall":
                    sess["counts"]["recall"] += 1
                    rows = _search_memory(val)
                    for r in rows:
                        if r not in sess["recalled"]:
                            sess["recalled"].append(r)
                    sess["recalled"] = sess["recalled"][-6:]
                    actions["翻记忆"] = {"q": val, "got": rows}
                elif kind == "say":
                    actions["想对主人说"] = _send_her_say(val, sess, dry, no_send, now=now)
                elif kind == "do":
                    mk = re.search(r"[A-Za-z_]+", val or "")
                    key = mk.group(0) if mk else ""
                    if key and key == last_do:
                        r = {"ok": True, "same": True, "do": key}  # 同一轮里重复想做同一件事：不重复塞收件箱
                    else:
                        act_seq += 1
                        r = _write_intent(key, sid, now, dry, n=act_seq) if key else {"ok": False, "why": "bad_key", "do": val}
                        if r.get("ok"):
                            sess["counts"]["do"] += 1
                            last_do = key
                    actions["想做"] = r
                elif kind == "final":
                    finished = True
                    val = _clean_out(val, 160)
                    try:
                        bad_final = (not val) or bool(brain.check_reply(val, "", "主人"))
                    except Exception:
                        bad_final = not val
                    if _bad_meta_final(val):
                        bad_final = True
                    if bad_final:
                        val = ""
                        for dline in reversed(sess.get("draft") or []):
                            dv = _clean_out(dline, 160)
                            if not dv or _bad_meta_final(dv):
                                continue
                            val = dv
                            break
                        val = val or "主人～"
                    sess["final_output"] = val
                    actions["最终输出"] = val
            if actions:
                step["actions"] = actions
            sess["steps"].append(step)

            norm = re.sub(r"\s+", "", raw)
            dup = dup + 1 if (norm and norm == last_norm) else 0
            last_norm = norm

            if finished:
                end_reason = "final"
                _save_session(sess)
                _write_paper(sess)
                break
            if len(sess["draft"]) > DRAFT_MAX_LINES or sum(len(x) for x in sess["draft"]) > DRAFT_MAX_CHARS:
                _trim_draft(sess, clock(), dry=dry)
            if dup >= 2:
                end_reason = "stuck"
                _save_session(sess)
                _write_paper(sess)
                break
            if len([x for x in sess["steps"] if x.get("kind") == "call"]) >= step_cap:
                end_reason = "max_steps"
                _save_session(sess)
                _write_paper(sess)
                break
            _save_session(sess)
            _write_paper(sess)
    except Exception as e:
        end_reason = "error: %s" % e
        log("error: %r" % e)
    finally:
        sess["state"] = "ended"
        sess["end_reason"] = end_reason
        sess["ended_at"] = clock()
        n = len([x for x in sess["steps"] if x.get("kind") == "call"])
        _save_session(sess)
        _write_paper(sess)
        _clear_active()
        _release_lock()
        log("醒着时段结束 id=%s 原因=%s 步数=%d 最终输出=%s" % (
            sid, end_reason, n, "有" if sess["final_output"] else "无"))
    if not quiet:
        print("醒着时段 %s：%s · %d 步 · 最终输出：%s" % (
            sid, end_reason, len([x for x in sess["steps"] if x.get("kind") == "call"]),
            ("「%s」" % sess["final_output"][:60]) if sess["final_output"] else "（没有）"))
        print("纸：%s" % os.path.join(SESS_DIR, "paper-%s.md" % sid))
    return sess


# ---------- 全天模式（--day）：常驻；醒着时按间隔醒一小段，睡着就停 ----------
def _day_pid():
    try:
        d = HW.read_json(DAY, {})
        pid = d.get("pid")
        if not pid:
            return None
        import psutil
        cmd = " ".join(psutil.Process(int(pid)).cmdline() or [])
        return pid if ("awake.py" in cmd and "--day" in cmd) else None
    except Exception:
        return None


def _day_status(obj):
    try:
        os.makedirs(AWAKE_DIR, exist_ok=True)
        HW.write_json(DAY, obj)
    except Exception:
        pass


def run_day(clock=None, sleeper=None, quiet=False, max_loops=None):
    """整天醒着的管家：按档位（0 关掉 … 7 一直醒）决定多久醒一小段；睡着/停用/没模型就等；超预算就歇。"""
    clock = clock or time.time
    sleeper = sleeper or time.sleep
    if os.path.exists(DISABLED):
        if not quiet:
            print("已禁用（home/awake/disabled 存在）")
        return {"state": "disabled"}
    running = _day_pid()
    if running and int(running) != os.getpid():
        if not quiet:
            print("全天模式已在跑 pid %s" % running)
        return {"state": "busy", "pid": running}
    started = clock()
    gear_now = get_gear()
    cfg = GEAR_BY_N[gear_now]
    next_due = started + DAY_FIRST_DELAY
    state = None
    last_session = None
    loops = 0
    log("全天模式开始 pid=%d 档位=%d（%s）" % (os.getpid(), cfg["n"], cfg["name"]))
    try:
        while True:
            try:
                loops += 1
                if max_loops is not None and loops > max_loops:
                    break
                now = clock()
                wait = DAY_TICK
                g = get_gear()
                if g != gear_now:
                    gear_now = g
                    cfg = GEAR_BY_N[gear_now]
                    log("全天模式：档位改成 %d（%s）" % (cfg["n"], cfg["name"]))
                    if cfg["gap"]:
                        next_due = clock() + random.randint(*cfg["gap"])
                if cfg["n"] == 0:
                    new_state = "off"
                    wait = DAY_IDLE_TICK
                elif os.path.exists(DISABLED) or not HW.enabled():
                    new_state = "disabled"
                    wait = DAY_IDLE_TICK
                elif os.path.exists(MODEL_OFF):
                    new_state = "model_off"
                    wait = DAY_IDLE_TICK
                else:
                    ctx = HW.read_context(now)
                    if ctx.get("asleep"):
                        new_state = "asleep"
                        wait = DAY_IDLE_TICK
                    else:
                        new_state = "awake"
                        if now >= next_due:
                            blk = budget_block(now, cfg)
                            if blk:
                                new_state = "budget:" + blk
                                next_due = now + 300
                                wait = DAY_IDLE_TICK
                            elif should_pause_for_human(now, ctx.get("last_human")):
                                wait = 10  # 主人在跟她说话：等一会儿，这段不算错过
                            else:
                                sess = run_session(minutes=cfg["minutes"], quiet=True,
                                                   max_steps=cfg["steps"], source="day",
                                                   clock=clock, sleeper=sleeper)
                                if sess.get("state") == "ended":
                                    last_session = {
                                        "id": sess.get("id"), "end_reason": sess.get("end_reason"),
                                        "final_output": sess.get("final_output"),
                                        "steps": len([x for x in sess.get("steps", []) if x.get("kind") == "call"]),
                                        "at": now,
                                    }
                                    next_due = clock() + random.randint(*cfg["gap"])
                                else:
                                    # 撞上别的醒着时段/被拒：过一会儿再试
                                    next_due = clock() + 300
                                wait = DAY_TICK
                if new_state != state:
                    state = new_state
                    log("全天模式：状态=%s" % state)
                _day_status({
                    "pid": os.getpid(), "started_at": started, "state": state,
                    "gear": cfg["n"], "gear_name": cfg["name"],
                    "next_due_at": next_due, "last_session": last_session,
                    "budget": _budget_load(now), "updated_at": now,
                })
                if state == "awake" and now < next_due:
                    wait = min(DAY_TICK, max(1.0, next_due - now))
                sleeper(wait)
            except KeyboardInterrupt:
                raise
            except Exception as e:
                log("全天模式这一拍出错：%r" % e)
                state = "error"
                sleeper(DAY_IDLE_TICK)
    except KeyboardInterrupt:
        pass
    except Exception as e:
        log("全天模式出错：%r" % e)
    _day_status({"pid": None, "started_at": started, "state": "stopped",
                 "last_session": last_session, "updated_at": clock()})
    log("全天模式结束 pid=%d" % os.getpid())
    return {"state": "stopped", "last_state": state}


def _pythonw():
    exe = sys.executable or ""
    cand = os.path.join(os.path.dirname(exe), "pythonw.exe")
    return cand if os.path.exists(cand) else exe


def install_autostart():
    import winreg
    cmd = '"%s" "%s" --day' % (_pythonw(), os.path.abspath(__file__))
    k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_SET_VALUE)
    winreg.SetValueEx(k, AUTOSTART_NAME, 0, winreg.REG_SZ, cmd)
    winreg.CloseKey(k)
    print("已加开机自启 %s => %s" % (AUTOSTART_NAME, cmd))


def uninstall_autostart():
    import winreg
    try:
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_SET_VALUE)
        winreg.DeleteValue(k, AUTOSTART_NAME)
        winreg.CloseKey(k)
        print("已删开机自启 %s" % AUTOSTART_NAME)
    except FileNotFoundError:
        print("没有 %s 这条自启" % AUTOSTART_NAME)


def stop_running():
    p = _active_pid()
    d = _day_pid()
    targets = []
    if p:
        targets.append(("醒着时段", int(p)))
    if d and int(d) != int(p or 0):
        targets.append(("全天模式", int(d)))
    if not targets:
        for fn in (ACTIVE, LOCKFILE):
            try:
                os.remove(fn)
            except Exception:
                pass
        print("没有正在跑的醒着时段 / 全天模式")
        return 0
    import psutil
    rc = 0
    for name, pid in targets:
        try:
            psutil.Process(pid).terminate()
            print("已叫停 %s pid %s" % (name, pid))
        except Exception as e:
            print("叫停 %s 失败：%s" % (name, e))
            rc = 1
    time.sleep(0.5)
    for fn in (ACTIVE, LOCKFILE):
        try:
            with open(fn, encoding="utf-8") as f:
                holder = int(f.read().strip() or 0)
        except Exception:
            holder = 0
        try:
            if fn == ACTIVE:
                h = HW.read_json(ACTIVE, {})
                holder = int(h.get("pid") or 0)
        except Exception:
            pass
        if not holder or not psutil.pid_exists(holder):
            try:
                os.remove(fn)
            except Exception:
                pass
    if d:
        try:
            dd = HW.read_json(DAY, {}) or {}
            if dd.get("pid") and int(dd["pid"]) == int(d):
                dd["state"] = "stopped"
                dd["pid"] = None
                HW.write_json(DAY, dd)
        except Exception:
            pass
    return rc


def show_gears():
    cur = get_gear()
    print("当前档位：%d（%s）" % (cur, GEAR_BY_N[cur]["name"]))
    for g in GEARS:
        gap = "—" if not g["gap"] else "每 %d～%d 分钟" % (g["gap"][0] // 60, g["gap"][1] // 60)
        print("  %s %d %-6s %s · 每次 %.1f 分钟/%d 步 · 每天调用 %d / 字 %d / 找主人≤%d · 每小时调用 %d" % (
            "→" if g["n"] == cur else " ", g["n"], g["name"], gap, g["minutes"], g["steps"],
            g["day_calls"], g["day_chars"], g["day_say"], g["hour_calls"]))
    print("（换档：python awake.py --gear <0-7>，全天模式立刻生效，不用重启）")
    return 0


def status():
    gn = get_gear()
    print("档位：%d（%s）" % (gn, GEAR_BY_N[gn]["name"]))
    day = HW.read_json(DAY, None)
    if day:
        st = dict(day)
        print("全天模式：状态=%s pid=%s" % (st.get("state"), st.get("pid")))
        if st.get("next_due_at"):
            print("  下一段：%s" % time.strftime("%H:%M:%S", time.localtime(st["next_due_at"])))
        if st.get("last_session"):
            ls = st["last_session"]
            print("  上一段：%s %s 步 收尾=%s %s" % (
                time.strftime("%H:%M", time.localtime(ls.get("at") or 0)), ls.get("steps"),
                ls.get("end_reason"), ("「%s」" % str(ls.get("final_output"))[:40]) if ls.get("final_output") else ""))
        cfg = GEAR_BY_N[get_gear()]
        b = st.get("budget") or {}
        print("  今日已用：调用 %s/%d · 字 %s/%d · 找主人 %s/%d" % (
            b.get("calls", 0), cfg["day_calls"], b.get("chars", 0), cfg["day_chars"],
            b.get("says", 0), cfg["day_say"]))
    else:
        print("全天模式：没跑过")
    d = HW.read_json(LATEST, None)
    if d:
        print("最近一段：%s %s 步 收尾=%s 最终输出=%s" % (
            time.strftime("%H:%M", time.localtime(d.get("started_at") or 0)), d.get("steps"),
            d.get("end_reason"), ("「%s」" % str(d.get("final_output"))[:40]) if d.get("final_output") else "（没有）"))
        print("  纸：%s" % d.get("paper"))
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--status" in argv:
        return status()
    if "--stop" in argv:
        return stop_running()
    if "--gears" in argv:
        return show_gears()
    if "--gear" in argv:
        i = argv.index("--gear")
        if i + 1 >= len(argv) or not argv[i + 1].lstrip("-").isdigit():
            return show_gears()
        try:
            g = set_gear(int(argv[i + 1]))
            log("档位改成 %d（%s）" % (g["n"], g["name"]))
            print("已换到档位 %d（%s）" % (g["n"], g["name"]))
            return 0
        except ValueError as e:
            print(e)
            return 1
    if "--install-autostart" in argv:
        install_autostart()
        return 0
    if "--uninstall-autostart" in argv:
        uninstall_autostart()
        return 0
    if "--day" in argv:
        run_day()
        return 0
    minutes = DEFAULT_MINUTES
    if "--minutes" in argv:
        i = argv.index("--minutes")
        if i + 1 < len(argv):
            try:
                minutes = float(argv[i + 1])
            except ValueError:
                pass
    dry = "--dry" in argv
    no_send = "--no-send" in argv
    r = run_session(minutes=minutes, dry=dry, no_send=no_send)
    return 0 if r.get("state") in ("ended",) else 1


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    sys.exit(main())
