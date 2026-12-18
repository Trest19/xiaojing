# -*- coding: utf-8 -*-
"""小鲸的「自我档」（persona/self.json）：她自己选出来的、自己不要的、自己说过的。

- 不编、不写台词：只收账本里带 her 字段的自选/拒绝（doing 原文当片段），
  以及她自己说的、跨 ≥2 天才稳定的自述（被逗/被问的语境一律跳过）。
- 只在被问到相关的事时给 1-2 行第二人称背景（给 brain.do_turn 拼进【你记得】），
  不新开块名、不每轮给、不存第一人称整句。
- 所有条目带 evidence；可 --retire 退（只改 status）；聊天路径拿不到锁就跳过。
"""
import datetime
import glob
import hashlib
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import safestore as SS  # noqa: E402

ROOT = HERE
FILE = os.path.join(ROOT, "persona", "self.json")
LEDGER = os.path.join(ROOT, "账本") if os.path.isdir(os.path.join(ROOT, "账本")) else os.path.join(ROOT, "ledger")

MAX_ACTIVE = 5
MAX_PICK = 3
MAX_REFUSE = 2
MAX_CANDIDATES = 20
MAX_EVIDENCE = 5
MAX_FACT = 12
OBS_DAYS = 3
OBS_HITS = 4
STALE_DAYS = 14
AUTO_RETIRE = "好久没这样了"

REFUSE_HER = {"refuse", "dodge"}
SKIP_HER = {"say"}

RE_REACTIVE = re.compile(
    r"[?？]|吗|呢|什么|谁|哪|怎么|为什么|是不是|喜不喜欢|要不要|会不会|记住|家规|不许|不准|"
    r"傻|笨|胖|乖|哈哈|笑|被欺负|回击|不要|别")
RE_SELF_TOPIC = re.compile(r"自己|平时|平常|经常|常常|总是|在家|喜欢|讨厌|怕|不要|拒绝|敢|会什么|会做|什么样|性格|习惯|爱吃")
RE_SELF_ASK = re.compile(r"[?？]|吗|呢|什么|哪|谁|平时|平常|你自己|说说|会不会|怎么样")

_BAD_FACT = re.compile(r"[你他她]|主人|姐姐|吗|呢|什么|哪|谁|不|没|说|觉得|以为|问|叫")
_BASE_X = {"小鲸", "小鲸鱼", "主人", "大白饭", "一个人"}
_PATS = (
    ("dislike", re.compile(r"^我不喜欢(?P<x>[^，,。！？!?～~\s]{1,12})")),
    ("dislike", re.compile(r"^我(?:最|最最|很|好)?讨厌(?P<x>[^，,。！？!?～~\s]{1,12})")),
    ("like", re.compile(r"^我(?:最|最最|特别|很|好)?(?:喜欢|爱)(?P<x>[^，,。！？!?～~\s]{1,12})")),
    ("fear", re.compile(r"^我(?:最|最最|有点|很|好)?怕(?P<x>[^，,。！？!?～~\s]{1,12})")),
    ("can", re.compile(r"^我学会(?P<x>[^，,。！？!?～~\s]{1,12})")),
    ("can", re.compile(r"^我学会了(?P<x>[^，,。！？!?～~\s]{1,12})")),
    ("can", re.compile(r"^我会(?P<x>[^，,。！？!?～~\s]{1,12})")),
    ("identity", re.compile(r"^我是(?P<x>[^，,。！？!?～~\s]{1,12})")),
)
_SENT_SPLIT = re.compile(r"[。！？!?～~\n]+")
_SOFT_SPLIT = re.compile(r"[，,；;]+")


def _clip(s, n):
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    return s if len(s) <= n else s[:n]


def _norm(s):
    return re.sub(r"[\s，,。！？!?、；;：:…~～\"'“”‘’（）()\-—]+", "", str(s or ""))


