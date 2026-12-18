# -*- coding: utf-8 -*-
"""自我/成长共用的安全读写：带 token 的文件锁 + 原子替换 JSON。

- 锁文件路径由调用方按数据文件派生（测试只改数据文件路径就自动落到临时目录）。
- 取得锁后读-改-写；拿不到锁可快速跳过（聊天路径 0.2s），不阻塞、不抛到上层。
- 写用带 pid+随机的临时文件再 os.replace，Windows 偶发 PermissionError 重试几次。
"""
import json
import os
import random
import time

STALE = 60.0


def _pid_alive(pid):
    if not pid or pid <= 0:
        return False
    try:
        if os.name == "nt":
            import ctypes
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            h = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not h:
                return False
            try:
                code = ctypes.c_ulong()
                ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
                return bool(ok) and code.value == 259  # STILL_ACTIVE
            finally:
                ctypes.windll.kernel32.CloseHandle(h)
        os.kill(int(pid), 0)
        return True
    except PermissionError:
        return True
    except Exception:
        return False


class FileLock:
    def __init__(self, path, timeout=5.0):
        self.path = path
        self.timeout = max(0.0, float(timeout))
        self.token = None

    def __enter__(self):
        d = os.path.dirname(self.path) or "."
        os.makedirs(d, exist_ok=True)
        token = "%d-%d-%d" % (os.getpid(), int(time.time() * 1000), random.randint(0, 1 << 30))
        deadline = time.time() + self.timeout
        while True:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                try:
                    os.write(fd, ("%d|%s|%.3f" % (os.getpid(), token, time.time())).encode("utf-8"))
                finally:
                    os.close(fd)
                self.token = token
                return self
            except FileExistsError:
                try:
                    with open(self.path, encoding="utf-8", errors="ignore") as f:
                        raw = f.read().strip()
                    parts = raw.split("|")
                    pid = int(parts[0]) if parts and parts[0].isdigit() else 0
                    ts = float(parts[2]) if len(parts) > 2 else 0.0
                except Exception:
                    pid, ts = 0, 0.0
                stale = (ts and time.time() - ts > STALE) or (pid and not _pid_alive(pid))
                if stale:
                    try:
                        os.remove(self.path)
                    except OSError:
                        pass
                    continue
                if time.time() >= deadline:
                    raise TimeoutError("lock busy: %s" % os.path.basename(self.path))
                time.sleep(0.02)

    def __exit__(self, *exc):
        try:
            with open(self.path, encoding="utf-8", errors="ignore") as f:
                raw = f.read()
            if self.token and ("|%s|" % self.token) in raw:
                os.remove(self.path)
        except OSError:
            pass
        self.token = None
        return False


def read_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else default
    except Exception:
        return default


def write_json(path, obj):
    d = os.path.dirname(path) or "."
    os.makedirs(d, exist_ok=True)
    tmp = "%s.%d.%d.tmp" % (path, os.getpid(), random.randint(0, 1 << 30))
    last = None
    for _i in range(4):
        try:
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                json.dump(obj, f, ensure_ascii=False, indent=1)
            os.replace(tmp, path)
            return True
        except PermissionError as e:
            last = e
            time.sleep(0.05)
        except Exception as e:
            last = e
            break
    try:
        os.remove(tmp)
    except OSError:
        pass
    raise last if last else OSError("write failed")


def append_jsonl(path, row):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
