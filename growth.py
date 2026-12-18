# -*- coding: utf-8 -*-
"""小鲸的成长档：底线不动，后来长出来的单存一份。

- 旧的手写/审过的条目（add/retire/prompt_text/CLI --add/--retire）保持原样兼容。
- 新增机器候选：refresh() 只把有证据的真实变化放进 status=candidate（绝不自动注入），
  人核对证据后 --approve <id> --text "一句话" 才变 active；可 --retire。
- 注入只在被问到成长/关系/变化类问题时（pick_text），平常不给。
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
FILE = os.path.join(ROOT, "persona", "growth.json")
LOG = os.path.join(ROOT, "ping", "growth-log.jsonl")
LEDGER = os.path.join(ROOT, "账本") if os.path.isdir(os.path.join(ROOT, "账本")) else os.path.join(ROOT, "ledger")
KINDS = ("habit", "like", "skill", "relationship", "change", "other")
MAX_ACTIVE = 8
MAX_TEXT = 40
MAX_CANDIDATES = 20
MAX_EVIDENCE = 5
PARTNERS = ()  # 需要跨说话人关系候选时在这里填名字（整理版默认空）
RE_GROW_Q = re.compile(r"长大|学会|学到|会了|以前|后来|现在.*了|变了|变化|成长|姐姐|朋友|关系|敢|不怕|新本领|本事")
_SENT_SPLIT = re.compile(r"[。！？!?～~\n]+")
_SOFT_SPLIT = re.compile(r"[，,；;]+")
RE_REACTIVE = re.compile(
    r"[?？]|吗|呢|什么|谁|哪|怎么|为什么|是不是|喜不喜欢|要不要|会不会|记住|家规|不许|不准|"
    r"傻|笨|胖|乖|哈哈|笑|被欺负|回击|不要|别")
_BAD = re.compile(r"[你他她]|吗|呢|什么|哪|谁|不|没|说|觉得|以为")
_GPATS = (
    ("skill", re.compile(r"^我学会了(?P<x>[^，,。！？!?～~\s]{1,20})")),
    ("skill", re.compile(r"^我学会(?P<x>[^，,。！？!?～~\s]{1,20})")),
    ("skill", re.compile(r"^我现在会(?P<x>[^，,。！？!?～~\s]{1,20})")),
    ("change", re.compile(r"^我现在不怕(?P<x>[^，,。！？!?～~\s]{1,20})")),
    ("change", re.compile(r"^我敢(?P<x>[^，,。！？!?～~\s]{1,20})")),
    ("change", re.compile(r"^我不再(?P<x>[^，,。！？!?～~\s]{1,20})")),
    ("change", re.compile(r"^我长大了")),
)


def _clip(s, n=MAX_TEXT):
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    return s if len(s) <= n else s[:n]


def _norm(s):
    return re.sub(r"[\s，,。！？!?、；;：:…~～\"'“”‘’（）()\-—]+", "", str(s or ""))


def day_key(at):
    return time.strftime("%Y-%m-%d", time.localtime(float(at or time.time())))


def _state_path():
    d = os.path.dirname(FILE)
    if os.path.basename(d) == "persona":
        return os.path.join(ROOT, "ping", "growth-state.json")
    return os.path.join(d, "growth-state.json")


def _load():
    data = SS.read_json(FILE, {"items": []})
    items = data.get("items") if isinstance(data.get("items"), list) else []
    return {"items": [it for it in items if isinstance(it, dict)]}


def _save(data):
    SS.write_json(FILE, data)


def _log(rec):
    try:
        rec = dict(rec)
        rec["at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        SS.append_jsonl(LOG, rec)
    except Exception:
        pass


def active():
    return [it for it in _load()["items"] if it.get("status", "active") == "active"]


def candidates():
    return [it for it in _load()["items"] if it.get("status") == "candidate"]


def prompt_text(limit=2):
    lines = []
    for it in active()[-limit:]:
        text = " ".join(str(it.get("text") or "").split())
        if text:
            lines.append("· " + text)
    return "\n".join(lines)


def pick_text(query, now=None):
    """只在被问成长/关系/变化类问题时给 1-2 条 active；平常空串（不注入）。"""
    if not query or not RE_GROW_Q.search(str(query)):
        return ""
    return prompt_text(limit=2)


def add(kind, text, evidence="", source="", since=None):
    kind = kind if kind in KINDS else "other"
    text = " ".join(str(text or "").split())
    if not text:
        raise ValueError("空内容")
    if len(text) > MAX_TEXT:
        raise ValueError("太长（最多 %d 字）" % MAX_TEXT)
    with SS.FileLock(FILE + ".lock", 5.0):
        data = _load()
        for it in data["items"]:
            if it.get("status", "active") == "active" and " ".join(str(it.get("text") or "").split()) == text:
                raise ValueError("已经有了")
        if len(active()) >= MAX_ACTIVE:
            raise ValueError("长出来的已经 %d 条，先 retire 一条" % MAX_ACTIVE)
        rec = {
            "id": "g%d" % int(time.time() * 1000),
            "kind": kind,
            "text": text,
            "since": since or time.strftime("%Y-%m-%d"),
            "evidence": evidence,
            "source": source or "curated",
            "status": "active",
        }
        data["items"].append(rec)
        _save(data)
        _log({"op": "add", **rec})
        return rec


def retire(gid, reason=""):
    try:
        with SS.FileLock(FILE + ".lock", 5.0):
            data = _load()
            for it in data["items"]:
                if it.get("id") == gid:
                    if it.get("status", "active") != "active" and it.get("status") != "candidate":
                        return False
                    it["status"] = "retired"
                    it["retired_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    it["retire_reason"] = reason
                    _save(data)
                    _log({"op": "retire", "id": gid, "reason": reason})
                    return True
            return False
    except Exception:
        return False


def approve(gid, text=None):
    text = None if text is None else " ".join(str(text).split())
    with SS.FileLock(FILE + ".lock", 5.0):
        data = _load()
        rec = None
        for it in data["items"]:
            if it.get("id") == gid:
                rec = it
                break
        if rec is None:
            raise ValueError("没找到")
        if rec.get("status") == "active":
            raise ValueError("已经是 active")
        if rec.get("status") == "retired":
            raise ValueError("已经退过")
        final = text if text else " ".join(str(rec.get("text") or "").split())
        if not final:
            raise ValueError("需要 --text 一句话")
        if len(final) > MAX_TEXT:
            raise ValueError("太长（最多 %d 字）" % MAX_TEXT)
        for it in data["items"]:
            if it is not rec and it.get("status") == "active" and " ".join(str(it.get("text") or "").split()) == final:
                raise ValueError("已经有了")
        if len(active()) >= MAX_ACTIVE:
            raise ValueError("长出来的已经 %d 条，先 retire 一条" % MAX_ACTIVE)
        rec["text"] = final
        rec["status"] = "active"
        rec["approved_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _save(data)
        _log({"op": "approve", **rec})
        return rec


def extract_growth(text):
    """从她的一句话里抽成长自述候选；只收「学会/现在会…/不怕…了/敢…了/不再…/长大了」。"""
    out = []
    seen = set()
    for sent in _SENT_SPLIT.split(str(text or "")):
        for clause in _SOFT_SPLIT.split(sent.strip()):
            c = clause.strip().strip("\"'“”‘’")
            if not c.startswith("我"):
                continue
            for kind, pat in _GPATS:
                m = pat.match(c)
                if not m:
                    continue
                x = m.groupdict().get("x") or ""
                if x and (len(x) > 12 or _BAD.search(x)):
                    continue
                fact = _clip(c[1:], MAX_TEXT)
                if not fact or _norm(fact) in seen:
                    continue
                seen.add(_norm(fact))
                out.append({"kind": kind, "fact": fact})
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


def _ev(day, at, ref, quote):
    return {"day": day, "at": round(float(at or 0), 1), "ref": str(ref or ""), "quote": _clip(quote, 80)}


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


def _propose(items, kind, fact, day, at, ref, quote, source, days_list=None, hits=None, absolute=False):
    n = _norm(fact)
    for it in items:
        if it.get("kind") == kind and _norm(it.get("fact")) == n:
            if it.get("status") == "retired":
                return False
            refs = it.setdefault("refs", [])
            if absolute:
                new_days = sorted(set(it.get("days") or []) | set(days_list or [day]))
                new_hits = max(int(it.get("hits") or 0), int(hits or 1))
                dirty = (new_days != (it.get("days") or []) or new_hits != int(it.get("hits") or 0))
                it["days"] = new_days
                it["hits"] = new_hits
                refs = it.setdefault("refs", [])
                if ref not in refs:
                    refs.append(ref)
                    del refs[:-100]
                    evs = it.setdefault("evidence", [])
                    before = len(evs)
                    _merge_evidence(evs, [_ev(day, at, ref, quote)])
                    dirty = dirty or len(evs) != before
                it["last_seen"] = max(float(it.get("last_seen") or 0), float(at or 0))
                return dirty
            if ref in refs:
                return False
            refs.append(ref)
            del refs[:-100]
            it["days"] = sorted(set(it.get("days") or []) | {day})
            it["hits"] = int(it.get("hits") or 0) + 1
            it["last_seen"] = max(float(it.get("last_seen") or 0), float(at or 0))
            _merge_evidence(it.setdefault("evidence", []), [_ev(day, at, ref, quote)])
            return True
    cand = [it for it in items if it.get("status") == "candidate"]
    if len(cand) >= MAX_CANDIDATES:
        return False
    rec = {
        "id": "g%d-%d" % (int(time.time() * 1000), int.from_bytes(os.urandom(2), "big")),
        "kind": kind, "fact": _clip(fact, MAX_TEXT), "text": "", "since": day,
        "days": sorted(set(days_list or [day])), "hits": int(hits or 1),
        "evidence": [_ev(day, at, ref, quote)], "refs": [ref],
        "last_seen": float(at or 0), "source": source,
        "status": "candidate", "retired_at": None, "retire_reason": "",
    }
    items.append(rec)
    _log({"op": "propose", **rec})
    return True


def refresh(now=None, dry=False):
    """扫真实记录，只产 status=candidate（不注入）；人 --approve 后才 active。"""
    now = float(now or time.time())
    try:
        with SS.FileLock(FILE + ".lock", 5.0):
            data = _load()
            items = data["items"]
            today = datetime.date.fromisoformat(day_key(now))
            last7 = {(today - datetime.timedelta(days=i)).isoformat() for i in range(7)}
            prev7 = {(today - datetime.timedelta(days=i)).isoformat() for i in range(7, 14)}
            changed = 0

            # 1) 自己的态度：拒绝/躲开（her=refuse/dodge）跨 ≥3 天
            ref_days, ref_ev, ref_hits = set(), [], 0
            # 2) 新习惯（自选 doing）双窗；同时统计前窗覆盖
            cur_day = {}
            prev_day = {}
            prev_cover = set()
            cutoff = (today - datetime.timedelta(days=13)).isoformat()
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
                        day = str(r.get("day") or day_key(r.get("at") or now))
                        at = float(r.get("at") or 0)
                        if prev7 and day in prev7:
                            prev_cover.add(day)
                        her = str(r.get("her") or "").strip()
                        doing = str(r.get("doing") or "").strip()
                        if her in ("refuse", "dodge") and day >= cutoff:
                            if day > day_key(now):
                                continue
                            ref_days.add(day)
                            ref_hits += 1
                            if len(ref_ev) < 8:
                                ref_ev.append(_ev(day, at, "%s#%s" % (base, r.get("event_id") or ("row%d" % i)),
                                                  r.get("verbatim") or doing))
                        if her and her != "say" and doing:
                            if day in last7:
                                g = cur_day.setdefault(doing, {"days": set(), "hits": 0, "last": 0.0, "ev": []})
                                g["days"].add(day)
                                g["hits"] += 1
                                g["last"] = max(g["last"], at)
                                g["ev"].append(_ev(day, at, "%s#%s" % (base, r.get("event_id") or ("row%d" % i)),
                                                   r.get("verbatim") or doing))
                            elif day in prev7:
                                g = prev_day.setdefault(doing, {"days": set(), "hits": 0})
                                g["days"].add(day)
                                g["hits"] += 1
            if len(ref_days) >= 3:
                day0 = min(ref_days)
                ev = ref_ev[:MAX_EVIDENCE]
                changed += 1 if _propose(items, "change", "摇头、游开", day0,
                                         max((e.get("at") or 0) for e in ev) if ev else now,
                                         "her:refuse", "her=refuse/dodge %d 次" % ref_hits,
                                         "observed", days_list=sorted(ref_days), hits=ref_hits,
                                         absolute=True) else 0
            if len(prev_cover) >= 3:
                for doing, g in cur_day.items():
                    if len(g["days"]) >= 3 and g["hits"] >= 4 and len((prev_day.get(doing) or {}).get("days") or []) <= 1:
                        changed += 1 if _propose(items, "habit", doing, min(g["days"]),
                                                 g["last"], "her:doing:%s" % doing,
                                                 "最近7天自己选了%d次" % g["hits"],
                                                 "observed", days_list=sorted(g["days"]), hits=g["hits"],
                                                 absolute=True) else 0
            # 3) 关系：turns 里某位家人跨 ≥2 天
            turns = _read_jsonl(os.path.join(ROOT, "memory", "turns.jsonl"))
            rel = {}
            for r in turns:
                who = str(r.get("who") or "")
                if who in PARTNERS:
                    at = float(r.get("at") or 0)
                    day = day_key(at) if at else ""
                    if not day:
                        continue
                    g = rel.setdefault(who, {"days": set(), "last": 0.0, "n": 0})
                    g["days"].add(day)
                    g["last"] = max(g["last"], at)
                    g["n"] += 1
            for who, g in rel.items():
                if len(g["days"]) >= 2:
                    day0 = min(g["days"])
                    changed += 1 if _propose(items, "relationship", "和%s说话" % who, day0, g["last"],
                                             "rel:%s" % who, "%d 天 %d 次" % (len(g["days"]), g["n"]),
                                             "observed", days_list=sorted(g["days"]), hits=g["n"],
                                             absolute=True) else 0
            # 4) 明确的成长自述（非应激语境 + self_msgs）
            for i, r in enumerate(turns):
                a = str(r.get("assistant") or "").strip()
                u = str(r.get("user") or "").strip()
                if not a or not u or reactive_user(u):
                    continue
                at = float(r.get("at") or 0)
                day = day_key(at) if at else ""
                ref = "turns:%s:%s" % (day, hashlib.md5((day + "|" + a).encode("utf-8")).hexdigest()[:10])
                for e in extract_growth(a):
                    changed += 1 if _propose(items, e["kind"], e["fact"], day, at, ref, a, "said") else 0
            for r in _read_jsonl(os.path.join(ROOT, "memory", "self_msgs.jsonl")):
                t = str(r.get("text") or "").strip()
                if not t:
                    continue
                at = float(r.get("at") or 0)
                day = day_key(at) if at else ""
                ref = "self:%s:%s" % (day, hashlib.md5((day + "|" + t).encode("utf-8")).hexdigest()[:10])
                for e in extract_growth(t):
                    changed += 1 if _propose(items, e["kind"], e["fact"], day, at, ref, t, "said") else 0
            # 5) 改口链：她说过的相反说法（self.json 旧条被新条顶掉、留了 superseded_by）
            try:
                sd = SS.read_json(os.path.join(ROOT, "persona", "self.json"), {"items": []})
                sits = sd.get("items") if isinstance(sd.get("items"), list) else []
                by_id = {it.get("id"): it for it in sits if isinstance(it, dict)}
                for old in sits:
                    if not isinstance(old, dict) or old.get("kind") != "say":
                        continue
                    if old.get("retire_reason") != "后来说法变了":
                        continue
                    new = by_id.get(old.get("superseded_by"))
                    if not new:
                        continue
                    day0 = new.get("since") or ""
                    if not day0:
                        continue
                    fact = _clip("以前%s，后来%s" % (old.get("fact") or "", new.get("fact") or ""), MAX_TEXT)
                    days = sorted(set(old.get("days") or []) | set(new.get("days") or []))
                    at = float(new.get("last_seen") or old.get("last_seen") or now)
                    quote = "%s -> %s" % (old.get("fact") or "", new.get("fact") or "")
                    changed += 1 if _propose(items, "change", fact, day0, at,
                                             "self-change:%s>%s" % (old.get("id"), new.get("id")),
                                             quote, "said", days_list=days,
                                             hits=max(1, int(new.get("hits") or 1)),
                                             absolute=True) else 0
            except Exception:
                pass
            if changed and not dry:
                _save({"items": items})
            return {"ok": True, "changed": changed,
                    "active": sum(1 for it in items if it.get("status", "active") == "active"),
                    "candidate": sum(1 for it in items if it.get("status") == "candidate")}
    except Exception as e:
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}


def daily(now=None, dry=False):
    now = float(now or time.time())
    today = day_key(now)
    st = SS.read_json(_state_path(), {})
    if st.get("last_day") == today:
        return {"ok": True, "skipped": True}
    res = refresh(now, dry=dry)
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


def snapshot():
    items = _load()["items"]
    slim = lambda it: {k: it.get(k) for k in ("id", "kind", "text", "fact", "since", "source", "status")}
    return {"active": [slim(it) for it in items if it.get("status", "active") == "active"],
            "candidates": [slim(it) for it in items if it.get("status") == "candidate"],
            "retired": [slim(it) for it in items if it.get("status") == "retired"]}


def main(argv):
    args = list(argv[1:])
    if not args or args[0] in ("-l", "--list"):
        for it in _load()["items"]:
            state = it.get("status", "active")
            print("%s [%s] %s  %s  (%s)%s" % (
                it.get("id"), it.get("kind"), state,
                it.get("text") or ("候选：" + str(it.get("fact") or "")),
                it.get("since"), ("  " + str(it.get("evidence"))[:80]) if state == "candidate" else ""))
        return 0
    if args[0] == "--add":
        raw = " ".join(args[1:])
        parts = [p.strip() for p in raw.split("|")]
        kind = parts[0] if parts else "other"
        text = parts[1] if len(parts) > 1 else ""
        evidence = parts[2] if len(parts) > 2 else ""
        rec = add(kind, text, evidence)
        print("加了：%s %s" % (rec["id"], rec["text"]))
        return 0
    if args[0] == "--retire":
        if len(args) < 2:
            print("用法：--retire <id> [原因]")
            return 2
        ok = retire(args[1], " ".join(args[2:]))
        print("退了" if ok else "没找到这条，或已经退过")
        return 0 if ok else 1
    if args[0] == "--refresh":
        res = refresh(dry="--dry" in args)
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("ok") else 1
    if args[0] == "--approve":
        if len(args) < 2:
            print("用法：--approve <id> [--text 一句话]")
            return 2
        gid = args[1]
        text = None
        if "--text" in args:
            i = args.index("--text")
            text = args[i + 1] if i + 1 < len(args) else ""
        try:
            rec = approve(gid, text)
        except ValueError as e:
            print("没批成：%s" % e)
            return 1
        print("批了：%s %s" % (rec["id"], rec.get("text")))
        return 0
    print("用法：--list | --add 类别|一句话|依据 | --retire id [原因] | --refresh [--dry] | --approve id --text 一句话")
    return 2


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main(sys.argv))