def day_key(at):
    return time.strftime("%Y-%m-%d", time.localtime(float(at or time.time())))


def _state_path():
    d = os.path.dirname(FILE)
    if os.path.basename(d) == "persona":
        return os.path.join(ROOT, "ping", "self-state.json")
    return os.path.join(d, "self-state.json")


def _load():
    d = SS.read_json(FILE, {"items": []})
    items = d.get("items") if isinstance(d.get("items"), list) else []
    return {"items": [it for it in items if isinstance(it, dict)]}


def _save(data):
    SS.write_json(FILE, data)


def active():
    return [it for it in _load()["items"] if it.get("status") == "active"]


def candidates():
    return [it for it in _load()["items"] if it.get("status") == "candidate"]


def _new_item(kind, fact, source, day):
    return {
        "id": "sv%d-%d" % (int(time.time() * 1000), int.from_bytes(os.urandom(2), "big")),
        "kind": kind, "fact": _clip(fact, MAX_FACT), "source": source,
        "since": day, "days": [day], "hits": 0, "evidence": [], "refs": [],
        "last_seen": None, "status": "candidate", "retired_at": None,
        "retire_reason": "", "auto_retired": False,
    }


def _ev(day, at, ref, quote):
    return {"day": day, "at": round(float(at or 0), 1), "ref": str(ref or ""),
            "quote": _clip(quote, 80)}


def _merge_evidence(lst, evs):
    seen = {e.get("ref") for e in lst}
    for e in evs:
        r = e.get("ref")
        if not r or r in seen:
            continue
        lst.append(e)
        seen.add(r)
    if len(lst) > MAX_EVIDENCE:
        lst[:] = lst[:2] + lst[-(MAX_EVIDENCE - 2):]


def _find(items, kind, fact):
    n = _norm(fact)
    for it in items:
        if it.get("kind") == kind and _norm(it.get("fact")) == n:
            return it
    return None


def _strength(it):
    return len(it.get("days") or []) * 4 + int(it.get("hits") or 0)


def _rebalance(items):
    act = [it for it in items if it.get("status") == "active"]
    act.sort(key=lambda it: (0 if it.get("kind") == "say" else 1, -_strength(it)))
    kept, cnt = [], {}
    for it in act:
        k = it.get("kind") or ""
        over = len(kept) >= MAX_ACTIVE
        if k == "pick" and cnt.get("pick", 0) >= MAX_PICK:
            over = True
        if k == "refuse" and cnt.get("refuse", 0) >= MAX_REFUSE:
            over = True
        if over:
            it["status"] = "candidate"
            continue
        kept.append(it)
        cnt[k] = cnt.get(k, 0) + 1
    cand = [it for it in items if it.get("status") == "candidate"]
    if len(cand) > MAX_CANDIDATES:
        cand.sort(key=lambda it: float(it.get("last_seen") or 0))
        drop = {id(x) for x in cand[:len(cand) - MAX_CANDIDATES]}
        items[:] = [it for it in items if id(it) not in drop]


def extract_said(text):
    """从她的一句话里抽稳定自述候选；返回 [{'sub': ..., 'fact': ...}]（fact 去掉开头“我”）。"""
    out = []
    seen = set()
    for sent in _SENT_SPLIT.split(str(text or "")):
        for clause in _SOFT_SPLIT.split(sent.strip()):
            c = clause.strip().strip("\"'“”‘’")
            if not c.startswith("我"):
                continue
            for sub, pat in _PATS:
                m = pat.match(c)
                if not m:
                    continue
                x = m.group("x")
                if not x or x in _BASE_X or _BAD_FACT.search(x):
                    continue
                if x.startswith(("这个", "那个", "这样", "那样", "这里", "那里", "了", "的")):
                    continue
                if sub == "can" and x[0] in "去来说吃睡玩":
                    continue
                fact = _clip(c[1:], MAX_FACT)
                key = (sub, _norm(fact))
                if key in seen:
                    continue
                seen.add(key)
                out.append({"sub": sub, "fact": fact})
                break
    return out


