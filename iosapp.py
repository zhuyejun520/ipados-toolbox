#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""通过 usbmuxd 与 iPadOS 设备通信：配对、列出应用、安装 IPA。

iOS 侧要求：
  1. 设备解锁，插 USB，桌面弹出「要信任此电脑吗」时点「信任」
  2. Windows 上 Apple Mobile Device Service 必须在运行
     （随 iTunes / Apple Devices 安装，工具箱可自动拉起）
"""

import os
import platform
import subprocess
import threading
import time
from pathlib import Path


class IOSError(Exception):
    pass


def _service_running() -> bool:
    try:
        r = subprocess.run(["sc", "query", "Apple Mobile Device Service"],
                           capture_output=True, text=True, timeout=8)
        return "RUNNING" in r.stdout.upper()
    except Exception:
        return False


def start_service() -> bool:
    """尝试拉起 Apple Mobile Device Service（需要管理员权限）。"""
    if _service_running():
        return True
    for cmd in (["sc", "start", "Apple Mobile Device Service"],
                ["net", "start", "Apple Mobile Device Service"]):
        try:
            subprocess.run(cmd, capture_output=True, timeout=15)
            time.sleep(1.5)
            if _service_running():
                return True
        except Exception:
            continue
    return False


def list_devices(timeout: int = 10) -> list:
    """返回 [{serial, connection_type, device_id}]，空列表表示没设备。"""
    try:
        from pymobiledevice3.usbmux import list_devices as mux_devices
        out = []
        for d in mux_devices():
            if getattr(d, "connection_type", "") == "USB":
                out.append({
                    "serial": getattr(d, "serial", ""),
                    "connection_type": getattr(d, "connection_type", ""),
                    "device_id": getattr(d, "device_id", 0),
                })
        return out
    except ImportError as e:
        raise IOSError("缺少 pymobiledevice3：%s" % e)
    except Exception as e:
        raise IOSError("枚举设备失败：%s" % e)


def _connect(serial: str | None = None, udid: str | None = None):
    """create_using_usbmux 只接受 serial / identifier，没有 udid。"""
    from pymobiledevice3.lockdown import create_using_usbmux
    kwargs = {"label": "iPadOS-Toolbox"}
    if serial:
        kwargs["serial"] = serial
    elif udid:
        kwargs["identifier"] = udid
    return create_using_usbmux(**kwargs)


def pair(serial: str | None = None, timeout: int = 60) -> dict:
    """建立信任配对。设备会弹出「信任此电脑」。

    返回 {serial, product_type, ios_version, device_name}
    """
    if not start_service():
        raise IOSError("Apple Mobile Device Service 没有运行，请先安装 iTunes 或 Apple Devices")
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            lockdown = _connect(serial=serial)
            info = {
                "serial": lockdown.identifier or (serial or ""),
                "device_name": lockdown.all_values.get("DeviceName", ""),
                "product_type": lockdown.all_values.get("ProductType", ""),
                "ios_version": lockdown.all_values.get("ProductVersion", ""),
            }
            lockdown.close()
            return info
        except Exception as e:
            last = e
            # 未点信任时抛 PairingDialogResponsePendingError，等用户操作
            time.sleep(2)
    raise IOSError("配对超时（%ds）。请在设备上点「信任此电脑」后重试：%s"
                   % (timeout, last))


def list_apps(serial: str | None = None) -> list:
    """列出已安装的第三方应用。"""
    from pymobiledevice3.services.installation_proxy import InstallationProxyService
    lockdown = _connect(serial=serial)
    try:
        svc = InstallationProxyService(lockdown)
        apps = svc.get_apps(application_type="User")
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


def install_ipa(ipa_path: str | Path, serial: str | None = None,
                progress=None) -> bool:
    """安装 IPA。progress(stage:str, pct:int|None) 用于界面反馈。"""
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
        progress("正在配对（设备上若弹窗请点「信任」）…", 15)
    lockdown = _connect(serial=serial)

    try:
        svc = InstallationProxyService(lockdown)
        if progress:
            progress("正在上传安装包…", 30)
        # 加超时：InstallationProxy 在设备忙/多实例时可能永久阻塞
        import concurrent.futures as _cf
        with _cf.ThreadPoolExecutor(max_workers=1) as pool:
            fut = pool.submit(svc.install_from_local, str(ipa))
            fut.result(timeout=300)
        if progress:
            progress("安装完成", 100)
        return True
    except Exception as e:
        msg = str(e)
        if type(e).__name__ in ("TimeoutError", "_ReenterThreadPoolExecutor"):
            raise IOSError("安装超时（300 秒）。常见原因：设备锁屏、另一个工具箱实例占用、或数据线接触不良")
        if "ApplicationVerificationFailed" in msg or "profile" in msg.lower():
            raise IOSError(
                "安装被拒绝：缺少有效签名。\n"
                "iPadOS 上需要 AppSync Unified（越狱环境）或使用已签名 IPA。\n"
                "原始错误：%s" % msg[:200])
        if "PasswordProtected" in msg:
            raise IOSError("设备已锁屏，请解锁后重试")
        raise IOSError("安装失败：%s" % msg[:300])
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
