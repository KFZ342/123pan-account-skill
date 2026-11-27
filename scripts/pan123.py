#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 KFZ342
"""123 云盘账号操作 CLI（纯标准库，零第三方依赖）。

只走网页版接口（web），不需要付费权益包：
  PAN123_TOKEN  浏览器登录后请求头里的 Bearer 令牌

示例：
  export PAN123_TOKEN=...           # 浏览器登录后请求头里的 Bearer 令牌
  python3 pan123.py ls /
  python3 pan123.py find zip
  python3 pan123.py mkdir /备份
  python3 pan123.py put ./a.zip /备份/a.zip
  python3 pan123.py mv /备份/a.zip /归档/
  python3 pan123.py link /备份/a.zip
  python3 pan123.py rm /备份/old.txt
"""
import argparse, base64, concurrent.futures as cf, hashlib, hmac, json, os, random, re, shutil, stat, sys, time, zlib
import urllib.error, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone

OPEN_BASE = "https://open-api.123pan.com"
WEB_BASE = "https://yun.123pan.com/b/api"
WEB_ROOT = "https://yun.123pan.com"
CACHE = os.path.expanduser("~/.cache/123pan/token.json")
PART_SIZE = 8 << 20
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) pan123-cli/1.0"


# ---------- 通用 HTTP ----------

def http_json(url, method="GET", body=None, headers=None, timeout=60):
    h = {"User-Agent": UA, "Accept": "application/json"}
    h.update(headers or {})
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raw = e.read()[:400]
        raise SystemExit(f"HTTP {e.code}: {raw.decode('utf-8', 'replace')}")


def die_on_error(payload, what):
    code = payload.get("code")
    if code not in (0, 200, None):
        msg = payload.get("message") or payload.get("msg") or ""
        raise SystemExit(f"{what} 失败：code={code} message={msg}")


# ---------- 网页接口后端（完整读写） ----------
#
# 两个关键点，缺一个就会“返回成功但不生效”：
#   1. 每个请求都要带 CRC32 拼接的签名 query（时间戳-随机-签名）；
#   2. 写文件靠 S3：upload_request 发 STS 临时凭据 → 自己 SigV4 签名分片直传 → upload_complete/v2 登记。

_TBL = ['a', 'd', 'e', 'f', 'g', 'h', 'l', 'm', 'y', 'i', 'j', 'n', 'o', 'p', 'k', 'q',
        'r', 's', 't', 'u', 'b', 'c', 'v', 'w', 's', 'z']


def _crc(s):
    return str(zlib.crc32(s.encode()) & 0xFFFFFFFF)


def _sign_pair(path):
    now = datetime.now(timezone(timedelta(hours=8)))
    ts = str(int(now.timestamp()))
    rnd = str(int(1e7 * random.random()))
    ds = "".join(_TBL[int(c)] for c in now.strftime("%Y%m%d%H%M"))
    time_sign = _crc(ds)
    data_sign = _crc("|".join([ts, rnd, path, "web", "3", time_sign]))
    return time_sign, f"{ts}-{rnd}-{data_sign}"


def _qe(s):
    return urllib.parse.quote(str(s), safe="-_.~")


def _sha256(b):
    return hashlib.sha256(b).hexdigest()


def _hmac(k, m):
    return hmac.new(k, m.encode() if isinstance(m, str) else m, hashlib.sha256).digest()


def sigv4(method, url, query, body, ak, sk, token, region="123pan", extra=None):
    """AWS SigV4 签名（123 的 S3 直传用，含 x-amz-security-token）。"""
    u = urllib.parse.urlsplit(url)
    host = u.netloc
    amz = datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
    stamp = amz[:8]
    ph = _sha256(body or b"")
    cq = "&".join(f"{_qe(k)}={_qe(v)}" for k, v in sorted((query or {}).items()))
    hdrs = {"host": host, "x-amz-content-sha256": ph, "x-amz-date": amz,
            "x-amz-security-token": token}
    for k, v in (extra or {}).items():
        hdrs[k.lower()] = v
    signed = ";".join(sorted(hdrs))
    ch = "".join(f"{k}:{hdrs[k]}\n" for k in sorted(hdrs))
    cr = f"{method}\n{urllib.parse.quote(u.path, safe='/-_.~')}\n{cq}\n{ch}\n{signed}\n{ph}"
    scope = f"{stamp}/{region}/s3/aws4_request"
    sts = f"AWS4-HMAC-SHA256\n{amz}\n{scope}\n{_sha256(cr.encode())}"
    k = _hmac(("AWS4" + sk).encode(), stamp)
    k = _hmac(k, region); k = _hmac(k, "s3"); k = _hmac(k, "aws4_request")
    sig = hmac.new(k, sts.encode(), hashlib.sha256).hexdigest()
    out = {"Authorization": f"AWS4-HMAC-SHA256 Credential={ak}/{scope}, "
                            f"SignedHeaders={signed}, Signature={sig}",
           "x-amz-date": amz, "x-amz-content-sha256": ph, "x-amz-security-token": token}
    out.update(extra or {})
    return out


