#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""通过 usbmuxd 与 iPadOS 设备通信：配对、列出应用、安装 IPA。

iOS 侧要求：
  1. 设备解锁，插 USB，桌面弹出「要信任此电脑吗」时点「信任」
  2. Windows 上 Apple Mobile Device Service 必须在运行
"""

import os
import subprocess
import threading
import time
from pathlib import Path


class IOSError(Exception):
    pass


SERVICE = "Apple Mobile Device Service"


# ---------------------------------------------------------------- 环境
def _service_running() -> bool:
    try:
        r = subprocess.run(["sc", "query", SERVICE],
                           capture_output=True, text=True, timeout=8,
                           errors="replace")
        return "RUNNING" in (r.stdout or "").upper()
    except Exception:
        return False


def start_service() -> bool:
    if _service_running():
        return True
    for cmd in (["sc", "start", SERVICE], ["net", "start", SERVICE]):
        try:
            subprocess.run(cmd, capture_output=True, timeout=20, errors="replace")
            time.sleep(1.5)
            if _service_running():
                return True
        except Exception:
            continue
    return False


def _wmic_usb_devices() -> list:
    """列出 USB 上的 Apple 设备（用于诊断驱动是否装好）。"""
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-PnpDevice -PresentOnly | Where-Object { $_.FriendlyName -match 'Apple' } "
             "| Select-Object -ExpandProperty FriendlyName"],
            capture_output=True, text=True, timeout=20, errors="replace")
        return [x.strip() for x in (r.stdout or "").splitlines() if x.strip()]
    except Exception:
        return []


def _lockdown_dir() -> Path:
    return Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "Apple" / "Lockdown"


def _pair_records() -> list:
    d = _lockdown_dir()
    if not d.is_dir():
        return []
    return [p.name for p in d.glob("*.plist")]


# ---------------------------------------------------------------- 设备
def _raw_devices() -> list:
    """不过滤，原样返回 usbmuxd 看到的所有设备对象。"""
    try:
        from pymobiledevice3.usbmux import list_devices as mux_devices
        return list(mux_devices())
    except ImportError as e:
        raise IOSError("缺少 pymobiledevice3：%s" % e)
    except Exception as e:
        raise IOSError("连接 usbmuxd 失败：%s" % e)


def list_devices(timeout: int = 10) -> list:
    """返回所有设备（不再按 connection_type 过滤，避免字段名不一致时漏掉）。"""
    out = []
    for d in _raw_devices():
        serial = ""
        for attr in ("serial", "SerialNumber", "unique_device_id", "udid"):
            v = getattr(d, attr, None)
            if v:
                serial = str(v)
                break
        conn = ""
        for attr in ("connection_type", "ConnectionType"):
            v = getattr(d, attr, None)
            if v:
                conn = str(v)
                break
        dev_id = getattr(d, "device_id", None)
        if dev_id is None:
            dev_id = getattr(d, "DeviceID", 0)
        out.append({"serial": serial, "connection_type": conn,
                    "device_id": dev_id, "_raw": d})
    return out


def _connect(serial: str | None = None, udid: str | None = None):
    from pymobiledevice3.lockdown import create_using_usbmux
    kwargs = {"label": "iPadOS-Toolbox", "autopair": True}
    if serial:
        kwargs["serial"] = serial
    elif udid:
        kwargs["identifier"] = udid
    return create_using_usbmux(**kwargs)


def diagnose() -> dict:
    """收集一切可能影响识别的信息。"""
    info = {
        "service_running": _service_running(),
        "pair_records": _pair_records(),
        "usb_devices": _wmic_usb_devices(),
        "raw_count": 0,
        "devices": [],
        "error": "",
    }
    try:
        raw = _raw_devices()
        info["raw_count"] = len(raw)
        for d in raw:
            info["devices"].append({
                "serial": str(getattr(d, "serial", "") or ""),
                "connection_type": str(getattr(d, "connection_type", "") or ""),
                "device_id": getattr(d, "device_id", 0),
                "repr": repr(d)[:160],
            })
    except Exception as e:
        info["error"] = "%s: %s" % (type(e).__name__, e)
    return info


def pair(serial: str | None = None, timeout: int = 60) -> dict:
    """建立信任配对。设备会弹出「信任此电脑」。

    返回 {serial, product_type, ios_version, device_name}
    """
    if not start_service():
        raise IOSError("Apple Mobile Device Service 没在运行。"
                       "请安装 iTunes 或「Apple Devices」，或手动启动该服务。")
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            lockdown = _connect(serial=serial)
            vals = getattr(lockdown, "all_values", {}) or {}
            info = {
                "serial": getattr(lockdown, "identifier", "") or (serial or ""),
                "device_name": vals.get("DeviceName", ""),
                "product_type": vals.get("ProductType", ""),
                "ios_version": vals.get("ProductVersion", ""),
            }
            try:
                lockdown.close()
            except Exception:
                pass
            return info
        except Exception as e:
            last = e
            time.sleep(2)
    msg = str(last)
    if "PairingDialogResponsePending" in msg or "PasswordProtected" in msg:
        raise IOSError("设备上没有点「信任」，或设备处于锁屏。解锁并点信任后重试")
    if "InvalidHostID" in msg or "pair record" in msg.lower():
        raise IOSError("配对记录无效。可在「诊断」里清理配对记录后重新插线")
    raise IOSError("配对超时（%ds）：%s" % (timeout, msg[:200]))


# ---------------------------------------------------------------- 应用
def list_apps(serial: str | None = None) -> list:
    from pymobiledevice3.services.installation_proxy import InstallationProxyService
    lockdown = _connect(serial=serial)
    try:
        apps = InstallationProxyService(lockdown).get_apps(application_type="User")
        out = []
        for bid, meta in (apps or {}).items():
            out.append({
                "bundle_id": bid,
                "name": meta.get("CFBundleDisplayName") or meta.get("CFBundleName") or bid,
                "version": meta.get("CFBundleShortVersionString", ""),
            })
        out.sort(key=lambda x: x["name"].lower())
        return out
    finally:
        try:
            lockdown.close()
        except Exception:
            pass


def install_ipa(ipa_path, serial: str | None = None, progress=None) -> bool:
    ipa = Path(ipa_path)
    if not ipa.is_file():
        raise IOSError("文件不存在：%s" % ipa)
    if ipa.suffix.lower() != ".ipa":
        raise IOSError("不是 .ipa 文件：%s" % ipa.name)

    if progress:
        progress("正在连接设备…", 5)
    if not start_service():
        raise IOSError("Apple Mobile Device Service 没有运行")

    from pymobiledevice3.services.installation_proxy import InstallationProxyService

    if progress:
        progress("正在配对（设备弹窗请点「信任」）…", 15)
    lockdown = _connect(serial=serial)

    try:
        svc = InstallationProxyService(lockdown)
        if progress:
            progress("正在上传安装包…", 30)

        import concurrent.futures as cf
        with cf.ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(svc.install_from_local, str(ipa)).result(timeout=300)

        if progress:
            progress("安装完成", 100)
        return True
    except TimeoutError:
        raise IOSError("安装超时（300 秒）。检查：设备是否锁屏、"
                       "是否还有另一个工具箱实例、数据线是否松动")
    except Exception as e:
        msg = str(e)
        if "ApplicationVerificationFailed" in msg or "profile" in msg.lower():
            raise IOSError(
                "安装被拒绝：IPA 没有有效签名。\n"
                "iPadOS 需要 AppSync Unified（越狱）才能安装未签名包。\n"
                "原始错误：%s" % msg[:180])
        if "PasswordProtected" in msg:
            raise IOSError("设备已锁屏，请解锁后重试")
        raise IOSError("安装失败：%s" % msg[:280])
    finally:
        try:
            lockdown.close()
        except Exception:
            pass


def uninstall(bundle_id: str, serial: str | None = None) -> bool:
    from pymobiledevice3.services.installation_proxy import InstallationProxyService
    lockdown = _connect(serial=serial)
    try:
        InstallationProxyService(lockdown).uninstall(bundle_id)
        return True
    except Exception as e:
        raise IOSError("卸载失败：%s" % e)
    finally:
        try:
            lockdown.close()
        except Exception:
            pass
