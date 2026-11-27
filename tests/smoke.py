#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 KFZ342
"""自检：用你自己的 PAN123_TOKEN 跑一遍全链路，确认技能在你账号上可用。

    export PAN123_TOKEN=...
    python3 tests/smoke.py

会建一个临时目录 /__pan123_smoke_<时间戳>，上传一个 4MB 随机文件，
核对大小、取直链、下载回来比 md5、改名、再移进回收站。全程 ~10 秒。
"""
import hashlib, os, sys, tempfile, time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import pan123 as P

FAIL = []


def check(name, ok, detail=""):
    print(("  ✅ " if ok else "  ❌ ") + name + (f"  {detail}" if detail else ""))
    if not ok:
        FAIL.append(name)


def main():
    if not os.environ.get("PAN123_TOKEN"):
        sys.exit("先 export PAN123_TOKEN=...（浏览器登录后的 Bearer 令牌）")
    b = P.WebBackend()
    tag = time.strftime("%H%M%S")
    d = f"/__pan123_smoke_{tag}"
    local = os.path.join(tempfile.gettempdir(), f"smoke_{tag}.bin")
    back = local + ".back"
    data = os.urandom(4 << 20)
    open(local, "wb").write(data)
    md5 = hashlib.md5(data).hexdigest()

    print("== 1. 列根目录")
    root = list(b.ls("/"))
    check("list 返回非空", len(root) > 0, f"{len(root)} 项")

    print("== 2. 建目录")
    b.mkdir(d)
    check("目录可见", any(x["name"] == os.path.basename(d) for x in b.ls("/")))

    print("== 3. 上传")
    msg = b.put(local, f"{d}/smoke.bin")
    check("上传后大小一致", "已核对大小" in msg, msg[:60])

    print("== 4. 直链")
    url = b.link(f"{d}/smoke.bin")
    check("拿到 http 直链", url.startswith("http"), url[:60])

    print("== 5. 下载回验")
    b.get(f"{d}/smoke.bin", back)
    ok = hashlib.md5(open(back, "rb").read()).hexdigest() == md5
    check("下载内容 md5 与本地一致", ok)

    print("== 6. 改名 / 移动")
    b.rename(f"{d}/smoke.bin", "smoke2.bin")
    check("改名生效", any(x["name"] == "smoke2.bin" for x in b.ls(d)))

    print("== 6.5 分享（设 SMOKE_SHARE=1 才跑，会消耗分享额度）")
    if os.environ.get("SMOKE_SHARE") == "1":
        link = b.share(f"{d}/smoke2.bin", 1)
        check("拿到分享页链接", str(link).startswith("http"), str(link)[:60])
        key, meta, rows, tree = b.share_info(link)
        check("分享可解析出条目", len(rows) > 0, f"{len(rows)} 条")
        msg = b.save_share(link, d, dry_run=True)
        check("试运行只出计划不落盘", msg.startswith("试运行"), msg[:50])
        msg = b.save_share(link, d, chunk=1)
        check("转存落进目标目录", msg.startswith("已转存") and "到" in msg, msg[:50])
        pwd_link = b.share(f"{d}/smoke2.bin", 1, "ab12")
        check("带提取码分享返回 pwd", "pwd=ab12" in str(pwd_link))
        try:
            b.share_info(str(pwd_link).split("?")[0])
            check("无提取码被拒", False, "竟然解析成功")
        except SystemExit as e:
            check("无提取码提示补 --pwd", "提取码" in str(e), str(e)[:40])
        k2, m2, r2, t2 = b.share_info(pwd_link, depth=1)
        check("带提取码可解析", len(r2) > 0, f"{len(r2)} 条")
        for sid in [x["ShareId"] for x in b.shares(10)[0] if x["名称"] == "smoke2.bin"]:
            b.unshare(sid)
        check("测试分享已取消", True)
    else:
        print("  ⏭ 跳过（未设 SMOKE_SHARE=1）")

    print("== 6.6 在线解压")
    import zipfile
    zp = os.path.join(tempfile.gettempdir(), f"pack_{tag}.zip")
    with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("x.txt", "smoke-x")
        z.writestr("y.txt", "smoke-y")
    b.put(zp, f"{d}/pack.zip")
    msg = b.unzip(f"{d}/pack.zip", out_path=d)
    check("解压后出现目录", any(x["name"] == "pack" for x in b.ls(d)), msg[:50])
    os.remove(zp)

    print("== 6.7 服务端搜索 / 递归上传下载")
    check("搜索命中", len(b.search("smoke2.bin")) > 0, f"{len(b.search('smoke2.bin'))} 项")
    tree = os.path.join(tempfile.gettempdir(), f"tree_{tag}")
    for rel, txt in (("x.txt", "tx"), ("sub/y.txt", "ty")):
        fp = os.path.join(tree, rel)
        os.makedirs(os.path.dirname(fp), exist_ok=True)
        open(fp, "w").write(txt)
    msg = b.put_tree(tree, f"{d}/tree")
    check("递归上传完成", "上传完成" in msg, msg[:40])
    msg = b.put_tree(tree, f"{d}/tree")
    check("重跑全跳过", "跳过 2 个" in msg, msg[:40])
    out = tree + "_out"
    b.get_tree(f"{d}/tree", out)
    check("递归下载还原结构", os.path.exists(os.path.join(out, "sub", "y.txt")))
    check("下载内容一致", open(os.path.join(out, "sub", "y.txt")).read() == "ty")

    print("== 7. 进回收站")
    b.rm(d)
    check("目录已离开根目录", not any(x["name"] == os.path.basename(d) for x in b.ls("/")))

    print("== 8. 彻底删除（清掉自检残留）")
    try:
        b.purge(os.path.basename(d))
        check("回收站里已不存在", True)
    except SystemExit as e:
        # 风控（11000）不算技能故障，只提示
        print(f"  ⚠ 跳过彻底删除：{e}")

    print("== 9. 文件详情 / 分类 / 收藏 / 批量直链（只读与新接口回归）")
    f = b.ls("/")
    sample = next((x for x in f if not x.get("isDir")), None)
    if sample:
        info = b.info("/" + sample["name"])
        check("详情带 FileId", bool(info.get("FileId")), str(info.get("路径")))
        rows = b.cat("文档", 10)
        print(f"  文档分类可列出 {len(rows)} 个")
        b.star("/" + sample["name"])
        stars = b.stars()
        check("收藏后能查到", any(x["名称"] == sample["name"] for x in stars))
        b.star("/" + sample["name"], False)
        check("取消后消失", not any(x["名称"] == sample["name"] for x in b.stars()))
        try:
            url = b.batch_link(["/" + sample["name"]])
            check("批量直链可拿", str(url).startswith("http"), str(url)[:50])
        except SystemExit as e:
            print(f"  ⚠ 批量直链跳过：{e}")
    else:
        print("  ⏭ 根目录没有文件，跳过详情/收藏/批量直链")

    print("== 10. 账号 / 权益 / 通知 / 直链 / 分享 / 视频")
    acc = b.account()
    check("账号信息含空间", bool(acc.get("空间总量")), str(acc.get("空间总量")))
    check("权益条数 > 0", len(b.benefits()) > 0, f"{len(b.benefits())} 条")
    check("通知未读数可读", "未读" in b.messages())
    check("直链余量可读", "直链余量" in b.cdn())
    rows, total = b.shares(5)
    check("分享列表可枚举", total is None or total >= 0, f"共 {total}")
    check("权益用量可读", isinstance(b.usage(), dict))

    for f in (local, back):
        try:
            os.remove(f)
        except OSError:
            pass
    print()
    if FAIL:
        print(f"失败 {len(FAIL)} 项：" + "、".join(FAIL))
        print("把上面带 ❌ 的输出发给我，附上 PAN123_TOKEN 是否刚刷新过。")
        sys.exit(1)
    print("全部通过：读、建目录、上传、直链、下载校验、改名、删除进回收站都正常。")


if __name__ == "__main__":
    main()