def _s3(method, endpoint, bucket, key, query, body, ak, sk, token, ctype=None, timeout=600):
    url = endpoint.rstrip("/") + "/" + _qe(bucket) + "/" + urllib.parse.quote(key, safe="/-_.~")
    if query:
        url += "?" + "&".join(f"{_qe(k)}={_qe(v)}" for k, v in query.items())
    extra = {"content-type": ctype} if ctype else None
    h = sigv4(method, url.split("?")[0], query, body, ak, sk, token, extra=extra)
    h["User-Agent"] = UA
    req = urllib.request.Request(url, data=body, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        raise SystemExit(f"S3 {method} 失败 HTTP {e.code}: "
                         + e.read()[:300].decode("utf-8", "replace"))


# ---------- 节奏控制（防风控） ----------
#
# 123 的风控码是 11000「请安全验证」，触发后同账号连续失败，必须人工过验证或等冷却。
# 这层只做三件事：限速、抖动、冷却持久化；不做任何绕过验证的事。

RL_FILE = os.path.expanduser("~/.cache/123pan/rate.json")
HUMAN = (os.environ.get("PAN123_HUMAN") or "1") != "0"


def _envf(name, default):
    try:
        return float(os.environ.get(name) or default)
    except ValueError:
        return default


class Throttle:
    """读写分桶限速 + 冷却状态跨进程持久化。"""

    def __init__(self):
        safe = (os.environ.get("PAN123_PROFILE") or "").lower() == "safe"
        self.read_rps = _envf("PAN123_MAX_RPS", 2.0 if safe else 4.0)
        self.write_min = _envf("PAN123_WRITE_INTERVAL", 2.5 if safe else 1.2)
        self.jitter = _envf("PAN123_JITTER", 1.2 if safe else 0.5)
        self._st = self._load()
        # 跨进程也要记住上次请求时间，否则每次起新进程都算"第 0 次"，节奏形同虚设
        self._last_read = float(self._st.get("last_read", 0) or 0)
        self._last_write = float(self._st.get("last_write", 0) or 0)

    # -- 状态文件

    def _load(self):
        try:
            with open(RL_FILE) as f:
                return json.load(f)
        except Exception:
            return {"cool_until": 0, "level": 0}

    def _save(self):
        os.makedirs(os.path.dirname(RL_FILE), exist_ok=True)
        with open(RL_FILE, "w") as f:
            json.dump(self._st, f)
        try:
            os.chmod(RL_FILE, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass

    # -- 冷却

    def cooling(self):
        left = self._st.get("cool_until", 0) - time.time()
        return max(0, int(left))

    def violate(self, what):
        """撞到风控：冷却时间按 60→120→300→600 秒递增，并跨进程记住。"""
        lvl = min(int(self._st.get("level", 0)) + 1, 4)
        secs = [60, 120, 300, 600][lvl - 1]
        self._st.update({"cool_until": time.time() + secs, "level": lvl,
                         "last": what, "at": time.strftime("%Y-%m-%d %H:%M:%S")})
        self._save()
        return secs

    def clear(self):
        self._st.update({"cool_until": 0, "level": 0})
        self._save()

    # -- 限速

    def wait(self, write=False):
        left = self.cooling()
        if left:
            raise SystemExit(
                f"账号处于冷却期，还剩 {left} 秒（上次触发 {self._st.get('last','风控')}）。"
                "这段时间别发请求：去网页端手动过一次验证，或等冷却结束；"
                "`pan123.py backoff --clear` 只在确认已经人工验证过之后用。")

        self._roll_day()
        if write:
            cap = int(_envf("PAN123_DAILY_WRITES", 0))  # 0 = 不限
            used = int(self._st.get("writes", 0))
            if cap > 0 and used >= cap:
                raise SystemExit(
                    f"今天写操作已到 {used}/{cap} 次上限（真实用户一天不会这么高频，"
                    "再压下去账号就会被判定为批量脚本）。换个日子再来，或临时调 "
                    "PAN123_DAILY_WRITES；不建议为了赶活把这个值拉高。")

        now = time.time()
        base = self.write_min if write else 1.0 / max(self.read_rps, 0.1)
        extra = self._human(write) if HUMAN else 0.0
        gap = base + random.uniform(0, self.jitter) + extra
        sleep = (self._last_write if write else self._last_read) + gap - now
        if sleep > 0:
            time.sleep(sleep)

        t = time.time()
        if write:
            self._last_write = t
            self._st.update({"writes": int(self._st.get("writes", 0)) + 1, "last_write": t})
        else:
            self._last_read = t
            self._st["last_read"] = t
        self._st.update({"last_op": t, "sess_ops": int(self._st.get("sess_ops", 0)) + 1})
        self._save()

    def _human(self, write):
        """按"人在网页上点"的节奏加料：慢热、偶尔看结果、连续久了强制歇一下。"""
        now = time.time()
        if now - float(self._st.get("last_op", 0)) > 1800:
            self._st.update({"sess_ops": 0, "sess_start": now})   # 中断超过半小时算新会话
        n = int(self._st.get("sess_ops", 0))

        extra = 0.0
        if n < 4:                                   # 开局慢热，像刚打开页面
            extra += random.uniform(1.2, 2.6)
        if random.random() < 0.10:                  # 每十来个操作停一下，像在看结果
            extra += random.uniform(3.0, 6.5)

        sess_max = int(_envf("PAN123_SESSION_OPS", 60))
        if n >= sess_max:                           # 连续太久不是人干的事
            pause = random.uniform(12, 25)
            sys.stderr.write(f"[节奏] 连续 {n} 个请求，歇 {pause:.0f} 秒再继续\n")
            self._st["sess_ops"] = 0
            return extra + pause
        if write and n > 25:
            extra += 0.4
        return extra

    def _roll_day(self):
        day = time.strftime("%Y-%m-%d")
        if self._st.get("day") != day:
            self._st.update({"day": day, "writes": 0})

    def penalize(self, err):
        """服务端说太快的信号，退避但不进冷却。"""
        time.sleep(min(30, 2 * err))


class WebBackend:
    """网页接口后端：签名 query + 目录缓存 + 预签名分片上传。"""

    def __init__(self):
        self.token = os.environ.get("PAN123_TOKEN")
        if not self.token:
            raise SystemExit("缺少 PAN123_TOKEN（浏览器登录后请求头里的 Bearer 令牌）")
        self._cache, self._ttl = {}, 20
        self.rl = Throttle()

    def _headers(self):
        return {"Authorization": f"Bearer {self.token}", "platform": "web", "app-version": "3",
                "origin": WEB_ROOT, "referer": WEB_ROOT + "/", "User-Agent": UA}

    def _call(self, path, method="GET", query=None, body=None, timeout=120, retries=3, allow=()):
        q = dict(query or {})
        k, v = _sign_pair("/b/api" + path)
        q[k] = v
        url = WEB_BASE + path + "?" + urllib.parse.urlencode(q, quote_via=urllib.parse.quote)
        h = self._headers()
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        last = None
        is_write = method != "GET"
        for attempt in range(retries):
            self.rl.wait(write=is_write)
            req = urllib.request.Request(url, data=data, headers=h, method=method)
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    p = json.loads(r.read() or b"{}")
            except urllib.error.HTTPError as e:
                last = f"{path} HTTP {e.code}: {e.read()[:200].decode('utf-8', 'replace')}"
                if e.code >= 500 and attempt < retries - 1:
                    self.rl.penalize(attempt + 1); continue
                raise SystemExit(last)
            except (urllib.error.URLError, TimeoutError) as e:
                last = f"{path} 网络错误：{e}"
                if attempt < retries - 1:
                    time.sleep(1 + attempt); continue
                raise SystemExit(last)
            if p.get("code") == 401:
                raise SystemExit("令牌已过期（code 401）：让用户重新在浏览器登录，再注入 PAN123_TOKEN")
            if p.get("code") == 11000:
                secs = self.rl.violate(path)
                raise SystemExit(f"触发风控（code 11000）：已进入 {secs} 秒冷却，节奏已自动降档。"
                                 "去网页端人工过一次验证再回来；冷却期内所有命令会直接拒绝发请求。")
            if p.get("code") not in allow:
                die_on_error(p, path)
            return p
        raise SystemExit(str(last))

    def _drop(self):
        self._cache.clear()

    def list_dir(self, parent_id, trashed=False, fresh=False):
        key = (parent_id or 0, bool(trashed))
        if not fresh and not trashed and key in self._cache:
            ts, val = self._cache[key]
            if time.time() - ts < self._ttl:
                return val
        out, nxt, guard, seen = [], "0", 0, set()
        while True:
            q = {"driveId": 0, "limit": 100, "next": nxt, "orderBy": "file_id",
                 "orderDirection": "desc", "parentFileId": parent_id or 0,
                 "trashed": "true" if trashed else "false", "SearchData": "", "Page": 1,
                 "OnlyLookAbnormalFile": "0", "event": "homeListFile",
                 "operateType": "4", "inDirectSpace": "false"}
            d = self._call("/file/list/new", "GET", q).get("data") or {}
            page = d.get("InfoList") or []
            new = [i for i in page if i.get("FileId") not in seen]
            for i in new:
                seen.add(i.get("FileId"))
            out.extend(new)
            nxt = str(d.get("Next") or "0")
            guard += 1
            if not new or nxt in ("0", "-1", "") or guard > 60:
                break
        if not trashed:
            self._cache[key] = (time.time(), out)
        return out

    def resolve(self, path):
        cur = 0
        for part in [p for p in path.strip().split("/") if p]:
            hit = next((x for x in self.list_dir(cur) if x.get("FileName") == part), None)
            if not hit:
                raise SystemExit(f"路径不存在：{path}")
            if hit.get("Type") != 1:
                raise SystemExit(f"不是目录：{part}")
            cur = hit["FileId"]
        return cur

    def _obj(self, path):
        parts = [p for p in path.strip("/").split("/") if p]
        if not parts:
            raise SystemExit("不能对根目录做这个操作")
        pid = self.resolve("/".join(parts[:-1])) if len(parts) > 1 else 0
        hit = next((x for x in self.list_dir(pid) if x.get("FileName") == parts[-1]), None)
        if not hit:
            raise SystemExit(f"路径不存在：{path}")
        return hit, pid

    # -- 读

    def ls(self, path):
        for it in self.list_dir(self.resolve(path) if path.strip("/") else 0):
            yield {"fileId": it["FileId"], "name": it["FileName"], "isDir": it.get("Type") == 1,
                   "size": it.get("Size", 0), "updateAt": it.get("UpdateAt")}

    def _trash_raw(self):
        # 回收站必须用网页同一套参数，否则拿到的是另一份（缓存/过期的）列表
        q = {"driveId": 0, "limit": 100, "next": "0", "orderBy": "trashed_at",
             "orderDirection": "desc", "parentFileId": 0, "trashed": "true", "Page": 1,
             "event": "recycleListFile", "operateType": 1, "fileTypes[]": 0}
        out, nxt, seen = [], "0", set()
        while True:
            q["next"] = nxt
            d = self._call("/file/list/new", "GET", q).get("data") or {}
            for i in (d.get("InfoList") or []):
                if i.get("FileId") not in seen:
                    seen.add(i["FileId"])
                    out.append(i)
            nxt = str(d.get("Next") or "0")
            if nxt in ("0", "-1", ""):
                return out

    def trashed(self):
        for it in self._trash_raw():
            yield {"fileId": it["FileId"], "name": it["FileName"], "isDir": it.get("Type") == 1,
                   "size": it.get("Size", 0), "updateAt": it.get("TrashedAt") or it.get("UpdateAt")}

    def du(self, path):
        stack, total, files = [self.resolve(path) if path.strip("/") else 0], 0, 0
        while stack:
            cur = stack.pop()
            for it in self.list_dir(cur):
                if it.get("Type") == 1:
                    stack.append(it["FileId"])
                else:
                    total += it.get("Size") or 0
                    files += 1
        return total, files

    # -- 写（每个写操作后清缓存，避免读到旧目录）

    def mkdir(self, path):
        parts = [p for p in path.strip("/").split("/") if p]
        if not parts:
            raise SystemExit("路径为空")
        cur = 0
        for part in parts:
            hit = next((x for x in self.list_dir(cur) if x.get("FileName") == part), None)
            if hit:
                if hit.get("Type") != 1:
                    raise SystemExit(f"已存在同名文件：{part}")
                cur = hit["FileId"]
                continue
            self._call("/file/upload_request", "POST",
                       body={"driveId": 0, "etag": "", "fileName": part,
                             "parentFileId": cur, "size": 0, "type": 1})
            self._drop()
            hit = next((x for x in self.list_dir(cur, fresh=True) if x.get("FileName") == part), None)
            if not hit:
                raise SystemExit(f"建目录失败：{part}")
            cur = hit["FileId"]
        return f"已创建 {path}（含缺失的上级目录）"

    def rename(self, path, new_name):
        it, _ = self._obj(path)
        self._call("/file/rename", "POST",
                   body={"driveId": 0, "fileId": it["FileId"], "fileName": new_name})
        self._drop()
        return f"已改名：{path} → {new_name}"

    def mv(self, src, dst):
        it, sp = self._obj(src)
        dparts = [p for p in dst.strip("/").split("/") if p]
        dp = self.resolve("/".join(dparts[:-1])) if len(dparts) > 1 else 0
        if dp != sp:
            self._call("/file/mod_pid", "POST",
                       body={"fileIdList": [{"FileId": it["FileId"]}], "parentFileId": dp})
        if dparts[-1] != it["FileName"]:
            self._call("/file/rename", "POST",
                       body={"driveId": 0, "fileId": it["FileId"], "fileName": dparts[-1]})
        self._drop()
        return f"已移动：{src} → {dst}"

    def rm(self, path):
        it, _ = self._obj(path)
        self._call("/file/trash", "POST",
                   body={"driveId": 0, "operation": True, "fileTrashInfoList": [it]})
        self._drop()
        return f"已移入回收站 {path}"

    def restore(self, src_path):
        name = src_path.strip("/").split("/")[-1]
        it = next((x for x in self._trash_raw() if x.get("FileName") == name), None)
        if not it:
            raise SystemExit(f"回收站里没有 {name}")
        self._call("/file/trash", "POST",
                   body={"driveId": 0, "operation": False, "fileTrashInfoList": [it]})
        self._drop()
        return f"已还原 {name} 到根目录（原父目录被删过的话会静默失败）"

    def purge(self, path, gap=None):
        # 网页“彻底删除”的真实请求体：fileIdList(小写 fileId) + event=recycleDelete
        name = path.strip("/").split("/")[-1]
        cands = [x for x in self._trash_raw() if x.get("FileName") == name]
        if not cands:
            raise SystemExit(f"回收站里没有 {name}")
        fid = cands[0]["FileId"]
        r = self._call("/file/delete", "POST", allow=(7301,),
                       body={"fileIdList": [{"fileId": fid}], "event": "recycleDelete",
                             "operatePlace": 1, "RequestSource": None})
        for _ in range(8):
            time.sleep(2)
            if not any(x["FileId"] == fid for x in self._trash_raw()):
                self._drop()
                return f"已彻底删除 {name}（回执 code={r.get('code')}，是受理不是报错）"
        raise SystemExit(f"{name} 已提交，但 16 秒后仍在回收站，别当成功")

    def purge_ids(self, ids):
        ids = list(ids)
        if not ids:
            return 0
        self._call("/file/delete", "POST", allow=(7301,),
                   body={"fileIdList": [{"fileId": i} for i in ids], "event": "recycleDelete",
                         "operatePlace": 1, "RequestSource": None})
        left = set(ids)
        for _ in range(12):
            time.sleep(2)
            left = set(ids) & {x["FileId"] for x in self._trash_raw()}
            if not left:
                self._drop()
                return len(ids)
        raise SystemExit(f"提交了，但 24 秒后还有 {len(left)} 项在回收站，别当成功")

    @staticmethod
    def _ts(s):
        return str(s or "").replace("T", " ")[:19]

    def old_trash(self, days):
        cut = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
        return [x for x in self._trash_raw()
                if self._ts(x.get("TrashedAt")) and self._ts(x.get("TrashedAt")) < cut]

    def purge_old(self, days, dry_run=False):
        cands = self.old_trash(days)
        if not cands:
            return f"回收站里没有超过 {days} 天的对象"
        names = "、".join(x["FileName"] for x in cands[:6])
        total = sum(int(x.get("Size") or 0) for x in cands)
        if dry_run:
            return f"试运行：{len(cands)} 项 / {self._human(total)} 超过 {days} 天，将彻底删除：{names}"
        n = self.purge_ids([x["FileId"] for x in cands])
        return f"已彻底删除 {n} 项（{self._human(total)}，超过 {days} 天）：{names}"

    # -- 全局搜索（服务端 SearchData，支持文件名片段）

    def search(self, kw, limit=50):
        out, nxt, guard = [], "0", 0
        while True:
            d = self._call("/file/list/new", "GET",
                           query={"driveId": 0, "limit": 100, "next": nxt, "orderBy": "file_id",
                                  "orderDirection": "desc", "parentFileId": 0, "trashed": "false",
                                  "SearchData": kw, "Page": 1, "OnlyLookAbnormalFile": "0",
                                  "event": "homeListFile", "operateType": "4",
                                  "inDirectSpace": "false"}).get("data") or {}
            out.extend(d.get("InfoList") or [])
            nxt = str(d.get("Next") or "-1")
            guard += 1
            if nxt in ("-1", "0", "") or len(out) >= limit or guard > 10:
                break
        return out[:limit]

    @staticmethod
    def _md5(path):
        h = hashlib.md5()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()

    def put_tree(self, local_dir, remote_dir):
        if not os.path.isdir(local_dir):
            raise SystemExit(f"不是目录：{local_dir}")
        base = remote_dir.rstrip("/") or "/"
        if base != "/":
            try:
                self.resolve(base)
            except SystemExit:
                self.mkdir(base)
                self._drop()
        up = skip = 0
        fails = []
        for root, dirs, files in os.walk(local_dir):
            rel = os.path.relpath(root, local_dir)
            rdir = base if rel == "." else base.rstrip("/") + "/" + rel.replace(os.sep, "/")
            if rel != ".":
                try:
                    self.resolve(rdir)
                except SystemExit:
                    self.mkdir(rdir)
                    self._drop()
            pid = self.resolve(rdir)
            exist = {x["FileName"]: x for x in self.list_dir(pid, fresh=True)}
            for fn in sorted(files):
                lp = os.path.join(root, fn)
                x = exist.get(fn)
                if (x and x.get("Type") == 0 and int(x.get("Size") or 0) == os.path.getsize(lp)
                        and str(x.get("Etag") or "").lower() == self._md5(lp)):
                    skip += 1
                    continue
                try:
                    self.put(lp, rdir.rstrip("/") + "/" + fn)
                    up += 1
                except SystemExit as e:
                    fails.append(f"{rdir}/{fn} → {e}")
        msg = f"上传完成：新增/覆盖 {up} 个，跳过 {skip} 个（大小+MD5 一致），目标 {base}"
        if fails:
            msg += f"；失败 {len(fails)} 个：" + " / ".join(fails[:4])
        return msg

    def get_tree(self, remote_dir, local_dir):
        base = remote_dir.rstrip("/") or "/"
        pid = self.resolve(base) if base != "/" else 0
        os.makedirs(local_dir, exist_ok=True)
        got, skip, fails = 0, 0, []
        stack = [(pid, local_dir, base)]
        while stack:
            cur, ldir, rpath = stack.pop()
            for x in self.list_dir(cur, fresh=True):
                rp = rpath.rstrip("/") + "/" + x["FileName"]
                if x.get("Type") == 1:
                    sub = os.path.join(ldir, x["FileName"])
                    os.makedirs(sub, exist_ok=True)
                    stack.append((x["FileId"], sub, rp))
                else:
                    lp = os.path.join(ldir, x["FileName"])
                    if os.path.exists(lp) and os.path.getsize(lp) == int(x.get("Size") or 0):
                        skip += 1
                        continue
                    try:
                        self.get(rp, lp)
                        got += 1
                    except SystemExit as e:
                        fails.append(f"{rp} → {e}")
        msg = f"下载完成：{got} 个，跳过已存在 {skip} 个，目录 {local_dir}"
        if fails:
            msg += f"；失败 {len(fails)} 个：" + " / ".join(fails[:4])
        return msg

    # -- 直链 / 下载

    def link(self, path):
        it = self._obj(path)[0]
        d = self._call("/file/download_info", "POST",
                       body={"driveId": 0, "etag": it.get("Etag") or "", "fileId": it["FileId"],
                             "fileName": it["FileName"], "s3keyFlag": it.get("S3KeyFlag") or "",
                             "size": it.get("Size", 0), "type": it.get("Type", 0)}).get("data") or {}
        url = d.get("DownloadUrl") or ""
        if not url:
            raise SystemExit("未取到直链：Etag 为空或直链流量不足")
        p = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("params")
        if p:
            inner = base64.b64decode(p[0] + "=" * (-len(p[0]) % 4)).decode("utf-8", "replace")
            if inner.startswith("http"):
                url = inner

        return self._real_url(url)

    def _real_url(self, url):
        """download-v2 中转页 → 真实 CDN 地址（要带 Referer，否则 403）。"""
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        op = urllib.request.build_opener(NoRedirect)
        req = urllib.request.Request(url, headers={"Referer": WEB_ROOT + "/", "User-Agent": UA,
                                                   "Range": "bytes=0-0"})
        try:
            with op.open(req, timeout=30) as r:
                body = r.read(4096)
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 303, 307, 308):
                return e.headers.get("location") or url
            if e.code in (206, 416):
                return url
            raise SystemExit(f"取直链 HTTP {e.code}")
        try:
            j = json.loads(body)
            if isinstance(j, dict) and (j.get("data") or {}).get("redirect_url"):
                return j["data"]["redirect_url"]
        except Exception:
            pass
        return url

    @staticmethod
    def _open_download(url):
        """直链可能回 JSON 中间页（data.redirect_url），最多解 3 层。"""
        for _ in range(3):
            req = urllib.request.Request(url, headers={"Referer": WEB_ROOT + "/", "User-Agent": UA})
            r = urllib.request.urlopen(req, timeout=600)
            ctype = (r.headers.get("Content-Type") or "").lower()
            if "json" not in ctype:
                return r
            body = r.read()
            r.close()
            try:
                j = json.loads(body or b"{}")
            except Exception:
                raise SystemExit("直链返回了非 JSON 的中间页，无法解析")
            url = ((j.get("data") or {}) if isinstance(j, dict) else {}).get("redirect_url")
            if not url:
                raise SystemExit("直链返回 JSON 但没有 redirect_url")
        raise SystemExit("直链重定向层数过多")

    def get(self, remote, local, threads=4):
        it = self._obj(remote)[0]
        url = self.link(remote)
        size = it.get("Size") or 0
        if threads and threads > 1 and size >= 8 << 20:
            return self._get_parallel(url, size, local, threads)
        tmp = local + ".part"
        got, last_pct = 0, -5
        r = self._open_download(url)
        try:
            with open(tmp, "wb") as f:
                while True:
                    chunk = r.read(1 << 16)
                    if not chunk:
                        break
                    f.write(chunk)
                    got += len(chunk)
                    if size:
                        pct = got * 100 // size
                        if pct >= last_pct + 5:
                            last_pct = pct
                            print(f"  下载 {pct}%  {got:,}/{size:,}", file=sys.stderr)
        finally:
            r.close()
        if size and got != size:
            os.remove(tmp)
            raise SystemExit(f"大小不一致：本地 {got:,} / 远端 {size:,}")
        os.replace(tmp, local)
        if size and got != size:
            raise SystemExit(f"大小不一致：本地 {got:,} / 远端 {size:,}")
        return f"已下载 {remote} → {local}（{got:,} 字节）"

    def share(self, path, days, pwd=""):
        # 网页接口是 /share/create：fileIdList 必须是逗号分隔字符串，expiration 是 ISO8601
        it = self._obj(path)[0]
        exp = (datetime.now(timezone(timedelta(hours=8))) + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S+08:00")
        p = self._call("/share/create", "POST",
                       body={"driveId": 0, "fileIdList": str(it["FileId"]),
                             "shareName": it["FileName"], "expiration": exp,
                             "sharePwd": pwd, "fileNum": 1, "event": "shareCreate",
                             "operatePlace": 2, "shareModality": 2})
        d = p.get("data") or {}
        links = ((d.get("shareLinkList") or {}).get("list") or [])
        if links:
            return links[0] + (f"?pwd={pwd}" if pwd else "")
        return d.get("ShareUrl") or d.get("shareUrl") or d

    # -- 信息 / 收藏 / 复制 / 分类 / 清空回收站 / 批量直链

    def info(self, path):
        it = self._obj(path)[0]
        d = self._call("/file/info", "POST",
                       body={"fileIdList": [{"fileId": it["FileId"]}]}).get("data") or {}
        info = (d.get("infoList") or [{}])[0]
        chain = []
        try:
            chain = self._call("/file/get_path", "POST", body={"fileId": it["FileId"]}).get("data") or []
        except SystemExit:
            pass
        names = [c.get("FileName", "") for c in chain] + [info.get("FileName") or it["FileName"]]
        return {
            "路径": "/" + "/".join(names),
            "FileId": info.get("FileId", it["FileId"]),
            "类型": "目录" if info.get("Type", it.get("Type")) == 1 else "文件",
            "大小": info.get("Size", it.get("Size", 0)),
            "Etag": info.get("Etag", ""),
            "分类": info.get("Category"),
            "创建": info.get("CreateAt"),
            "修改": info.get("UpdateAt"),
            "可直链": info.get("DirectLink") if "DirectLink" in info else None,
        }

    def star(self, path, on=True):
        it = self._obj(path)[0]
        self._call("/restful/goapi/v1/file/starred", "POST",
                   body={"fileIdList": [it["FileId"]], "starredStatus": 255 if on else 1})
        return f"已{'收藏' if on else '取消收藏'}：{it['FileName']}"

    def stars(self, limit=100):
        d = self._call("/restful/goapi/v1/file/starred/list", "GET",
                       query={"Limit": limit, "Next": 0, "Page": 1, "DriveId": 0}).get("data") or {}
        return [{"名称": x.get("fileName"), "FileId": x.get("fileId"),
                 "大小": x.get("fileSize", 0), "父目录": x.get("parentFileId")}
                for x in (d.get("starredFileInfos") or [])]

    def copy(self, srcs, dst_path):
        dst = self.resolve(dst_path)
        items = []
        for s in srcs:
            it = self._obj(s)[0]
            items.append({"FileId": it["FileId"], "FileName": it["FileName"],
                          "Type": it.get("Type", 0), "Size": it.get("Size", 0)})
        d = self._call("/restful/goapi/v1/file/copy/async", "POST",
                       body={"fileList": items, "targetFileId": dst}).get("data") or {}
        task = d.get("taskId") or 0
        for _ in range(30):
            time.sleep(2)
            t = self._call("/restful/goapi/v1/file/copy/task", "GET",
                           query={"taskId": task}).get("data") or {}
            if t.get("status") == 2:
                break
        names = [i["FileName"] for i in items]
        seen = {x["FileName"] for x in self.list_dir(dst, fresh=True)}
        ok = [n for n in names if n in seen]
        self._drop()
        miss = [n for n in names if n not in seen]
        if miss:
            return f"已复制 {len(ok)}/{len(names)} 个到 {dst_path}；未出现：{', '.join(miss)}"
        return f"已复制 {len(ok)} 个对象到 {dst_path}：{', '.join(ok)}"

    CAT_KINDS = {"视频": 1, "图片": 2, "文档": 3, "音频": 4, "其他": 5}

    def cat(self, kind, limit=100):
        c = self.CAT_KINDS.get(kind)
        if c is None:
            try:
                c = int(kind)
            except ValueError:
                raise SystemExit("分类只能是 1视频/2图片/3文档/4音频/5其他")
        d = self._call("/restful/goapi/v1/file/category/list-by-type", "GET",
                       query={"DriveId": 0, "Limit": limit, "Next": 0, "Page": 1, "Category": c,
                              "OrderBy": "file_name", "OrderDirection": "asc",
                              "Trashed": "false", "DateGranularity": 1}).get("data") or {}
        return [{"名称": x.get("FileName"), "大小": x.get("Size", 0), "FileId": x.get("FileId")}
                for x in (d.get("list") or [])]

    def clear_trash(self):
        r = self._call("/file/trash_delete_all", "POST", body={"driveId": 0}, allow=(7301,))
        return f"已请求清空回收站（回执 code={r.get('code')}，7301=受理，空间稍后释放）"

    def batch_link(self, paths):
        items = [self._obj(p)[0] for p in paths]
        d = self._call("/file/batch_download_info", "POST",
                       body={"fileIdList": [{"fileId": i["FileId"]} for i in items],
                             "driveId": 0}).get("data") or {}
        url = d.get("DownloadUrl") or ""
        if not url:
            raise SystemExit("未取到批量直链：" + json.dumps(d, ensure_ascii=False)[:200])
        p = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("params")
        if p:
            inner = base64.b64decode(p[0] + "=" * (-len(p[0]) % 4)).decode("utf-8", "replace")
            if inner.startswith("http"):
                url = inner
        return self._real_url(url)

    # -- 账号信息（全部字段都在 /user/info，别再猜）

    @staticmethod
    def _mask(s):
        s = str(s or "")
        if len(s) >= 11 and s.isdigit():
            return s[:3] + "****" + s[-4:]
        if len(s) > 6:
            return s[:2] + "****" + s[-2:]
        return s

    @staticmethod
    def _human(n):
        n = float(n or 0)
        for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
            if n < 1024 or unit == "PB":
                return f"{n:,.2f} {unit}" if unit != "B" else f"{int(n)} B"
            n /= 1024

    def _userinfo(self):
        return self._call("/user/info", "GET").get("data") or {}

    def account(self):
        d = self._userinfo()
        return {
            "昵称": self._mask(d.get("Nickname")),
            "UID": self._mask(d.get("UID")),
            "注册时间": d.get("CreateAt"),
            "实名": bool(d.get("IsAuthentication")),
            "绑定微信": bool(d.get("BindWechat")),
            "会员等级": d.get("VipLevel"),
            "会员到期": d.get("VipExpire"),
            "连续包月": bool(d.get("ContinuousPayment")),
            "免广告权益": d.get("BuyRemoveAds"),
            "开发者权益": bool(d.get("IsDeveloperEquity")),
            "空间总量": self._human(d.get("SpacePermanent")),
            "空间已用": self._human(d.get("SpaceUsed")),
            "直链流量余量": self._human(d.get("DirectTraffic")),
            "分享流量余量": self._human(d.get("ShareTraffic")),
            "文件数": d.get("FileCount"),
        }

    def quota(self):
        d = self._userinfo()
        tot = d.get("SpacePermanent") or 0
        used = d.get("SpaceUsed") or 0
        pct = (used / tot * 100) if tot else 0
        return {"总量": self._human(tot), "已用": self._human(used), "剩余": self._human(tot - used),
                "占比": f"{pct:.2f}%", "临时空间": self._human(d.get("SpaceTemp")),
                "临时空间到期": d.get("SpaceTempExpr"), "文件数": d.get("FileCount"),
                "直链流量余量": self._human(d.get("DirectTraffic")),
                "分享流量余量": self._human(d.get("ShareTraffic"))}

    def vip(self):
        d = self._userinfo()
        return {"是会员": bool(d.get("VipLevel")), "等级": d.get("VipLevel"),
                "到期": d.get("VipExpire"), "连续包月": bool(d.get("ContinuousPayment")),
                "免广告权益": d.get("BuyRemoveAds"), "开发者权益": bool(d.get("IsDeveloperEquity")),
                "明细": d.get("UserVipDetailInfos") or []}

    def benefits(self):
        d = self._call("/user/benefit", "GET").get("data") or {}
        rows = d.get("benefitList") or d.get("list") or []
        return [{"类型": x.get("benefitType"), "内容": x.get("desc"),
                 "开始": x.get("startTime"), "结束": x.get("endTime"),
                 "来源": x.get("sourceType"), "生效": x.get("isEffect")} for x in rows]

    def webdav(self):
        d = self._call("/restful/goapi/v1/webdav/account/list", "GET").get("data") or {}
        return {"服务器": d.get("serverAddress"), "绑定手机": self._mask(d.get("passport")),
                "已建账号": [{"用户名": self._mask(a.get("username") or a.get("Username")),
                               "创建": a.get("createAt") or a.get("CreateAt")}
                              for a in (d.get("list") or [])]}

    def auth_apps(self):
        d = self._call("/restful/goapi/v1/oauth2/app_permission/list", "GET",
                       query={"Page": 1, "PageSize": 50}).get("data") or {}
        rows = d.get("oauthAppPermissionInfos") or d.get("list") or []
        return [{"应用": x.get("appName") or x.get("AppName"),
                 "标识": (str(x.get("appId") or x.get("AppId") or "")[:8] + "…"),
                 "授权于": self._ts(x.get("createAt") or x.get("CreateAt"))} for x in rows]

    @staticmethod
    def _ts(v):
        if isinstance(v, (int, float)) and v > 1e9:
            return datetime.fromtimestamp(v, timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
        return v

    def renew(self):
        d = self._call("/user/token_delay", "POST", body={}).get("data") or {}
        return f"网页令牌已续约，剩余有效期约 {d.get('expire_sec') or d.get('ExpireSec')} 秒"

    # -- 分享管理（/share/list 用小写参数，创建用 ISO 时间）

    def shares(self, limit=50):
        d = self._call("/share/list", "GET",
                       query={"limit": limit, "next": 0, "orderBy": "share_id",
                              "orderDirection": "desc"}).get("data") or {}
        return [{"ShareId": x.get("ShareId"), "名称": x.get("ShareName"),
                 "到期": x.get("Expiration"), "文件数": x.get("FileNum"),
                 "浏览量": x.get("DownloadCount"), "状态": x.get("Status")}
                for x in (d.get("InfoList") or [])], d.get("Total")

    def unshare(self, share_id):
        r = self._call("/share/delete", "POST",
                       body={"driveId": 0, "shareInfoList": [{"shareId": int(share_id)}],
                             "isPayShare": 0, "event": "shareCancel", "operatePlace": 2})
        return f"已取消分享 {share_id}（code={r.get('code')}）"

    # -- 解析别人的分享并转存：share/get → copy/save → copy/save/get

    @staticmethod
    def share_key(link):
        s = str(link).strip()
        m = re.search(r"[?&#]pwd=([A-Za-z0-9]+)", s)
        m2 = re.search(r"/sk=([A-Za-z0-9_-]+)", s) or re.search(r"[?&]sk=([A-Za-z0-9_-]+)", s)
        if m2:
            return m2.group(1)
        m3 = re.search(r"/(?:123pan|s)/([A-Za-z0-9_-]+)", s)
        if m3:
            return m3.group(1)
        if re.fullmatch(r"[A-Za-z0-9_-]{6,}", s):
            return s
        raise SystemExit("看不懂这个分享链接，把完整的 https://... 粘过来")

    @staticmethod
    def link_pwd(link):
        m = re.search(r"[?&#]pwd=([A-Za-z0-9]+)", str(link))
        return m.group(1) if m else ""

    def _share_page(self, key, pid=0, pwd=""):
        d, nxt, guard = {}, "0", 0
        while True:
            d = self._call("/share/get", "GET",
                           query={"limit": 100, "next": nxt, "orderBy": "file_name",
                                  "orderDirection": "asc", "shareKey": key, "ParentFileId": pid,
                                  "Page": 1, "operateType": 1, "OrderId": "",
                                  "SharePwd": pwd}).get("data") or {}
            if d.get("Expired"):
                raise SystemExit("分享已失效或被取消")
            rows = d.get("InfoList") or []
            nxt = str(d.get("Next") or "-1")
            guard += 1
            yield rows, d
            if nxt in ("-1", "0", "") or guard > 20:
                break

    def share_info(self, link, pwd="", depth=0):
        key = self.share_key(link)
        pwd = pwd or self.link_pwd(link)
        try:
            pages = list(self._share_page(key, 0, pwd))
        except SystemExit as e:
            if "5103" in str(e):
                raise SystemExit("这条分享需要提取码：加 --pwd 或把带 pwd= 的链接一起粘过来")
            raise
        rows = [x for page, _ in pages for x in page]
        meta = pages[0][1] if pages else {}

        def flat(items):
            return [{"名称": x.get("FileName"), "FileId": x.get("FileId"), "大小": x.get("Size", 0),
                     "类型": "目录" if x.get("Type") == 1 else "文件"} for x in items]

        def tree(items, level):
            out = []
            for x in items:
                node = {"名称": x.get("FileName"), "FileId": x.get("FileId"),
                        "大小": x.get("Size", 0), "类型": "目录" if x.get("Type") == 1 else "文件"}
                if x.get("Type") == 1 and level > 0:
                    child = [c for page, _ in self._share_page(key, x["FileId"], pwd) for c in page]
                    node["子项"] = tree(child, level - 1)
                out.append(node)
            return out

        return key, meta, flat(rows), (tree(rows, depth - 1) if depth > 0 else None)

    @staticmethod
    def _size_sum(rows):
        return sum(int(x.get("大小") or 0) for x in rows)

    def save_share(self, link, out_path="/", pwd="", only=None, dry_run=False, chunk=40):
        key, meta, rows, _ = self.share_info(link, pwd)
        if only:
            rows = [x for x in rows if only.lower() in str(x["名称"]).lower()]
        if not rows:
            raise SystemExit("没有可转存的条目")
        total = self._size_sum(rows)
        d = self._userinfo()
        free = (d.get("SpacePermanent") or 0) - (d.get("SpaceUsed") or 0)
        if total and total > free:
            raise SystemExit(f"空间不够：要 {self._human(total)}，只剩 {self._human(free)}")
        names = "、".join(x["名称"] for x in rows[:6])
        if dry_run:
            try:
                self.resolve(out_path)
                dst_ok = "目标目录存在"
            except SystemExit:
                dst_ok = "目标目录不存在，实跑会先报错（先 mkdir）"
            return f"试运行（{dst_ok}）：{len(rows)} 项 / {self._human(total)} / 目标 {out_path} / {names}"
        dst = self.resolve(out_path)
        done, moved_names = 0, []
        for i in range(0, len(rows), chunk):
            part = rows[i:i + chunk]
            before = {x.get("FileId") for x in self.list_dir(0, fresh=True)}
            r = self._call("/restful/goapi/v1/file/copy/save", "POST",
                           body={"shareKey": key, "fileList": [{"FileId": x["FileId"]} for x in part],
                                 "parentFileId": dst, "sharePwd": pwd or self.link_pwd(link)}).get("data") or {}
            tid = r.get("taskID") or r.get("taskId")
            if not tid:
                raise SystemExit(f"第 {i // chunk + 1} 批转存没有返回 taskID")
            status = None
            for _ in range(40):
                t = self._call("/restful/goapi/v1/file/copy/save/get", "GET",
                               query={"taskID": tid}).get("data") or {}
                if t.get("errorCode"):
                    raise SystemExit(f"转存失败：{t.get('reason') or t.get('errorCode')}")
                status = t.get("status")
                if status == 2:
                    break
                time.sleep(1.5)
            self._drop()
            landed = [x for x in self.list_dir(0, fresh=True) if x.get("FileId") not in before]
            if not landed:
                raise SystemExit(f"第 {i // chunk + 1} 批 status={status}，根目录没有新文件，别当成功")
            if dst:
                self._call("/file/mod_pid", "POST",
                           body={"fileIdList": [{"FileId": x["FileId"]} for x in landed],
                                 "parentFileId": dst})
                self._drop()
                after = {x.get("FileId"): x for x in self.list_dir(dst, fresh=True)}
                got = [after[x["FileId"]]["FileName"] for x in landed if x["FileId"] in after]
            else:
                got = [x["FileName"] for x in landed]
            if not got:
                raise SystemExit(f"第 {i // chunk + 1} 批移到 {out_path} 后找不到新文件，别当成功")
            done += len(got)
            moved_names.extend(got)
        return f"已转存 {done} 项（{self._human(total)}）到 {out_path}：" + "、".join(moved_names[:6])

    # -- 在线解压：list(taskType=1) → uncompress → status(taskType=2)

    def _archive_entries(self, fid, password=""):
        d = self._call("/restful/goapi/v1/archive/file/list", "GET",
                       query={"fileId": fid, "password": password}).get("data") or {}
        if d.get("list"):
            return d["list"], d.get("taskId") or 0
        tid = d.get("taskId")
        if not tid:
            return [], 0
        for _ in range(20):
            s = self._call("/restful/goapi/v1/archive/file/status", "GET",
                           query={"taskId": tid, "fileId": fid, "taskType": 1}).get("data") or {}
            if s.get("errCode"):
                raise SystemExit(f"解压列表失败：{s.get('errMsg') or s.get('errCode')}")
            if s.get("list"):
                return s["list"], tid
            time.sleep(1.2)
        raise SystemExit("压缩包列表一直为空：可能不是支持的压缩格式，或文件太大还在解析")

    @staticmethod
    def _flatten_entries(rows):
        out = []
        for r in rows or []:
            out.append(r)
            if r.get("childFiles"):
                out.extend(WebBackend._flatten_entries(r["childFiles"]))
        return out

    def unzip(self, path, only=None, out_path=None, password=""):
        it = self._obj(path)[0]
        fid = it["FileId"]
        rows, ltid = self._archive_entries(fid, password)
        entries = self._flatten_entries(rows)
        if not entries:
            raise SystemExit("压缩包里没有可列出的条目")
        targets = [e for e in entries if e.get("fileType") == 0]
        if only:
            targets = [e for e in targets if only.lower() in str(e.get("filePath") or e.get("fileName") or "").lower()]
        if not targets:
            raise SystemExit(f"没有匹配 “{only}” 的文件")
        dst_id = self.resolve(out_path) if out_path else it.get("ParentFileId") or 0
        body = {"fileId": fid, "targetFileId": dst_id, "password": password, "taskId": ltid,
                "list": [{"fontId": e.get("fontId"), "fileName": e.get("fileName"),
                          "filePath": e.get("filePath")} for e in targets]}
        r = self._call("/restful/goapi/v1/archive/file/uncompress", "POST", body=body).get("data") or {}
        tid = r.get("taskId")
        if not tid:
            raise SystemExit("解压请求没有返回 taskId")
        state = None
        for _ in range(30):
            s = self._call("/restful/goapi/v1/archive/file/status", "GET",
                           query={"taskId": tid, "fileId": fid, "taskType": 2}).get("data") or {}
            if s.get("errCode"):
                raise SystemExit(f"解压失败：{s.get('errMsg') or s.get('errCode')}")
            state = s.get("state")
            if state == 1:
                break
            time.sleep(1.5)
        self._drop()
        return f"已解压 {len(targets)} 个文件到 {out_path or '压缩包所在目录'}（task={tid}）"

    # -- 其它只读能力

    def videos(self, limit=30, parent="/"):
        pid = self.resolve(parent) if parent not in (None, "/", "") else 0
        d = self._call("/file/video/play/list", "GET",
                       query={"ParentFileId": pid, "Page": 1, "PageSize": limit}).get("data") or {}
        return d.get("file_infos") or [], d.get("count")

    def messages(self):
        n = self._call("/notice/new", "GET").get("data") or {}
        a = self._call("/notice/announcement", "GET").get("data") or {}
        txt = re.sub(r"<[^>]+>", "", str(a.get("content") or ""))
        txt = re.sub(r"data:image/[^\"']+", "", txt)
        txt = " ".join(txt.split())[:300]
        return {"未读": n.get("count"), "公告标题": a.get("title"), "公告摘要": txt,
                "时间": a.get("send_time"), "链接": a.get("link")}

    def cdn(self):
        d = self._call("/cdn-link/my-info", "GET").get("data") or {}

        def cap(v):
            return "不限" if v in (0, None) else self._human(v)

        return {"直链余量": self._human(d.get("balanceBytes")),
                "其中赠送": self._human(d.get("balanceBytesGive")),
                "其中购买": self._human(d.get("balanceBytesBuy")),
                "本月已用": self._human(d.get("thisMonthBytes")),
                "昨日流量": self._human(d.get("yesterdayBytes")),
                "昨日次数": d.get("yesterdayCount"),
                "日流量上限": cap(d.get("dailyTrafficLimit")),
                "日IP流量上限": cap(d.get("dailyIPTrafficLimit"))}

    def sync(self):
        d = self._call("/restful/goapi/v1/sync-disk/traffic", "GET").get("data") or {}
        total = int(d.get("total") or 0)
        used = int(d.get("useTraffic") or 0)
        return {"同步盘总量": self._human(total), "已用": self._human(used),
                "剩余": self._human(max(0, total - used))}

    def tools(self):
        d = self._call("/restful/goapi/v1/tool/center/info", "GET").get("data") or {}
        rows = []
        for mod in d.get("list") or []:
            for t in mod.get("toolItems") or []:
                rows.append({"模块": mod.get("moduleName"), "工具": t.get("toolName"),
                             "路径": t.get("path"), "角标": t.get("tooltip")})
        return rows

    def cdn_auth(self):
        a = self._call("/cdn-link/auth", "GET").get("data") or {}
        b = self._call("/cdn-link/banner-text", "GET").get("data") or {}
        key = str(a.get("key") or "")
        return {"直链鉴权": "已开启" if a.get("open") else "未开启",
                "鉴权Key": (key[:4] + "…" + key[-4:]) if len(key) > 8 else ("已设置" if key else "无"),
                "域名提示": b.get("text")}

    OFF_ST = {0: "排队", 1: "下载中", 2: "已完成", 3: "失败"}

    def offline_config(self):
        d = self._call("/config/get", "POST", body={"business_key": "OfflineDownload"}).get("data") or {}
        return d.get("OfflineDownload") or {}

    def offline_list(self, page=1, size=20):
        d = self._call("/offline_download/task/list", "POST",
                       body={"current_page": page, "page_size": size, "status_arr": []}).get("data") or {}
        rows = []
        for x in d.get("list") or []:
            rows.append({"task_id": x.get("task_id"), "名称": x.get("name"),
                         "状态": self.OFF_ST.get(x.get("status"), x.get("status")),
                         "大小": self._human(x.get("size")),
                         "进度": f"{x.get('progress') or 0}%",
                         "类型": x.get("type"), "落点": x.get("upload_name"),
                         "失败原因": x.get("fail_reason")})
        return rows, d.get("total"), d.get("has_run")

    def offline_status(self, tid):
        d = self._call("/offline_download/task/status", "POST", body={"task_id": int(tid)}).get("data") or {}
        return {"状态": self.OFF_ST.get(d.get("status"), d.get("status")),
                "速度": self._human(d.get("speed")) + "/s",
                "已下": self._human(d.get("runningDownloadSize")),
                "总量": self._human(d.get("runningTotalSize")),
                "失败": d.get("isFail")}

    def offline_abort(self, tid):
        self._call("/offline_download/task/abort", "POST", body={"task_id": int(tid)})
        return f"已请求取消任务 {tid}"

    def offline_delete(self, ids):
        self._call("/offline_download/task/delete", "POST", body={"task_ids": [int(i) for i in ids]})
        self._drop()
        return f"已删除 {len(ids)} 个离线下载任务记录"

    def offline_add(self, url, parent=0, name=""):
        rs = [{"url": url, "name": name, "size": 0, "hash": "", "type": "http", "id": 0}]
        try:
            r = self._call("/v2/offline_download/task/submit", "POST",
                           body={"ResourceList": rs, "parentFileId": parent})
        except SystemExit as e:
            if "101206" in str(e):
                return ("服务端拒绝：该功能是「历史会员专属权益」，当前账号不包含——"
                        "接口本身可用，换有该权益的账号即可，脚本不做绕过。")
            raise
        d = r.get("data") or {}
        return f"已提交离线下载：task_id={d.get('task_id') or d.get('task_ids') or d}"

    def usage(self):
        return self._call("/user/legacy-benefit/usage", "GET").get("data") or {}

    def goods(self, gtype=1):
        d = self._call("/v2/goods/info/list", "GET", query={"goods_type": int(gtype)}).get("data") or {}
        return d.get("list") or []

    def recalc(self):
        return self._call("/user/space/recalc/status", "GET").get("data") or {}

    def anomaly(self):
        return {"异常文件数": (self._call("/file/abnormal/count", "GET").get("data") or {}).get("count")}

    def tasks(self):
        return self._call("/task/list", "GET").get("data") or {}

    # -- 上传：upload_request → 预签名分片 → upload_complete/v2

    def _get_parallel(self, url, size, local, threads=4):
        step = max(1, size // threads)
        jobs = []
        for i in range(threads):
            st = i * step
            en = size - 1 if i == threads - 1 else (st + step - 1)
            jobs.append((i, st, en, local + f".part{i}"))
        errs = []

        def work(job):
            i, st, en, tmp = job
            for _ in range(3):
                try:
                    req = urllib.request.Request(url, headers={"Range": f"bytes={st}-{en}",
                                                               "User-Agent": "Mozilla/5.0 Chrome/130"})
                    with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:
                        while True:
                            chunk = r.read(1 << 16)
                            if not chunk:
                                break
                            f.write(chunk)
                    if os.path.getsize(tmp) == en - st + 1:
                        return
                except Exception as e:
                    errs.append(f"片{i}:{e}")
            errs.append(f"片{i}:长度不符")

        with cf.ThreadPoolExecutor(max_workers=threads) as ex:
            list(ex.map(work, jobs))
        if errs:
            for _, _, _, tmp in jobs:
                if os.path.exists(tmp):
                    os.remove(tmp)
            raise SystemExit("分片下载失败：" + " / ".join(errs[:3]))
        tmp_all = local + ".part"
        with open(tmp_all, "wb") as out:
            for _, _, _, tmp in jobs:
                with open(tmp, "rb") as f:
                    shutil.copyfileobj(f, out)
                os.remove(tmp)
        os.replace(tmp_all, local)
        if os.path.getsize(local) != size:
            raise SystemExit(f"分片下载后大小不符：{os.path.getsize(local)} != {size}")
        return f"分片下载完成：{threads} 片 / {self._human(size)} → {local}"

    def put(self, local, remote):
        size = os.path.getsize(local)
        parts = [p for p in remote.strip("/").split("/") if p]
        if not parts:
            raise SystemExit("远端路径为空")
        name = parts[-1]
        pid = self.resolve("/".join(parts[:-1])) if len(parts) > 1 else 0

        h = hashlib.md5()
        with open(local, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        etag = h.hexdigest()

        r = self._call("/file/upload_request", "POST",
                       body={"driveId": 0, "duplicate": 2, "etag": etag, "fileName": name,
                             "parentFileId": pid, "size": size, "type": 0}, timeout=180).get("data") or {}
        if r.get("Reuse"):
            self._drop()
            return f"秒传完成：{remote}（服务端已有相同 Etag 的内容）"
        bucket, key = r["Bucket"], r["Key"]
        upload_id, node = r.get("UploadId") or "", r.get("StorageNode") or ""
        if not upload_id:
            raise SystemExit("upload_request 未返回 uploadId：" + json.dumps(r, ensure_ascii=False)[:300])

        chunk = 16 << 20
        nparts = max(1, -(-size // chunk))

        def fetch_urls(start, end):
            b = {"StorageNode": node, "bucket": bucket, "key": key,
                 "partNumberStart": start, "partNumberEnd": end, "uploadId": upload_id}
            path = "/file/s3_upload_object/auth" if nparts == 1 else "/file/s3_repare_upload_parts_batch"
            d = self._call(path, "POST", body=b, timeout=180).get("data") or {}
            return d.get("presignedUrls") or d.get("PreSignedUrls") or {}

        def put_part(u, idx, off, n):
            time.sleep(random.uniform(0, 0.25))     # 分片起跑错开，别让 8 个连接同时握手
            with open(local, "rb") as f:
                f.seek(off)
                data = f.read(n)
            for attempt in range(3):
                req = urllib.request.Request(
                    u, data=data, method="PUT",
                    headers={"Content-Length": str(len(data)), "User-Agent": UA})
                try:
                    with urllib.request.urlopen(req, timeout=600) as rr:
                        if rr.status == 200:
                            return
                except urllib.error.HTTPError as e:
                    if e.code == 403 and attempt:      # 预签名过期，整批重换地址（由调用方重试）
                        raise SystemExit("预签名已过期，重新上传一次")
                    if e.code < 500 and e.code != 403:
                        raise SystemExit(f"第 {idx} 片 HTTP {e.code}: "
                                         + e.read()[:150].decode("utf-8", "replace"))
                    time.sleep(1 + attempt)
                except (urllib.error.URLError, TimeoutError):
                    time.sleep(1 + attempt)
            raise SystemExit(f"第 {idx} 片重试 3 次仍失败")

        import concurrent.futures as cf
        workers = min(int(os.environ.get("PAN123_UPLOAD_THREADS") or 6), 8)
        batch = 10 if nparts > 1 else 1
        urls = {}
        if nparts == 1:
            urls.update(fetch_urls(1, 2))      # 单片：partNumberEnd 必须是 2
        with cf.ThreadPoolExecutor(max_workers=workers) as pool:
            for s_ in range(1, nparts + 1, batch):
                e_ = min(s_ + batch, nparts + 1)
                if nparts > 1:
                    urls.update(fetch_urls(s_, e_))
                jobs = []
                for i in range(s_, e_):
                    u = urls.get(str(i)) or urls.get(i)
                    if not u:
                        raise SystemExit(f"第 {i} 片没拿到上传地址")
                    jobs.append(pool.submit(put_part, u, i, (i - 1) * chunk,
                                            min(chunk, size - (i - 1) * chunk)))
                for j in jobs:
                    j.result()

        self._call("/file/upload_complete/v2", "POST",
                   body={"StorageNode": node, "bucket": bucket, "fileId": r["FileId"],
                         "fileSize": size, "isMultipart": nparts > 1, "key": key,
                         "uploadId": upload_id}, timeout=180)
        self._drop()
        hit = next((x for x in self.list_dir(pid, fresh=True) if x.get("FileName") == name), None)
        if not hit or (hit.get("Size") or 0) != size:
            raise SystemExit("上传后核对失败：目录里没找到同名文件或大小不符，别当成功")
        return f"已上传 {local} → {remote}（{size:,} 字节，{nparts} 片，md5={etag[:8]}…，已核对大小）"


# ---------- CLI ----------

def emit(items, as_json):
    items = list(items)
    if as_json:
        print(json.dumps(items, ensure_ascii=False, indent=2))
        return
    for it in items:
        kind = "目录" if it["isDir"] else f"{it['size']:,}B"
        print(f"{it['name']}\t{kind}\t{it['updateAt']}")


def main():
    if "--backend" in sys.argv:
        raise SystemExit("已移除 --backend：本技能只保留网页接口（web），直接运行命令即可")
    ap = argparse.ArgumentParser(description="123 云盘账号操作（网页接口，无需付费权益包）")
    ap.add_argument("--json", action="store_true", help="结构化输出")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("ls", "find", "link", "du"):
        p = sub.add_parser(name)
        p.add_argument("target", nargs="?", default="/")
    p = sub.add_parser("trash"); p.add_argument("--days", type=int, default=None, help="只看/清理超过 N 天的对象"); p.add_argument("--purge", action="store_true", help="配合 --days 彻底删除"); p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("mkdir"); p.add_argument("path")
    p = sub.add_parser("rename"); p.add_argument("path"); p.add_argument("new_name")
    p = sub.add_parser("mv"); p.add_argument("src"); p.add_argument("dst")
    p = sub.add_parser("rm"); p.add_argument("path")
    p = sub.add_parser("restore"); p.add_argument("path")
    p = sub.add_parser("purge"); p.add_argument("path")
    p = sub.add_parser("get"); p.add_argument("remote"); p.add_argument("local"); p.add_argument("-r", "--recursive", action="store_true", help="整目录递归下载"); p.add_argument("--threads", type=int, default=4, help="大文件分片并发数，1=单流")
    p = sub.add_parser("put"); p.add_argument("local"); p.add_argument("remote"); p.add_argument("-r", "--recursive", action="store_true", help="整目录递归上传")
    p = sub.add_parser("search"); p.add_argument("kw"); p.add_argument("--limit", type=int, default=50)
    sub.add_parser("sync")
    sub.add_parser("tools")
    sub.add_parser("cdn-auth")
    p = sub.add_parser("offline"); p.add_argument("--page", type=int, default=1); p.add_argument("--size", type=int, default=20)
    p = sub.add_parser("offline-status"); p.add_argument("task_id")
    p = sub.add_parser("offline-abort"); p.add_argument("task_id")
    p = sub.add_parser("offline-del"); p.add_argument("task_ids", help="逗号分隔")
    p = sub.add_parser("offline-add"); p.add_argument("url"); p.add_argument("-o", "--to", default="/")
    p = sub.add_parser("share"); p.add_argument("path"); p.add_argument("--days", type=int, default=7); p.add_argument("--pwd", default="", help="4 位提取码")
    p = sub.add_parser("info"); p.add_argument("path")
    p = sub.add_parser("star"); p.add_argument("path")
    p = sub.add_parser("unstar"); p.add_argument("path")
    p = sub.add_parser("stars"); p.add_argument("--limit", type=int, default=100)
    p = sub.add_parser("copy"); p.add_argument("srcs", nargs="+"); p.add_argument("--to", required=True)
    p = sub.add_parser("cat"); p.add_argument("kind"); p.add_argument("--limit", type=int, default=100)
    sub.add_parser("clear-trash")
    p = sub.add_parser("batch-link"); p.add_argument("paths", nargs="+")
    p = sub.add_parser("backoff", help="查看/清除限速冷却状态")
    p.add_argument("--clear", action="store_true", help="人工验证已通过后清除冷却")
    p = sub.add_parser("shares", help="我的分享列表"); p.add_argument("--limit", type=int, default=50)
    p = sub.add_parser("share-info", help="解析别人的分享链接")
    p.add_argument("link"); p.add_argument("--pwd", default="")
    p.add_argument("--tree", type=int, const=2, nargs="?", default=0, help="展开目录层级，默认 2 层")
    p = sub.add_parser("save", help="把分享的文件转存到自己网盘")
    p.add_argument("link"); p.add_argument("-o", "--to", default="/")
    p.add_argument("--pwd", default=""); p.add_argument("--only", help="只转存名字含该关键词的条目")
    p.add_argument("--dry-run", action="store_true", help="只算体积、列出条目，不真转存")
    p.add_argument("--chunk", type=int, default=40, help="每批转存条数，默认 40")
    p = sub.add_parser("unshare", help="取消分享"); p.add_argument("share_id")
    p = sub.add_parser("unzip", help="在线解压")
    p.add_argument("path"); p.add_argument("--only", help="只解压路径含该关键词的条目")
    p.add_argument("-o", "--out", help="解压到哪个目录，默认压缩包所在目录")
    p.add_argument("--password", default="")
    p = sub.add_parser("videos", help="视频播放列表"); p.add_argument("--limit", type=int, default=30)
    p.add_argument("--parent", default="/", help="在哪个目录下列视频，默认根目录")
    sub.add_parser("msg", help="未读通知 + 公告")
    sub.add_parser("cdn", help="直链流量余额与日限")
    sub.add_parser("usage", help="各项权益用量（WebDAV/相册备份等）")
    p = sub.add_parser("goods", help="商品与价格"); p.add_argument("--type", type=int, default=1)
    sub.add_parser("recalc", help="空间重算任务状态")
    sub.add_parser("anomaly", help="异常文件数")
    sub.add_parser("tasks", help="任务中心")
    for n in ("account", "quota", "vip", "benefits", "webdav", "auth-apps", "renew"):
        sub.add_parser(n)
    a = ap.parse_args()

    if a.cmd == "backoff":
        rl = Throttle()
        left = rl.cooling()
        if a.clear:
            rl.clear()
            print("冷却已清除（确认你已经人工过验证了再继续跑命令）")
        else:
            print(json.dumps({"冷却剩余秒": left, "档位": rl._st.get("level", 0),
                              "上次触发": rl._st.get("last"), "时间": rl._st.get("at"),
                              "读rps": rl.read_rps, "写间隔秒": rl.write_min,
                              "抖动上限": rl.jitter, "拟人节奏": HUMAN,
                              "今日写操作": f"{rl._st.get('writes',0)}/{int(_envf('PAN123_DAILY_WRITES',0)) or '不限'}",
                              "会话内连续请求": rl._st.get("sess_ops", 0)}, ensure_ascii=False, indent=2))
        return

    b = WebBackend()

    if a.cmd == "ls":
        emit(b.ls(a.target), a.json)
    elif a.cmd == "trash":
        if a.days is not None:
            print(b.purge_old(a.days, a.dry_run) if a.purge else f"回收站中超过 {a.days} 天的对象共 {len(b.old_trash(a.days))} 项（加 --purge 才会删）")
        else:
            emit(b.trashed(), a.json)
    elif a.cmd == "find":
        kw = a.target if a.target != "/" else ""
        hits, stack = [], [0]
        while stack:
            cur = stack.pop()
            for it in b.list_dir(cur):
                nm = it.get("FileName") or it.get("fileName") or ""
                if kw.lower() in str(nm).lower():
                    hits.append(it)
                if it.get("Type") == 1:
                    stack.append(it.get("FileId") or it.get("fileId"))
        emit([{"fileId": x["FileId"], "name": x["FileName"], "isDir": x.get("Type") == 1,
               "size": x.get("Size", 0), "updateAt": x.get("UpdateAt")} for x in hits], a.json)
    elif a.cmd == "du":
        total, files = b.du(a.target)
        print(f"{total:,} 字节（{total / 2**30:.2f} GiB，{files} 个文件）")
    elif a.cmd == "mkdir":
        print(b.mkdir(a.path))
    elif a.cmd == "rename":
        print(b.rename(a.path, a.new_name))
    elif a.cmd == "mv":
        print(b.mv(a.src, a.dst))
    elif a.cmd == "rm":
        print(b.rm(a.path))
    elif a.cmd == "restore":
        print(b.restore(a.path))
    elif a.cmd == "purge":
        print(b.purge(a.path))
    elif a.cmd == "info":
        print(json.dumps(b.info(a.path), ensure_ascii=False, indent=2))
    elif a.cmd == "star":
        print(b.star(a.path, True))
    elif a.cmd == "unstar":
        print(b.star(a.path, False))
    elif a.cmd == "stars":
        rows = b.stars(a.limit)
        print(f"共 {len(rows)} 个收藏")
        for x in rows:
            print(f"  {x['名称']}\t{x['大小']:,}B\t{x['FileId']}")
    elif a.cmd == "copy":
        print(b.copy(a.srcs, a.to))
    elif a.cmd == "cat":
        rows = b.cat(a.kind, a.limit)
        print(f"{a.kind} 共 {len(rows)} 个")
        for x in rows:
            print(f"  {x['名称']}\t{x['大小']:,}B\t{x['FileId']}")
    elif a.cmd == "clear-trash":
        print(b.clear_trash())
    elif a.cmd == "batch-link":
        print(b.batch_link(a.paths))
    elif a.cmd == "link":
        print(b.link(a.target))
    elif a.cmd == "get":
        print(b.get_tree(a.remote, a.local) if a.recursive else b.get(a.remote, a.local, a.threads))
    elif a.cmd == "share":
        print(b.share(a.path, a.days, a.pwd))
    elif a.cmd == "put":
        print(b.put_tree(a.local, a.remote) if a.recursive else b.put(a.local, a.remote))
    elif a.cmd == "offline":
        rows, total, has_run = b.offline_list(a.page, a.size)
        cfg = b.offline_config()
        print(json.dumps({"同时运行上限": cfg.get("max_run_task_num"),
                          "单次提交上限": cfg.get("once_submit_task_num"),
                          "提交超限提示": cfg.get("once_submit_task_num_err_msg"),
                          "总数": total, "有任务在跑": has_run}, ensure_ascii=False, indent=2))
        for x in rows:
            print(f"  {x['task_id']}\t{x['状态']}\t{x['进度']}\t{x['大小']}\t{x['名称']}" + (f"\t落点={x['落点']}" if x["落点"] else ""))
    elif a.cmd == "offline-status":
        print(json.dumps(b.offline_status(a.task_id), ensure_ascii=False, indent=2))
    elif a.cmd == "offline-abort":
        print(b.offline_abort(a.task_id))
    elif a.cmd == "offline-del":
        print(b.offline_delete([x for x in a.task_ids.split(",") if x.strip()]))
    elif a.cmd == "offline-add":
        print(b.offline_add(a.url, b.resolve(a.to)))
    elif a.cmd == "sync":
        print(json.dumps(b.sync(), ensure_ascii=False, indent=2))
    elif a.cmd == "tools":
        for x in b.tools():
            print(f"  [{x['模块']}] {x['工具']}  {x['路径']}" + (f"  ({x['角标']})" if x["角标"] else ""))
    elif a.cmd == "cdn-auth":
        print(json.dumps(b.cdn_auth(), ensure_ascii=False, indent=2))
    elif a.cmd == "search":
        rows = b.search(a.kw, a.limit)
        print(f"命中 {len(rows)} 项（服务端全局搜索，文件名片段）")
        for x in rows:
            print(f"  {x['FileId']}\t{'目录' if x.get('Type') == 1 else '文件'}\t{int(x.get('Size') or 0):,}B\t{x['FileName']}\t父目录={x.get('ParentName') or x.get('ParentFileId')}")
    elif a.cmd == "shares":
        rows, total = b.shares(a.limit)
        print(f"共 {total} 个分享（本次列 {len(rows)} 个）")
        for x in rows:
            print(f"  {x['ShareId']}\t{x['名称']}\t到期:{x['到期']}\t浏览:{x['浏览量']}")
    elif a.cmd == "unshare":
        print(b.unshare(a.share_id))
    elif a.cmd == "share-info":
        key, meta, rows, tree = b.share_info(a.link, a.pwd, depth=a.tree or 0)
        print(f"shareKey={key}  条目 {len(rows)} 个 / {b._human(b._size_sum(rows))}  付费分享={bool(meta.get('IsPaidPreview'))}")
        if tree:
            def dump(items, indent=1):
                for x in items:
                    print("  " * indent + f"{x['类型']}  {x['名称']}  {x['大小']:,}B  {x['FileId']}")
                    if x.get("子项"):
                        dump(x["子项"], indent + 1)
            dump(tree)
        else:
            for x in rows:
                print(f"  {x['FileId']}\t{x['类型']}\t{x['大小']:,}B\t{x['名称']}")
    elif a.cmd == "save":
        print(b.save_share(a.link, a.to, a.pwd, a.only, dry_run=a.dry_run, chunk=a.chunk))
    elif a.cmd == "unzip":
        print(b.unzip(a.path, only=a.only, out_path=a.out, password=a.password))
    elif a.cmd == "videos":
        rows, cnt = b.videos(a.limit, a.parent)
        print(f"共 {cnt} 个视频，本次列 {len(rows)} 个")
        for x in rows:
            print(f"  {x.get('FileName') or x.get('fileName')}\t{(x.get('Size') or 0):,}B\t{x.get('FileId')}")
    elif a.cmd == "msg":
        print(json.dumps(b.messages(), ensure_ascii=False, indent=2))
    elif a.cmd == "cdn":
        print(json.dumps(b.cdn(), ensure_ascii=False, indent=2))
    elif a.cmd == "usage":
        print(json.dumps(b.usage(), ensure_ascii=False, indent=2))
    elif a.cmd == "goods":
        groups = b.goods(a.type)
        if not groups:
            print("没有商品数据（该分类可能需要不同 goods_type）")
        for g in groups:
            print(f"{g.get('title')}")
            for it in g.get("goodsList") or []:
                price = (it.get("price") or 0) / 100
                sp = (it.get("specialPrice") or 0) / 100
                tag = f" 现价 ¥{sp:g}" if sp else f" ¥{price:g}"
                days = it.get("durationDays") or 0
                print(f"  {it.get('goodsName')}\t{tag}\t原价 ¥{price:g}\t{days}天" if sp else
                      f"  {it.get('goodsName')}\t¥{price:g}\t{days}天")
    elif a.cmd == "recalc":
        print(json.dumps(b.recalc(), ensure_ascii=False, indent=2))
    elif a.cmd == "anomaly":
        print(json.dumps(b.anomaly(), ensure_ascii=False, indent=2))
    elif a.cmd == "tasks":
        d = b.tasks()
        print(f"启用: {d.get('enabled')}  分组: {len(d.get('group') or [])}  动作: {len(d.get('actions') or [])}")
    elif a.cmd == "account":
        print(json.dumps(b.account(), ensure_ascii=False, indent=2))
    elif a.cmd == "quota":
        print(json.dumps(b.quota(), ensure_ascii=False, indent=2))
    elif a.cmd == "vip":
        print(json.dumps(b.vip(), ensure_ascii=False, indent=2))
    elif a.cmd == "benefits":
        rows = b.benefits()
        print(f"共 {len(rows)} 条权益")
        for x in rows:
            print(f"  [{x['类型']}] {x['内容']} · {x['开始']}~{x['结束']} · {x['来源']}")
    elif a.cmd == "webdav":
        print(json.dumps(b.webdav(), ensure_ascii=False, indent=2))
    elif a.cmd == "auth-apps":
        rows = b.auth_apps()
        print(f"共 {len(rows)} 个第三方应用拿到过授权")
        for x in rows:
            print(f"  {x['应用']}  {x['标识']}  授权于 {x['授权于']}")
    elif a.cmd == "renew":
        print(b.renew())


if __name__ == "__main__":
    main()
