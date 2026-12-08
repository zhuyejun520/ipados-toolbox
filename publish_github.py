#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 iPadOS 安装工具箱发布到 GitHub（建仓库 + 建 Release + 上传 exe）。

用法：
    python publish_github.py

需要：
    1. GitHub 账号
    2. Personal Access Token（classic，勾 repo；或 fine-grained 允许 Contents: Read and write）
       获取：https://github.com/settings/tokens
"""

import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

API = "https://api.github.com"
HERE = Path(__file__).resolve().parent


def ask(prompt, default=""):
    v = input(prompt + (f" [{default}]" if default else "") + ": ").strip()
    return v or default


def req(method, path, token, data=None, raw=False, content_type="application/json"):
    url = path if path.startswith("http") else API + path
    body = None
    if data is not None:
        body = data if raw else json.dumps(data).encode()
    r = urllib.request.Request(url, data=body, method=method, headers={
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "ipados-toolbox-publisher",
        "Content-Type": content_type,
        "X-GitHub-Api-Version": "2022-11-28",
    })
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            txt = resp.read()
            try:
                return json.loads(txt) if txt else {}
            except Exception:
                return {"raw": txt.decode("utf-8", "replace")}
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        raise SystemExit(f"HTTP {e.code} {method} {url}\n{body[:800]}")


def find_exe():
    for p in (HERE / "iPadOS安装工具箱.exe", HERE / "dist" / "iPadOS安装工具箱.exe"):
        if p.is_file():
            return p
    for p in HERE.rglob("*.exe"):
        if "工具箱" in p.name:
            return p
    return None


def main():
    print("=" * 62)
    print(" iPadOS 安装工具箱 — 发布到 GitHub")
    print("=" * 62)
    print("\n需要一个 Personal Access Token（classic，勾 repo）：")
    print("  https://github.com/settings/tokens → Generate new token (classic)")
    print()

    token = os.environ.get("GITHUB_TOKEN") or ask("粘贴 token（输入不回显）")
    if not token:
        raise SystemExit("没有 token")

    me = req("GET", "/user", token)
    owner = me.get("login")
    print(f"\n已登录：{owner}")

    repo = ask("仓库名", "ipados-toolbox")
    desc = ask("仓库描述", "小米平板5 iPadOS 安装工具箱（GUI）")
    private = ask("是否私有 (y/N)", "N").lower().startswith("y")

    exe = find_exe()
    if not exe:
        raise SystemExit("找不到 iPadOS安装工具箱.exe，请先打包")
    size_mb = exe.stat().st_size / 1024 / 1024
    print(f"\n待发布：{exe.name}（{size_mb:.1f} MiB）")

    ver = ask("版本号（如 1.1.0）", "1.1.0")
    tag = f"v{ver}"

    # 1) 仓库
    print("\n[1/3] 创建仓库…")
    try:
        info = req("GET", f"/repos/{owner}/{repo}", token)
        print(f"  仓库已存在：{info['html_url']}")
    except SystemExit:
        info = req("POST", "/user/repos", token, {
            "name": repo, "description": desc, "private": private,
            "has_issues": True, "has_wiki": False, "auto_init": False,
        })
        print(f"  ✓ 已创建：{info['html_url']}")

    # 2) Release
    print("\n[2/3] 创建 Release…")
    notes = ask("Release 说明（可空）", "首个版本，支持分页界面、boot 守卫、固件导入、在线更新")
    try:
        rel = req("POST", f"/repos/{owner}/{repo}/releases", token, {
            "tag_name": tag, "name": tag, "body": notes,
            "draft": False, "prerelease": False,
        })
        print(f"  ✓ Release {tag} 已创建")
    except SystemExit as e:
        if "already_exists" in str(e) or "422" in str(e):
            print(f"  Release {tag} 已存在，改为上传附件")
            rel = req("GET", f"/repos/{owner}/{repo}/releases/tags/{tag}", token)
        else:
            raise

    # 3) 上传 exe
    print("\n[3/3] 上传 exe…")
    upload_url = rel["upload_url"].split("{")[0] + f"?name={urllib.parse.quote(exe.name)}"
    data = exe.read_bytes()
    print(f"  上传 {size_mb:.1f} MiB …（可能几十秒）")
    asset = req("POST", upload_url, token, data, raw=True,
                content_type="application/octet-stream")
    print(f"  ✓ 已上传：{asset.get('name')}（{asset.get('size', 0) // 1024 // 1024} MiB）")

    # 4) 写回工具箱配置
    st_path = HERE / "toolbox-state.json"
    st = {}
    if st_path.is_file():
        try:
            st = json.loads(st_path.read_text("utf-8"))
        except Exception:
            pass
    st["update_repo"] = f"{owner}/{repo}"
    st_path.write_text(json.dumps(st, ensure_ascii=False, indent=2), "utf-8")

    print("\n" + "=" * 62)
    print(" 发布完成")
    print("=" * 62)
    print(f" 仓库      ：https://github.com/{owner}/{repo}")
    print(f" Release   ：{rel['html_url']}")
    print(f" 下载地址  ：{asset.get('browser_download_url')}")
    print(f"\n 工具箱已记住：update_repo = {owner}/{repo}")
    print(" 下次发版：改 VERSION → 重新打包 → 再跑本脚本（版本号换新的）")
    print()


if __name__ == "__main__":
    import urllib.parse  # noqa: E402  (上传 URL 需要)
    try:
        main()
    except SystemExit:
        raise
    except Exception as e:
        print(f"\n失败：{e}")
        raise SystemExit(1)