def reactive_user(text):
    return bool(RE_REACTIVE.search(str(text or "")))


def _ledger_files(day_from=None):
    try:
        paths = sorted(glob.glob(os.path.join(LEDGER, "events-*.jsonl")))
    except Exception:
        return []
    if not day_from:
        return paths
    out = []
    for p in paths:
        m = re.search(r"events-(\d{4}-\d{2}-\d{2})\.jsonl$", os.path.basename(p))
        if not m or m.group(1) >= day_from:
            out.append(p)
    return out


def _scan_her_choices(now, days=7):
    today = datetime.date.fromisoformat(day_key(now))
    cutoff = (today - datetime.timedelta(days=days - 1)).isoformat()
    today_s = today.isoformat()
    groups = {}
    for fp in _ledger_files(cutoff):
        base = os.path.basename(fp)
        try:
            f = open(fp, encoding="utf-8")
        except OSError:
            continue
        with f:
            for i, line in enumerate(f):
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(r, dict) or r.get("channel") != "home":
                    continue
                her = str(r.get("her") or "").strip()
                if not her or her in SKIP_HER:
                    continue
                doing = str(r.get("doing") or "").strip()
                if her == "refuse":
                    kind, fact = "refuse", "摇头"
                elif her == "dodge":
                    kind, fact = "refuse", "游开"
                else:
                    if not doing:
                        continue
                    kind, fact = "pick", _clip(doing, MAX_FACT)
                day = str(r.get("day") or day_key(r.get("at") or now))
                if day < cutoff or day > today_s:
                    continue
                g = groups.setdefault((kind, fact), {"days": set(), "hits": 0, "ev": [], "last": 0.0})
                g["days"].add(day)
                g["hits"] += 1
                at = float(r.get("at") or 0)
                g["last"] = max(g["last"], at)
                ref = "%s#%s" % (base, r.get("event_id") or ("row%d" % i))
                g["ev"].append(_ev(day, at, ref, r.get("verbatim") or doing))
    out = []
    for (kind, fact), g in groups.items():
        ev = g["ev"]
        sample = ev if len(ev) <= MAX_EVIDENCE else (ev[:2] + ev[-(MAX_EVIDENCE - 2):])
        out.append({"kind": kind, "fact": fact, "days": sorted(g["days"]), "hits": g["hits"],
                    "evidence": sample, "last_seen": g["last"]})
    out.sort(key=lambda x: (-len(x["days"]), -x["hits"]))
    return out


def _read_jsonl(path):
    rows = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        r = json.loads(line)
                        if isinstance(r, dict):
                            rows.append(r)
                    except ValueError:
                        pass
    except OSError:
        pass
    return rows


def _said_sources():
    """她非应激语境下的自述素材：turns（跳过提问/命令/逗弄的 user）+ 她自己主动发的 self_msgs。"""
    turns = os.path.join(ROOT, "memory", "turns.jsonl")
    for i, r in enumerate(_read_jsonl(turns)):
        a = str(r.get("assistant") or "").strip()
        u = str(r.get("user") or "").strip()
        if not a or not u or reactive_user(u):
            continue
        at = float(r.get("at") or 0)
        day = day_key(at) if at else ""
        ref = "turns:%s:%s" % (day, hashlib.md5((day + "|" + a).encode("utf-8")).hexdigest()[:10])
        yield day, at, ref, a
        if i > 20000:
            break
    self_msgs = os.path.join(ROOT, "memory", "self_msgs.jsonl")
    for i, r in enumerate(_read_jsonl(self_msgs)):
        t = str(r.get("text") or "").strip()
        if not t:
            continue
        at = float(r.get("at") or 0)
        day = day_key(at) if at else ""
        ref = "self:%s:%s" % (day, hashlib.md5((day + "|" + t).encode("utf-8")).hexdigest()[:10])
        yield day, at, ref, t


