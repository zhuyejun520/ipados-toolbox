#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""多实例检测。

PyInstaller onefile 运行时会有两个同名进程（bootstrap 父进程 + 实际子进程），
所以判断"另一个实例"时必须排除自己所在的这一对。
"""

import os
import sys
from pathlib import Path


def _exe_name() -> str:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).name
    return "iPadOS安装工具箱.exe"


def find_other_instances() -> list:
    """返回其他实例的 PID 列表（已排除自己这一对父子进程）。"""
    try:
        import psutil
    except ImportError:
        return []

    name = _exe_name()
    me = psutil.Process(os.getpid())
    mine = {me.pid}

    # 父进程同名 → 是 onefile 的 bootstrap，算自己
    try:
        parent = me.parent()
        while parent is not None:
            if parent.name() == name:
                mine.add(parent.pid)
                break
            parent = parent.parent()
    except Exception:
        pass

    others = []
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            if proc.info["name"] != name:
                continue
            pid = proc.info["pid"]
            if pid in mine:
                continue
            others.append(pid)
        except Exception:
            continue
    return others


def kill_instances(pids: list) -> tuple:
    """结束指定进程，返回 (成功数, 失败数)。"""
    try:
        import psutil
    except ImportError:
        return 0, len(pids)

    ok = fail = 0
    for pid in pids:
        try:
            proc = psutil.Process(pid)
            proc.terminate()
            try:
                proc.wait(timeout=4)
            except Exception:
                proc.kill()
            ok += 1
        except Exception:
            fail += 1
    return ok, fail
