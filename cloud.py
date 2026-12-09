#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""云端下载：从 GitHub Release 拉资源、解码文件名、按文件夹分组、下载到系统下载目录。

命名约定（与上传脚本一致）：
  附件名 = base64url("文件夹_文件名")
  解码后按第一个 "_" 拆成文件夹与文件名
"""

import base64
import hashlib
import json
import re
import os
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

OWNER = "zhuyejun520"
REPO = "nabu-cloud"
TAG = "v1.0"
API = "https://api.github.com"


def b64decode_name(encoded: str) -> str:
    s = encoded + "=" * (-len(encoded) % 4)
    try:
        return base64.urlsafe_b64decode(s).decode("utf-8")
    except Exception:
        return encoded


def split_folder(combined: str):
    """'IPA软件_云原神_7.2.0.ipa' -> ('IPA软件', '云原神_7.2.0.ipa')"""
    if "_" not in combined:
        return "", combined
    head, tail = combined.split("_", 1)
    # 第一个下划线前若有中文/字母，且 tail 非空，视为文件夹前缀
    if head and tail:
        return head, tail
    return "", combined


def _get(url, timeout=60):
    r = urllib.request.Request(url, headers={
        "User-Agent": "iPadOS-Toolbox",
        "Accept": "application/vnd.github+json",
    })
    with urllib.request.urlopen(r, timeout=timeout) as resp:
        return resp.read()


def fetch_manifest() -> dict:
    # 先试 raw.githubusercontent（快，但国内常被墙）
    for branch in ("main", "master"):
        try:
            raw = _get(f"https://raw.githubusercontent.com/{OWNER}/{REPO}/{branch}/manifest.json",
                       timeout=12)
            data = json.loads(raw)
            if data.get("files"):
                return data
        except Exception:
            pass
    # 回退到 GitHub API（走 api.github.com，通常可达）
    try:
        import base64
        info = json.loads(_get(f"{API}/repos/{OWNER}/{REPO}/contents/manifest.json", timeout=20))
        raw = base64.b64decode(info["content"])
        data = json.loads(raw)
        if data.get("files"):
            return data
    except Exception:
        pass
    return {}


def fetch_assets() -> list:
    rel = json.loads(_get(f"{API}/repos/{OWNER}/{REPO}/releases/tags/{TAG}"))
    return rel.get("assets", [])


def parse_entry(f: dict) -> dict:
    combined = f.get("combined") or b64decode_name(f.get("encoded", ""))
    folder = f.get("folder")
    name = f.get("name")
    if folder is None or name is None:
        folder, name = split_folder(combined)
    return {
        "folder": folder or "",
        "name": name or combined,
        "combined": combined,
        "size": f.get("size", 0),
        "parts": f.get("parts") or [f.get("encoded")],
        "split": bool(f.get("split")),
        "sha256": f.get("sha256", ""),
    }


def list_items() -> list:
    """返回 [{folder, name, size, parts, split}]，按文件夹分组排序。"""
    m = fetch_manifest()
    if m.get("files"):
        items = [parse_entry(f) for f in m["files"]]
    else:
        # 兜底：从附件名反推
        groups = {}
        for a in fetch_assets():
            raw = a["name"]
            m = re.match(r"^(.*?)(?:\.7z\.0(\d+)|(?:\.part|_part)(\d+))$", raw, re.I)
            if m:
                stem = m.group(1)
                combined = b64decode_name(stem)
                folder, name = split_folder(combined)
                g = groups.setdefault(combined, {
                    "folder": folder, "name": name, "combined": combined,
                    "size": 0, "parts": [], "split": True,
                })
                g["parts"].append(raw)
                g["size"] += a["size"]
            else:
                combined = b64decode_name(raw)
                folder, name = split_folder(combined)
                groups[combined] = {
                    "folder": folder, "name": name, "combined": combined,
                    "size": a["size"], "parts": [raw], "split": False,
                }
        items = list(groups.values())

    items.sort(key=lambda x: (x["folder"], x["name"]))
    return items


def default_download_dir() -> Path:
    """系统默认下载目录。"""
    for probe in (Path.home() / "Downloads", Path.home() / "下载"):
        if probe.is_dir():
            return probe
    return Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Downloads"


def download_url(asset_name: str) -> str:
    return ("https://github.com/%s/%s/releases/download/%s/%s"
            % (OWNER, REPO, TAG, urllib.parse.quote(asset_name, safe="")))


def download_asset(asset_name: str, dest: Path, progress=None) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    req = urllib.request.Request(download_url(asset_name),
                                 headers={"User-Agent": "iPadOS-Toolbox"})
    with urllib.request.urlopen(req, timeout=600) as r, dest.open("wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            if progress:
                progress(done, total or done)
    return dest


def find_7z():
    for p in (Path(r"C:\Program Files\7-Zip\7z.exe"),
              Path(r"C:\Program Files (x86)\7-Zip\7z.exe")):
        if p.is_file():
            return p
    return None


def extract_7z(archive: Path, out_dir: Path) -> bool:
    out_dir.mkdir(parents=True, exist_ok=True)
    exe = find_7z()
    try:
        if exe:
            r = subprocess.run([str(exe), "x", "-y", f"-o{out_dir}", str(archive)],
                               capture_output=True, text=True, timeout=7200)
            return r.returncode == 0
        import py7zr
        with py7zr.SevenZipFile(archive, mode="r") as z:
            z.extractall(path=out_dir)
        return True
    except Exception:
        return False


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(8 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


import urllib.parse  # noqa: E402  (download_url 用到)