def _scan_said(now):
    groups = {}
    for day, at, ref, text in _said_sources():
        if not day:
            continue
        for e in extract_said(text):
            key = ("say", _norm(e["fact"]))
            g = groups.setdefault(key, {"sub": e["sub"], "fact": e["fact"], "days": set(),
                                        "hits": 0, "refs": set(), "ev": [], "last": 0.0})
            if ref in g["refs"]:
                continue
            g["refs"].add(ref)
            g["days"].add(day)
            g["hits"] += 1
            g["last"] = max(g["last"], at)
            g["ev"].append(_ev(day, at, ref, text))
    return groups


def _say_obj(sub, fact):
    f = _norm(fact)
    for p in ("不喜欢", "讨厌", "喜欢", "最怕", "怕", "会", "学会", "是"):
        if f.startswith(p):
            return f[len(p):]
    return f


def _resolve_conflicts(items, now_ts):
    """相反说法（喜欢↔不喜欢 同一对象）：留新的，旧条退掉并留下改口链（superseded_by / supersedes）。"""
    act = [it for it in items if it.get("kind") == "say" and it.get("status") == "active"]
    any_changed = False
    for a in list(act):
        if a.get("status") != "active" or a.get("sub") not in ("like", "dislike"):
            continue
        obj = _say_obj(a.get("sub"), a.get("fact"))
        for b in act:
            if b is a or b.get("status") != "active":
                continue
            if b.get("sub") not in ("like", "dislike") or b.get("sub") == a.get("sub"):
                continue
            if _say_obj(b.get("sub"), b.get("fact")) != obj:
                continue
            if float(a.get("last_seen") or 0) <= float(b.get("last_seen") or 0):
                older, newer = a, b
            else:
                older, newer = b, a
            if older.get("status") != "active":
                continue
            older["status"] = "retired"
            older["retired_at"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now_ts))
            older["retire_reason"] = "后来说法变了"
            older["superseded_by"] = newer.get("id")
            older["superseded_at"] = newer.get("since") or older["retired_at"]
            sup = newer.setdefault("supersedes", [])
            if older.get("id") and older["id"] not in sup:
                sup.append(older["id"])
            any_changed = True
    return any_changed


def _reconcile(items, now, dry=False):
    # A. 自选/拒绝（her 字段）
    groups = _scan_her_choices(now, days=7)
    seen_keys = set()
    for g in groups:
        kind, fact = g["kind"], g["fact"]
        seen_keys.add((kind, _norm(fact)))
        it = _find(items, kind, fact)
        if it is None:
            it = _new_item(kind, fact, "her_choice", g["days"][0])
            items.append(it)
        if it.get("status") == "retired" and not it.get("auto_retired"):
            continue
        if it.get("status") == "retired":
            it["status"] = "candidate"
            it["auto_retired"] = False
            it["retired_at"] = None
            it["retire_reason"] = ""
        it["since"] = min(it.get("since") or g["days"][0], g["days"][0])
        days = sorted(set(it.get("days") or []) | set(g["days"]))
        it["days"] = days
        it["hits"] = max(int(it.get("hits") or 0), int(g["hits"]))
        it["last_seen"] = max(float(it.get("last_seen") or 0), float(g["last_seen"] or 0))
        _merge_evidence(it.setdefault("evidence", []), g["evidence"])
        enough = len(days) >= OBS_DAYS and int(it.get("hits") or 0) >= OBS_HITS
        if enough:
            it["status"] = "active"
        elif it.get("status") != "active":
            it["status"] = "candidate"
    # 变陈旧：14 天没再出现
    now_ts = float(now)
    for it in items:
        if it.get("kind") in ("pick", "refuse") and it.get("status") == "active":
            ls = float(it.get("last_seen") or 0)
            if ls and now_ts - ls > STALE_DAYS * 86400:
                it["status"] = "retired"
                it["auto_retired"] = True
                it["retired_at"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now_ts))
                it["retire_reason"] = AUTO_RETIRE

    # B. 她说的稳定自述（跨 ≥2 天）
    sgroups = _scan_said(now)
    for key, g in sgroups.items():
        it = _find(items, "say", g["fact"])
        if it is None:
            it = _new_item("say", g["fact"], "said", min(g["days"]))
            items.append(it)
        if it.get("status") == "retired" and not it.get("auto_retired"):
            continue
        if it.get("status") == "retired":
            it["status"] = "candidate"
            it["auto_retired"] = False
            it["retired_at"] = None
            it["retire_reason"] = ""
        it["sub"] = g["sub"]
        it["since"] = min(it.get("since") or min(g["days"]), min(g["days"]))
        it["days"] = sorted(set(it.get("days") or []) | set(g["days"]))
        it["hits"] = max(int(it.get("hits") or 0), int(g["hits"]))
        it["last_seen"] = max(float(it.get("last_seen") or 0), float(g["last"] or 0))
        _merge_evidence(it.setdefault("evidence", []), g["ev"])
        if len(it["days"]) >= 2:
            it["status"] = "active"
        elif it.get("status") != "active":
            it["status"] = "candidate"
    # C. 相反说法（喜欢↔不喜欢 同一对象）：留新的，旧条留改口链
    _resolve_conflicts(items, now_ts)
    _rebalance(items)
    return len(groups), len(sgroups)


