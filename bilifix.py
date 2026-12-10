#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""哔哩哔哩黑屏修复补丁的应用逻辑。

两条路径：
  A. 设备提供 com.apple.afc2（越狱环境）→ 直接替换已安装应用里的 dylib
  B. 无 afc2 → 把补丁写进用户提供的 IPA，重新安装（走 InstallationProxy）

补丁规则（来自 manifest.plist）：
  bundle          tv.danmaku.bilianime
  version         8.90.1
  build           89001100
  relative_path   Frameworks/BiliBiliTweak.dylib
  source_sha256   两个允许的原库摘要
  replacement     a2196aa0...（97040 字节）
"""

import hashlib
import plistlib
import shutil
import tempfile
import zipfile
from pathlib import Path

BUNDLE_ID = "tv.danmaku.bilianime"
VERSION = "8.90.1"
BUILD = "89001100"
REL_PATH = "Frameworks/BiliBiliTweak.dylib"

SOURCE_SHA = {
    "46eadfce1d121fa689d4a8ee0a5fb00889bdab8dacc45f34b351233944523dc1",
    "680608538bb126e5f3ad9cb5fa1ff1b367ef4f70c70858f443aceb19b6265ac4",
}
PATCH_SHA = "a2196aa06f9a1bb664881be915553433a0c33165b99f7933835441aaa5bd41fe"
PATCH_SIZE = 97040
APP_ROOT = "/private/var/containers/Bundle/Application"


class PatchError(Exception):
    pass


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(8 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_patch(patch_dir: str | Path) -> dict:
    """读取补丁包目录，校验 dylib。"""
    d = Path(patch_dir)
    dylib = d / "BiliBiliTweak.dylib"
    if not dylib.is_file():
        # 兼容直接从 zip 解压出来的子目录
        cands = list(d.rglob("BiliBiliTweak.dylib"))
        if not cands:
            raise PatchError("补丁目录里没有 BiliBiliTweak.dylib")
        dylib = cands[0]

    data = dylib.read_bytes()
    digest = sha256_bytes(data)
    if digest != PATCH_SHA:
        raise PatchError(
            "补丁库摘要不符，可能是损坏或被改动。\n"
            "期望 %s\n实际 %s" % (PATCH_SHA[:16], digest[:16]))
    if len(data) != PATCH_SIZE:
        raise PatchError("补丁库大小异常：%d 字节（应为 %d）" % (len(data), PATCH_SIZE))
    return {"dir": d, "dylib": dylib, "data": data, "sha256": digest}


# ---------------------------------------------------------------- 路径 A：AFC 直接替换
def afc_available(serial: str | None = None):
    """返回 (是否可用, AfcService 或 None, 说明)。"""
    from pymobiledevice3.lockdown import create_using_usbmux
    from pymobiledevice3.services.afc import AfcService

    lockdown = create_using_usbmux(serial=serial, label="iPadOS-Toolbox")
    try:
        svc = AfcService(lockdown, service_name="com.apple.afc2")
        svc.listdir(APP_ROOT)
        return True, svc, ""
    except Exception as e:
        try:
            svc = AfcService(lockdown, service_name="com.apple.afc")
            return False, svc, "设备没有 afc2，无法直接改已安装应用：%s" % str(e)[:120]
        except Exception as e2:
            return False, None, "AFC 不可用：%s" % str(e2)[:120]


def _read_plist(svc, path: str) -> dict:
    try:
        raw = svc.get_file_contents(path)
        return plistlib.loads(raw)
    except Exception:
        return {}


def find_bilibili_app(svc) -> tuple:
    """返回 (app_path, info:dict)。"""
    try:
        uuids = svc.listdir(APP_ROOT)
    except Exception as e:
        raise PatchError("无法列出应用容器：%s" % e)
    for uuid in uuids:
        base = "%s/%s" % (APP_ROOT, uuid)
        try:
            entries = svc.listdir(base)
        except Exception:
            continue
        for name in entries:
            if not name.endswith(".app"):
                continue
            info = _read_plist(svc, "%s/%s/Info.plist" % (base, name))
            if info.get("CFBundleIdentifier") == BUNDLE_ID:
                return "%s/%s" % (base, name), info
    raise PatchError("设备上没找到哔哩哔哩（%s）。请先安装 8.90.1 版本。" % BUNDLE_ID)


def patch_via_afc(patch: dict, serial: str | None = None, progress=None) -> dict:
    """路径 A：直接替换已安装应用里的 dylib。"""
    if progress:
        progress("检查设备访问权限…", 5)
    ok, svc, note = afc_available(serial)
    if svc is None:
        raise PatchError(note)

    app_path, info = find_bilibili_app(svc)
    ver = info.get("CFBundleShortVersionString", "")
    build = str(info.get("CFBundleVersion", ""))
    if ver != VERSION or build != BUILD:
        raise PatchError(
            "版本不匹配：设备上是 %s (%s)，补丁只适用于 %s (%s)"
            % (ver, build, VERSION, BUILD))

    target = "%s/%s" % (app_path, REL_PATH)
    if progress:
        progress("读取现有 dylib…", 25)
    try:
        current = svc.get_file_contents(target)
    except Exception as e:
        raise PatchError(
            "应用里没有 %s\n"
            "说明这个安装包本身不含该库，不能只加一个库代替完整安装。\n"
            "原始错误：%s" % (REL_PATH, str(e)[:120]))

    cur_sha = sha256_bytes(current)
    if cur_sha == PATCH_SHA:
        return {"changed": False, "app": app_path, "sha": cur_sha,
                "message": "设备上已经是补丁版本，无需替换"}
    if cur_sha not in SOURCE_SHA:
        raise PatchError(
            "现有 dylib 摘要不在已知列表里，拒绝替换以免破坏未知修改版。\n"
            "当前 %s" % cur_sha[:32])

    if progress:
        progress("备份原文件…", 40)
    bak_path = None
    try:
        bak = app_path + "/" + REL_PATH + ".bak-toolbox"
        svc.set_file_contents(bak, current)
        bak_path = bak
    except Exception:
        pass  # 备份失败不阻断，但会在结果里注明

    if progress:
        progress("写入补丁…", 60)
    svc.set_file_contents(target, patch["data"])

    if progress:
        progress("校验…", 85)
    after = svc.get_file_contents(target)
    after_sha = sha256_bytes(after)
    if after_sha != PATCH_SHA:
        raise PatchError("写入后校验失败：%s" % after_sha[:32])

    if progress:
        progress("完成", 100)
    return {"changed": True, "app": app_path, "sha": after_sha,
            "backup": bak_path,
            "message": "已替换，请从多任务里关掉哔哩哔哩再打开"}


# ---------------------------------------------------------------- 路径 B：重打包 IPA
def patch_ipa(patch: dict, ipa_path: str | Path, out_path: str | Path,
              progress=None) -> Path:
    """路径 B：把补丁写进 IPA 的 Payload/*.app/Frameworks/。"""
    ipa = Path(ipa_path)
    out = Path(out_path)
    if not ipa.is_file():
        raise PatchError("IPA 不存在：%s" % ipa)

    if progress:
        progress("检查 IPA…", 10)
    with zipfile.ZipFile(ipa) as z:
        names = z.namelist()
        apps = [n for n in names if n.startswith("Payload/") and ".app/" in n]
        if not apps:
            raise PatchError("不是有效的 IPA（没有 Payload/*.app）")
        app_dir = apps[0].split(".app/")[0] + ".app"

        info_name = app_dir + "/Info.plist"
        if info_name not in names:
            raise PatchError("IPA 里没有 Info.plist")
        info = plistlib.loads(z.read(info_name))
        if info.get("CFBundleIdentifier") != BUNDLE_ID:
            raise PatchError("IPA 的 Bundle ID 是 %s，不是哔哩哔哩"
                             % info.get("CFBundleIdentifier"))
        ver = info.get("CFBundleShortVersionString", "")
        build = str(info.get("CFBundleVersion", ""))
        if ver != VERSION or build != BUILD:
            raise PatchError("IPA 版本是 %s (%s)，补丁只适用于 %s (%s)"
                             % (ver, build, VERSION, BUILD))

        target = app_dir + "/" + REL_PATH
        if target not in names:
            raise PatchError(
                "这个 IPA 里没有 %s\n"
                "需要用已包含该库的官方 8.90.1 安装包" % REL_PATH)
        cur = z.read(target)
        cur_sha = sha256_bytes(cur)
        if cur_sha == PATCH_SHA:
            raise PatchError("这个 IPA 已经打过补丁了")
        if cur_sha not in SOURCE_SHA:
            raise PatchError("IPA 里的 dylib 摘要未知，拒绝修改：%s" % cur_sha[:32])

        if progress:
            progress("重打包（%d 个文件）…" % len(names), 40)
        out.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zo:
            for i, name in enumerate(names):
                if name == target:
                    zo.writestr(name, patch["data"])
                else:
                    zo.writestr(name, z.read(name))
                if progress and i % 200 == 0:
                    progress("重打包… %d/%d" % (i, len(names)),
                             40 + int(50 * i / max(len(names), 1)))

    if progress:
        progress("完成", 100)
    return out