def observe(now=None, dry=False):
    now = float(now or time.time())
    try:
        with SS.FileLock(FILE + ".lock", 5.0):
            data = _load()
            items = data["items"]
            n_groups, n_said = _reconcile(items, now, dry=dry)
            if not dry:
                _save({"items": items})
            return {"ok": True, "groups": n_groups, "said_groups": n_said,
                    "active": sum(1 for it in items if it.get("status") == "active"),
                    "candidate": sum(1 for it in items if it.get("status") == "candidate")}
    except Exception as e:
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}


def daily(now=None, dry=False):
    now = float(now or time.time())
    today = day_key(now)
    st = SS.read_json(_state_path(), {})
    if st.get("last_day") == today:
        return {"ok": True, "skipped": True}
    res = observe(now, dry=dry)
    if dry:
        return res
    try:
        with SS.FileLock(_state_path() + ".lock", 5.0):
            st = SS.read_json(_state_path(), {})
            st["last_day"] = today
            SS.write_json(_state_path(), st)
    except Exception:
        pass
    return res


def notice_reply(text, now=None, user=""):
    """聊天一轮的最终回复：纯正则收自述；被逗/被问语境跳过；拿锁超 0.2s 就放弃。"""
    text = str(text or "").strip()
    if not text or reactive_user(user):
        return 0
    ext = extract_said(text)
    if not ext:
        return 0
    now = float(now or time.time())
    day = day_key(now)
    ref = "turn:%s:%s" % (day, hashlib.md5((day + "|" + text + "|" + str(user)).encode("utf-8")).hexdigest()[:10])
    try:
        with SS.FileLock(FILE + ".lock", 0.2):
            data = _load()
            items = data["items"]
            changed = 0
            for e in ext:
                it = _find(items, "say", e["fact"])
                if it is None:
                    it = _new_item("say", e["fact"], "said", day)
                    it["sub"] = e["sub"]
                    items.append(it)
                if it.get("status") == "retired" and not it.get("auto_retired"):
                    continue
                if it.get("status") == "retired":
                    it["status"] = "candidate"
                    it["auto_retired"] = False
                    it["retired_at"] = None
                    it["retire_reason"] = ""
                refs = it.setdefault("refs", [])
                if ref in refs:
                    continue
                refs.append(ref)
                del refs[:-50]
                _merge_evidence(it.setdefault("evidence", []), [_ev(day, now, ref, text)])
                if day not in (it.get("days") or []):
                    it["days"] = sorted(set(it.get("days") or []) | {day})
                it["hits"] = int(it.get("hits") or 0) + 1
                it["since"] = min(it.get("since") or day, day)
                it["last_seen"] = max(float(it.get("last_seen") or 0), now)
                if len(it.get("days") or []) >= 2:
                    it["status"] = "active"
                elif it.get("status") != "active":
                    it["status"] = "candidate"
                changed += 1
            if changed:
                _resolve_conflicts(items, now)
                _rebalance(items)
                _save({"items": items})
            return changed
    except Exception:
        return 0


def recall_lines(query, now=None):
    """只有被问到相关的事时，才给 1-2 行第二人称背景（进【你记得】块）。"""
    q = str(query or "")
    if not q or not (RE_SELF_TOPIC.search(q) and RE_SELF_ASK.search(q)):
        return ""
    now = float(now or time.time())
    try:
        items = active()
    except Exception:
        return ""
    if not items:
        return ""
    say = sorted([it for it in items if it.get("kind") == "say"], key=lambda x: -_strength(x))[:2]
    pick = sorted([it for it in items if it.get("kind") == "pick"], key=lambda x: -_strength(x))[:2]
    refuse = sorted([it for it in items if it.get("kind") == "refuse"], key=lambda x: -_strength(x))[:MAX_REFUSE]
    lines = []
    if say:
        lines.append("- 你自己说过：" + "、".join(str(x.get("fact") or "") for x in say if x.get("fact")))
    if pick or refuse:
        parts = []
        if pick:
            parts.append("你自己挑的常做：" + "、".join(str(x.get("fact") or "") for x in pick if x.get("fact")))
        if refuse:
            parts.append("不要的时候：" + "、".join(str(x.get("fact") or "") for x in refuse if x.get("fact")))
        lines.append("- " + "；".join(parts))
    return "\n".join(lines[:2])


def retire(sid, reason=""):
    try:
        with SS.FileLock(FILE + ".lock", 5.0):
            data = _load()
            for it in data["items"]:
                if it.get("id") == sid:
                    if it.get("status") == "retired":
                        return False
                    it["status"] = "retired"
                    it["auto_retired"] = False
                    it["retired_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    it["retire_reason"] = reason or ""
                    _save(data)
                    return True
            return False
    except Exception:
        return False


def snapshot():
    items = _load()["items"]
    slim = lambda it: {k: it.get(k) for k in ("id", "kind", "fact", "sub", "since", "days", "hits", "status")}
    return {"active": [slim(it) for it in items if it.get("status") == "active"],
            "candidates": [slim(it) for it in items if it.get("status") == "candidate"],
            "retired": [dict(slim(it), retire_reason=it.get("retire_reason")) for it in items if it.get("status") == "retired"]}


def _print_list(all_=False):
    for it in _load()["items"]:
        if not all_ and it.get("status") == "retired":
            continue
        print("%s [%s/%s] %s  days=%d hits=%s (%s) %s" % (
            it.get("id"), it.get("kind"), it.get("status"), it.get("fact"),
            len(it.get("days") or []), it.get("hits"), it.get("since"),
            ("退：" + str(it.get("retire_reason") or "")) if it.get("status") == "retired" else ""))


def main(argv):
    args = list(argv[1:])
    if not args or args[0] in ("-l", "--list"):
        _print_list("--all" in args)
        return 0
    if args[0] == "--observe":
        res = observe(dry="--dry" in args)
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("ok") else 1
    if args[0] == "--retire":
        if len(args) < 2:
            print("用法：--retire <id> [原因]")
            return 2
        ok = retire(args[1], " ".join(args[2:]))
        print("退了" if ok else "没找到，或已经退过")
        return 0 if ok else 1
    print("用法：--list [--all] | --observe [--dry] | --retire <id> [原因]")
    return 2


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main(sys.argv))
