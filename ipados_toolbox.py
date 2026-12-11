#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""iPadOS 安装工具箱 — GUI（customtkinter 深色版，分页）

新增：从 GitHub Releases 检查更新 / 下载并替换自身。
版本号见 VERSION；仓库地址首次使用时填入，保存在 toolbox-state.json。
"""

import ctypes
import hashlib
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog

import customtkinter as ctk

import cloud
import instance_guard
import bilifix

VERSION = "1.5.2"
DEFAULT_REPO = "zhuyejun520/ipados-toolbox"
APP_TITLE = "iPadOS 安装工具箱"
PY_REL = Path("host") / "python" / "python.exe"
CREATE_NO_WINDOW = 0x08000000
ACCENT = "#3b8ed0"
ACCENT_HOVER = "#316fa8"
DANGER = "#b23b3b"
DANGER_HOVER = "#8f2f2f"
MUTED = "#2d2d2d"
MUTED_HOVER = "#3a3a3a"
PT_VERSION = "1"
BTN_W = 182
COL_W = 196

IPADOS_ACTIONS = [
    dict(group="准备", key="usb", title="安装 USB 驱动", kind="pnputil",
         desc="安装随包的已签名 WinUSB 驱动（需要管理员）"),
    dict(group="准备", key="validate", title="验证工具包", kind="python",
         script="validate_package.py", desc="校验资源包完整性"),

    dict(group="部署", key="plan", title="仅扫描和规划", kind="python",
         script="installer/launch.py", args=["--plan-only"],
         desc="只做设备扫描与分区规划，不写任何数据",
         feed_session=True, feed_ipsw=True),
    dict(group="部署", key="res", title="仅准备资源", kind="python",
         script="installer/launch.py", args=["--resources-only"],
         desc="只准备镜像与 Data 资源",
         feed_session=True, feed_ipsw=True),
    dict(group="部署", key="deploy", title="开始部署", kind="python",
         script="installer/launch.py", desc="完整部署：分区、格式化、写入、引导",
         confirm=True, danger=True, feed_yes=True, boot_guard=True,
         feed_session=True, feed_ipsw=True,
         confirm_text="即将清空 iPadOS 侧数据并写入系统。\n\n"
                      "首次运行会自动下载系统固件，之后复用。\n"
                      "开始前会先备份当前 boot 分区。\n\n确认开始部署？"),
    dict(group="部署", key="rebuild", title="重建部署", kind="python",
         script="installer/launch.py", args=["--rebuild"],
         desc="重建现有部署（保留 Android 侧）", confirm=True, danger=True,
         feed_yes=True, rebuild_choice=True, boot_guard=True,
         feed_session=True, feed_ipsw=True,
         confirm_text="即将重建 iPadOS 部署，Android 侧保留。\n\n"
                      "如果设备装过多系统引导，会先用备份还原 boot 再继续。\n\n确认继续？"),

    dict(group="故障恢复", key="fmt_fail", title="接续格式化失败", kind="python",
         script="installer/format_busy.py", desc="上次格式化失败时继续"),
    dict(group="故障恢复", key="fmt_busy", title="接续格式化占用", kind="python",
         script="installer/format_busy.py", desc="分区被占用时继续"),
    dict(group="故障恢复", key="payload", title="接续资源写入", kind="python",
         script="installer/payload_resume.py", desc="中断后继续写入镜像"),
    dict(group="故障恢复", key="collect", title="回收本轮日志", kind="python",
         script="installer/main.py", args=["collect", "--session", "{session}"],
         desc="回读本次部署日志", need_session=True),
    dict(group="故障恢复", key="screen", title="只读检查首屏", kind="python",
         script="installer/first_screen.py", desc="只读检查首屏，不改任何东西"),
    dict(group="故障恢复", key="progress", title="查看资源进度", kind="python",
         script="tools/resource_progress.py", desc="查看资源准备进度"),
]

VISOR_ACTIONS = [
    dict(key="visor_install", title="安装多系统引导", kind="python",
         script="installer.py", desc="备份 boot/ESP 并写入 Visor 引导",
         confirm=True, danger=True,
         confirm_text="将备份当前 boot 与 ESP，并把多系统引导写入 boot 分区。\n\n"
                      "设备需要已连 USB 并授权 root。\n\n确认安装？",
         stdin="yes\n1\n"),
    dict(key="visor_check", title="校验输入", kind="python",
         script="installer.py", args=["--check"],
         desc="只检测设备、分区与 boot 输入，不写入"),
    dict(key="visor_rollback", title="回滚引导", kind="python",
         script="installer.py", args=["--rollback"],
         desc="用备份还原 ESP 与 boot 分区", confirm=True, danger=True,
         confirm_text="将从备份还原完整 ESP 与 boot 镜像。\n\n确认回滚？",
         stdin="yes\n"),
]

IPADOS_GROUPS = ["准备", "部署", "故障恢复"]


def app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def state_file() -> Path:
    return app_dir() / "toolbox-state.json"


def load_state() -> dict:
    p = state_file()
    if p.is_file():
        try:
            return json.loads(p.read_text("utf-8"))
        except Exception:
            pass
    return {}


def save_state(st: dict):
    try:
        state_file().write_text(json.dumps(st, ensure_ascii=False, indent=2), "utf-8")
    except Exception:
        pass


def bundle_dir() -> Path:
    return Path(getattr(sys, "_MEIPASS", app_dir()))


def ensure_platform_tools() -> Path:
    dst = app_dir() / "platform-tools"
    src = bundle_dir() / "platform-tools"
    if not src.is_dir():
        return dst
    marker = dst / ".bundle-version"
    if marker.is_file():
        try:
            if marker.read_text("utf-8").strip() == PT_VERSION and (dst / "adb.exe").is_file():
                return dst
        except Exception:
            pass
    dst.mkdir(parents=True, exist_ok=True)
    for item in src.iterdir():
        try:
            target = dst / item.name
            if item.is_dir():
                shutil.copytree(item, target, dirs_exist_ok=True)
            else:
                shutil.copy2(item, target)
        except Exception:
            pass
    try:
        marker.write_text(PT_VERSION, "utf-8")
    except Exception:
        pass
    return dst


def find_kit_in(base: Path, which: str):
    """在 base 及其下一层子目录里找工具包根目录。

    两类包结构不同：
      iPadOS  → base/<某个目录>/installer.py
      Visor   → base/installer.py（散文件）
    所以先看 base 本身，再扫一层子目录。
    """
    if which == "ipados":
        hit = find_ipados_kit(base)
        if hit:
            return hit
    else:
        hit = find_visor_kit(base)
        if hit:
            return hit

    try:
        children = sorted([d for d in base.iterdir() if d.is_dir()])
    except Exception:
        return None
    for d in children:
        hit = find_ipados_kit(d) if which == "ipados" else find_visor_kit(d)
        if hit:
            return hit
    return None


def find_ipados_kit(base: Path):
    base = Path(base)
    seen = set()
    for c in [base] + [p.parent for p in base.rglob("host")]:
        if c in seen:
            continue
        seen.add(c)
        if (c / PY_REL).is_file() and (c / "installer").exists():
            return c
    return None


def find_visor_kit(base: Path):
    base = Path(base)
    seen = set()
    for c in [base] + [p.parent for p in base.rglob("installer.py")]:
        if c in seen:
            continue
        seen.add(c)
        if (c / "installer.py").is_file() and (c / "tools" / "python" / "python.exe").is_file():
            return c
    return None


def ui_font(size=13, bold=False):
    return ctk.CTkFont(family="Microsoft YaHei UI", size=size,
                       weight="bold" if bold else "normal")


def fmt_size(n: int) -> str:
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024 or unit == "GiB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024
    return f"{n:.1f} GiB"


def run_quiet(cmd, cwd=None, timeout=40):
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace",
                           creationflags=CREATE_NO_WINDOW, timeout=timeout)
        return (r.returncode, (r.stdout or "") + (r.stderr or ""))
    except Exception as e:
        return (-1, str(e))


# ---------------------------------------------------------------- 更新
def parse_ver(tag: str) -> tuple:
    nums = re.findall(r"\d+", tag or "")
    return tuple(int(x) for x in nums[:4]) if nums else (0,)


def github_latest(repo: str):
    """返回 (tag, release_dict)；失败抛异常。"""
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    req = urllib.request.Request(url, headers={
        "User-Agent": f"iPadOS-Toolbox/{VERSION}",
        "Accept": "application/vnd.github+json",
    })
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


def pick_asset(release: dict):
    assets = release.get("assets") or []
    exe = next((a for a in assets if a["name"].lower().endswith(".exe")), None)
    if exe:
        return exe
    z = next((a for a in assets if a["name"].lower().endswith(".zip")), None)
    return z


def download(url: str, dst: Path, progress=None):
    req = urllib.request.Request(url, headers={"User-Agent": f"iPadOS-Toolbox/{VERSION}"})
    with urllib.request.urlopen(req, timeout=60) as r, open(dst, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = r.read(262144)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            if progress:
                progress(done, total)
    return dst


def self_replace(new_exe: Path) -> bool:
    """用批处理延时替换自身并重启。"""
    cur = Path(sys.executable)
    bat = Path(tempfile.gettempdir()) / "ipados-toolbox-update.bat"
    script = f"""@echo off
chcp 65001 >nul
timeout /t 2 /nobreak >nul
:loop
del "{cur}" 2>nul
if exist "{cur}" (
  timeout /t 1 /nobreak >nul
  goto loop
)
copy /y "{new_exe}" "{cur}" >nul
start "" "{cur}"
del "%~f0"
"""
    try:
        bat.write_text(script, encoding="mbcs", errors="replace")
        subprocess.Popen(["cmd", "/c", str(bat)],
                         creationflags=CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS)
        return True
    except Exception:
        return False


# ---------------------------------------------------------------- boot 守卫
class BootGuard:
    def __init__(self, kit: Path, adb: Path, fb: Path, log=print):
        self.kit = kit
        self.adb = adb
        self.fb = fb
        self.dir = kit / "boot-backup"
        self.index = self.dir / "boot-index.json"
        self.lines = []
        self._sink = log

    def log(self, msg):
        self.lines.append(msg)
        try:
            self._sink(msg)
        except Exception:
            pass

    def _load(self):
        if self.index.is_file():
            try:
                return json.loads(self.index.read_text("utf-8"))
            except Exception:
                pass
        return {"boots": []}

    def _save(self, data):
        self.dir.mkdir(parents=True, exist_ok=True)
        self.index.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")

    def device_online(self):
        rc, out = run_quiet([str(self.adb), "devices"])
        return bool([l for l in out.splitlines()[1:] if "\tdevice" in l])

    def getprop(self, key):
        rc, out = run_quiet([str(self.adb), "shell", f"getprop {key}"])
        return out.strip() if rc == 0 else ""

    def current_boot_sha(self):
        rc, out = run_quiet([str(self.adb), "shell",
                             "su -c 'dd if=/dev/block/by-name/boot_a bs=1048576 2>/dev/null | sha256sum'"])
        m = re.search(r"([0-9a-f]{64})", out)
        return m.group(1) if m else None

    def backup(self):
        if not self.adb.is_file() or not self.device_online():
            self.log("× 设备未连接，无法备份")
            return None
        rc, out = run_quiet([str(self.adb), "shell", "su -c id"])
        if "uid=0" not in out:
            self.log("× 没有 root，无法读取 boot 分区")
            return None
        sha = self.current_boot_sha()
        if not sha:
            self.log("× 读取 boot 失败")
            return None
        data = self._load()
        for b in data["boots"]:
            if b["sha256"] == sha:
                self.log(f"boot 已备份过：{b['file']}")
                return b
        ver = self.getprop("ro.build.version.release") or "?"
        inc = self.getprop("ro.build.version.incremental") or "?"
        safe = re.sub(r"[^0-9A-Za-z._-]", "_", f"{ver}_{inc}")
        name = f"boot_{safe}_{time.strftime('%Y%m%d-%H%M%S')}.img"
        target = self.dir / name
        self.dir.mkdir(parents=True, exist_ok=True)
        self.log(f"正在备份 boot（Android {ver} / {inc}）…")
        run_quiet([str(self.adb), "shell",
                   "su -c 'dd if=/dev/block/by-name/boot_a of=/data/local/tmp/boot.bin bs=1048576 2>/dev/null'"])
        run_quiet([str(self.adb), "pull", "/data/local/tmp/boot.bin", str(target)], timeout=180)
        if not target.is_file() or target.stat().st_size < 1024 * 1024:
            self.log("× 备份失败")
            return None
        rec = {"file": name, "sha256": sha, "android": ver, "incremental": inc,
               "size": target.stat().st_size, "time": time.strftime("%Y-%m-%d %H:%M:%S")}
        data["boots"].append(rec)
        self._save(data)
        self.log(f"✓ 已备份 boot：{name}（{rec['size'] // 1048576} MiB）")
        return rec

    def import_boot(self):
        src = filedialog.askopenfilename(
            title="选择 boot.img（与当前 Android 版本一致的原始 boot）",
            filetypes=[("boot 镜像", "*.img"), ("所有文件", "*.*")])
        if not src:
            return None
        src = Path(src)
        ver = self.getprop("ro.build.version.release") or "?"
        inc = self.getprop("ro.build.version.incremental") or "?"
        safe = re.sub(r"[^0-9A-Za-z._-]", "_", f"{ver}_{inc}")
        name = f"boot_{safe}_imported_{time.strftime('%Y%m%d-%H%M%S')}.img"
        self.dir.mkdir(parents=True, exist_ok=True)
        target = self.dir / name
        try:
            shutil.copy2(src, target)
        except Exception as e:
            self.log(f"× 复制失败：{e}")
            return None
        sha = hashlib.sha256(target.read_bytes()).hexdigest()
        rec = {"file": name, "sha256": sha, "android": ver, "incremental": inc,
               "size": target.stat().st_size, "imported": True,
               "time": time.strftime("%Y-%m-%d %H:%M:%S")}
        data = self._load()
        data["boots"].append(rec)
        self._save(data)
        self.log(f"✓ 已导入 boot：{name}（{rec['size'] // 1048576} MiB，Android {ver}）")
        return rec

    def check(self):
        sha = self.current_boot_sha()
        if not sha:
            return "nodata", None
        data = self._load()
        for b in data["boots"]:
            if b["sha256"] == sha:
                return "match", b
        return ("differ" if data["boots"] else "missing"), (data["boots"][-1] if data["boots"] else None)

    def restore(self, rec):
        src = self.dir / rec["file"]
        if not src.is_file():
            self.log(f"× 备份文件不存在：{src}")
            return False
        self.log(f"正在还原 boot：{rec['file']}（Android {rec['android']}）")
        self.log("请求重启到 bootloader…")
        run_quiet([str(self.adb), "reboot", "bootloader"], timeout=30)
        self.log("等待 fastboot 枚举（最长 90 秒）…")
        fb_ok = False
        for i in range(45):
            time.sleep(2)
            rc, out = run_quiet([str(self.fb), "devices"], timeout=15)
            if "fastboot" in (out or "").lower():
                fb_ok = True
                self.log(f"✓ fastboot 已就绪（约 {i * 2 + 2} 秒）")
                break
            if i % 5 == 4:
                self.log(f"  仍在等待 fastboot…（{i * 2 + 2}s）")
        if not fb_ok:
            self.log("× 90 秒内未进入 fastboot，请检查数据线/驱动后重试")
            return False
        self.log(f"刷入 boot：{src.name}")
        rc, out = run_quiet([str(self.fb), "flash", "boot_ab", str(src)], timeout=600)
        ok = ("OKAY" in out) or ("Finished" in out)
        tail = out.strip().splitlines()[-1] if out.strip() else "无输出"
        self.log(("✓ " if ok else "× ") + f"fastboot flash boot_ab：{tail}")
        if not ok:
            return False
        self.log("刷写完成，重启回 Android…")
        run_quiet([str(self.fb), "reboot"], timeout=60)
        self.log("等待 Android 启动完成…")
        for i in range(30):
            time.sleep(6)
            if self.device_online():
                self.log(f"✓ 设备已回 Android（约 {(i + 1) * 6} 秒）")
                return True
            if i % 5 == 4:
                self.log(f"  仍在等待 Android…（{(i + 1) * 6}s）")
        self.log("! Android 3 分钟内未上线，请手动确认设备状态")
        return ok

    def _handle_missing(self, online: bool) -> bool:
        if online:
            ans = messagebox.askyesnocancel(
                APP_TITLE,
                "还没有 boot 备份。\n\n"
                "「是」：现在备份当前 boot（需要 root）\n"
                "「否」：手动导入一份 boot.img\n"
                "「取消」：中止部署")
            if ans is None:
                self.log("用户取消部署")
                return False
            if ans:
                if not self.backup():
                    messagebox.showerror(APP_TITLE, "备份失败，部署已中止")
                    return False
            else:
                if not self.import_boot():
                    messagebox.showerror(APP_TITLE, "未导入 boot，部署已中止")
                    return False
            return True
        if messagebox.askyesno(
                APP_TITLE,
                "还没有 boot 备份，而且设备当前未连接。\n\n"
                "「是」：手动导入一份 boot.img 再继续\n"
                "「否」：中止部署（连上设备后再试）"):
            if not self.import_boot():
                messagebox.showerror(APP_TITLE, "未导入 boot，部署已中止")
                return False
            return True
        self.log("设备未连接且未导入 boot，部署中止")
        return False

    def prepare(self, mode: str) -> bool:
        if not self.adb.is_file():
            self.log("× 找不到 adb.exe")
            return False
        data = self._load()
        online = self.device_online()
        self.log(f"设备在线：{online}；已有 boot 备份：{len(data['boots'])} 份")
        if not data["boots"]:
            return self._handle_missing(online)
        if not online:
            self.log("× 设备未连接，跳过 boot 校验（已有备份可后续还原）")
            return True
        state, rec = self.check()
        self.log(f"boot 校验：{state}")
        if state == "match":
            self.log(f"✓ 当前 boot 与备份一致（{rec['file']}）")
            return True
        if state == "nodata":
            self.log("× 读不到 boot（无 root？），无法校验")
            return True
        self.log("! 当前 boot 与备份不一致，判定为被多系统引导替换")
        if messagebox.askyesno(APP_TITLE,
                               "检测到 boot 已被多系统引导修改。\n\n"
                               f"备份：{rec['file']}（Android {rec['android']}）\n"
                               "是否先用该备份还原 boot，再继续部署？\n\n"
                               "（选「否」会带着被修改的 boot 继续，重建后大概率仍卡 logo）"):
            if not self.restore(rec):
                messagebox.showerror(APP_TITLE, "还原失败，部署已中止")
                return False
            state2, rec2 = self.check()
            self.log(f"还原后校验：{state2}")
            if state2 != "match":
                if not messagebox.askyesno(APP_TITLE, "还原后 boot 仍与备份不一致，是否继续？"):
                    return False
            ver = self.getprop("ro.build.version.release")
            if rec2 and ver and rec2["android"] != ver:
                if not messagebox.askyesno(APP_TITLE,
                                           f"设备 Android {ver} 与 boot 备份的 "
                                           f"{rec2['android']} 不一致。\n\n继续部署？"):
                    return False
            return True
        if not messagebox.askyesno(APP_TITLE, "boot 未还原，仍要继续部署吗？"):
            return False
        return True


class RunWindow(ctk.CTkToplevel):
    def __init__(self, master, title, cmd, cwd, stdin_text, prelude=None):
        super().__init__(master)
        self.title(title)
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        self.geometry(f"{min(1000, int(sw * 0.72))}x{min(760, int(sh * 0.78))}")
        self.minsize(720, 480)
        self.configure(fg_color="#141414")
        self.cmd = cmd
        self.cwd = cwd
        self.stdin_text = stdin_text
        self.prelude = list(prelude or [])
        self.proc = None
        self.q = queue.Queue()
        self._build()
        self.transient(master)
        self.lift()
        self.after(120, self._start)
        self.after(80, self._pump)

    def _build(self):
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.pack(fill="x", padx=16, pady=(14, 6))
        ctk.CTkLabel(head, text=self.title(), font=ui_font(18, True)).pack(side="left")
        self.lbl_state = ctk.CTkLabel(head, text="运行中", font=ui_font(12), text_color="#8ab4f8")
        self.lbl_state.pack(side="right")
        self.bar = ctk.CTkProgressBar(self, height=8, corner_radius=4)
        self.bar.pack(fill="x", padx=16, pady=(0, 8))
        self.bar.configure(mode="indeterminate")
        self.bar.start()
        self.logbox = ctk.CTkTextbox(self, corner_radius=10, font=("Consolas", 12),
                                     fg_color="#111111", text_color="#d6d6d6", wrap="word")
        self.logbox.pack(fill="both", expand=True, padx=16, pady=(0, 10))
        self.logbox.configure(state="disabled")
        foot = ctk.CTkFrame(self, fg_color="transparent")
        foot.pack(fill="x", padx=16, pady=(0, 14))
        ctk.CTkLabel(foot, text="命令：" + " ".join(Path(c).name for c in self.cmd),
                     font=ui_font(11), text_color="#6f6f6f").pack(side="left")
        self.btn_close = ctk.CTkButton(foot, text="关闭", width=88, height=34,
                                       corner_radius=8, font=ui_font(13),
                                       fg_color=MUTED, hover_color=MUTED_HOVER,
                                       state="disabled", command=self.destroy)
        self.btn_close.pack(side="right")
        self.btn_stop = ctk.CTkButton(foot, text="停止", width=88, height=34,
                                      corner_radius=8, font=ui_font(13),
                                      fg_color=DANGER, hover_color=DANGER_HOVER,
                                      command=self.stop)
        self.btn_stop.pack(side="right", padx=8)

    def log(self, text):
        self.logbox.configure(state="normal")
        self.logbox.insert("end", text + "\n")
        self.logbox.see("end")
        self.logbox.configure(state="disabled")

    def _start(self):
        if self.prelude:
            self.log("—— boot 守卫 ——")
            for line in self.prelude:
                self.log(line)
            self.log("—— 开始执行 ——")
            self.log("")
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        self.log("$ " + " ".join(self.cmd))
        if self.stdin_text.strip():
            self.log("自动应答：" + " | ".join(x or "<空>" for x in self.stdin_text.splitlines()))
        self.log("")
        try:
            self.proc = subprocess.Popen(
                self.cmd, cwd=str(self.cwd), stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
                env=env, creationflags=CREATE_NO_WINDOW)
            if self.stdin_text:
                try:
                    self.proc.stdin.write(self.stdin_text)
                    self.proc.stdin.flush()
                except Exception:
                    pass
            try:
                self.proc.stdin.close()
            except Exception:
                pass
            threading.Thread(target=self._reader, daemon=True).start()
        except Exception as e:
            self.log(f"× 启动失败：{e}")
            self._finish(-1)

    def _reader(self):
        try:
            for line in self.proc.stdout:
                self.q.put(("log", line.rstrip("\r\n")))
        except Exception as e:
            self.q.put(("log", f"读取输出失败：{e}"))
        try:
            rc = self.proc.wait()
        except Exception:
            rc = -1
        self.q.put(("done", rc))

    def _pump(self):
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "log":
                    self.log(payload)
                elif kind == "done":
                    self._finish(payload)
        except queue.Empty:
            pass
        if self.winfo_exists():
            self.after(80, self._pump)

    def _finish(self, rc):
        self.bar.stop()
        self.bar.configure(mode="determinate")
        self.bar.set(1 if rc == 0 else 0)
        ok = rc == 0
        self.lbl_state.configure(text="完成" if ok else f"结束（退出码 {rc}）",
                                 text_color="#7ddc7d" if ok else "#e08a8a")
        self.log("")
        self.log(f"{'✓ 完成' if ok else '× 结束'}（退出码 {rc}）")
        self.btn_stop.configure(state="disabled")
        self.btn_close.configure(state="normal")
        self.proc = None

    def stop(self):
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.kill()
                self.log("已请求停止")
            except Exception as e:
                self.log(f"停止失败：{e}")


class Toolbox(ctk.CTk):
    def __init__(self):
        super().__init__()
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")
        self.title(APP_TITLE)
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        w, h = min(1180, int(sw * 0.86)), min(980, int(sh * 0.88))
        self.geometry(f"{w}x{h}+{max(0, (sw - w) // 2)}+{max(0, (sh - h) // 2 - 20)}")
        self.minsize(980, 720)
        self.configure(fg_color="#141414")

        self.pt = ensure_platform_tools()
        self.adb = self.pt / "adb.exe"
        self.fb = self.pt / "fastboot.exe"

        self.ipados_kit = None
        self.visor_kit = None
        self.run_win = None

        head = ctk.CTkFrame(self, fg_color="transparent")
        head.pack(fill="x", padx=18, pady=(12, 4))
        ctk.CTkLabel(head, text="iPadOS 安装工具箱", font=ui_font(22, True)).pack(side="left")
        self.btn_update = ctk.CTkButton(
            head, text=f"v{VERSION} · 检查更新", width=150, height=28,
            corner_radius=8, font=ui_font(11), fg_color=MUTED, hover_color=MUTED_HOVER,
            command=self.check_update)
        self.btn_update.pack(side="right")
        self.lbl_state = ctk.CTkLabel(head, text="就绪", font=ui_font(12), text_color="#888")
        self.lbl_state.pack(side="right", padx=(0, 10))

        self._check_instances()

        self.tabs = ctk.CTkTabview(self, corner_radius=12, fg_color="#161616",
                                   segmented_button_selected_color=ACCENT,
                                   segmented_button_selected_hover_color=ACCENT_HOVER,
                                   height=60)
        self.tabs.pack(fill="both", expand=True, padx=18, pady=(0, 8))
        self.tab_ipados = self.tabs.add("安装 iPadOS")
        self.tab_visor = self.tabs.add("多系统引导")
        self.tab_cloud = self.tabs.add("云端下载")
        self.tab_apps = self.tabs.add("安装应用")

        self._build_ipados(self.tab_ipados)
        self._build_visor(self.tab_visor)
        self._build_cloud(self.tab_cloud)
        self._build_apps(self.tab_apps)

        self.lbl_status = ctk.CTkLabel(self, text="就绪", font=ui_font(12),
                                       text_color="#9a9a9a", anchor="w")
        self.lbl_status.pack(fill="x", padx=18, pady=(0, 10))

        self._auto_detect()

    # ============================================================ 更新
    def check_update(self):
        st = load_state()
        repo = (st.get("update_repo") or "").strip() or DEFAULT_REPO
        if repo.count("/") != 1:
            messagebox.showerror(APP_TITLE, f"更新地址无效：{repo}")
            return
        self.btn_update.configure(text="检查中…", state="disabled")
        self.lbl_status.configure(text=f"正在检查 {repo} 的最新版本…")
        threading.Thread(target=self._check_worker, args=(repo,), daemon=True).start()

    def _check_worker(self, repo: str):
        try:
            rel = github_latest(repo)
        except urllib.error.HTTPError as e:
            code = e.code
            msg = {404: "仓库或 Release 不存在", 403: "GitHub API 限流，稍后再试"}.get(code, f"HTTP {code}")
            self.after(0, lambda: self._update_done(None, msg))
            return
        except Exception as e:
            self.after(0, lambda: self._update_done(None, f"网络错误：{e}"))
            return
        self.after(0, lambda: self._update_done(rel, None))

    def _update_done(self, rel, err):
        self.btn_update.configure(text=f"v{VERSION} · 检查更新", state="normal")
        if err:
            self.lbl_status.configure(text=f"检查更新失败：{err}")
            messagebox.showerror(APP_TITLE, f"检查更新失败：\n{err}")
            return
        tag = rel.get("tag_name") or "?"
        latest = parse_ver(tag)
        cur = parse_ver(VERSION)
        asset = pick_asset(rel)
        body = (rel.get("body") or "").strip()
        info = f"当前版本：v{VERSION}\n最新版本：{tag}\n\n"
        if body:
            info += body[:600] + ("\n…" if len(body) > 600 else "") + "\n\n"
        if latest <= cur:
            self.lbl_status.configure(text=f"已是最新版本（{tag}）")
            messagebox.showinfo(APP_TITLE, info + "已经是最新版本。")
            return
        if not asset:
            messagebox.showwarning(APP_TITLE, info + "该 Release 没有 .exe / .zip 附件，无法自动更新。")
            return
        if not messagebox.askyesno(APP_TITLE,
                                   info + f"附件：{asset['name']}（{fmt_size(asset.get('size', 0))}）\n\n"
                                          "下载并替换当前程序？程序会自动重启。"):
            return
        self.btn_update.configure(text="下载中…", state="disabled")
        self.lbl_status.configure(text=f"正在下载 {asset['name']}…")
        threading.Thread(target=self._download_worker, args=(asset,), daemon=True).start()

    def _download_worker(self, asset):
        try:
            tmp = Path(tempfile.gettempdir()) / asset["name"]
            download(asset["browser_download_url"], tmp,
                     progress=lambda d, t: self.after(0, lambda: self.lbl_status.configure(
                         text=f"下载中 {fmt_size(d)}" + (f" / {fmt_size(t)}" if t else ""))))
            new_exe = tmp
            if tmp.suffix.lower() == ".zip":
                with zipfile.ZipFile(tmp) as zf:
                    exe_name = next((n for n in zf.namelist() if n.lower().endswith(".exe")), None)
                    if not exe_name:
                        self.after(0, lambda: self._update_failed("压缩包里没有 exe"))
                        return
                    extracted = tmp.parent / Path(exe_name).name
                    with zf.open(exe_name) as src, open(extracted, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    new_exe = extracted
            if not self_replace(new_exe):
                self.after(0, lambda: self._update_failed("无法启动替换脚本"))
                return
            self.after(0, lambda: self.lbl_status.configure(text="更新已就绪，程序即将重启…"))
            self.after(1500, self.destroy)
        except Exception as e:
            self.after(0, lambda: self._update_failed(str(e)))

    def _update_failed(self, msg):
        self.btn_update.configure(text=f"v{VERSION} · 检查更新", state="normal")
        self.lbl_status.configure(text=f"更新失败：{msg}")
        messagebox.showerror(APP_TITLE, f"更新失败：\n{msg}")

    # ============================================================ 云端下载
    def _build_cloud(self, parent):
        scroll = ctk.CTkScrollableFrame(parent, fg_color="transparent",
                                        scrollbar_button_color="#333",
                                        scrollbar_button_hover_color="#444")
        scroll.pack(fill="both", expand=True)

        card = self._card(scroll, "云端资源库")
        row = ctk.CTkFrame(card, fg_color="transparent")
        row.pack(fill="x")
        self.btn_cloud_refresh = self._btn(row, "刷新列表", self.refresh_cloud, 110)
        self.btn_cloud_refresh.pack(side="left")
        self.btn_cloud_all = self._btn(row, "全部下载", self.download_all_cloud, 110, muted=True)
        self.btn_cloud_all.pack(side="left", padx=8)
        self.lbl_cloud_state = ctk.CTkLabel(row, text="未加载", font=ui_font(12),
                                            text_color="#777", anchor="w")
        self.lbl_cloud_state.pack(side="left", padx=10, fill="x", expand=True)

        self.cloud_list = ctk.CTkScrollableFrame(card, fg_color="#161616",
                                                 height=320, corner_radius=10)
        self.cloud_list.pack(fill="both", expand=True, pady=(10, 0))

        self.cloud_bar = ctk.CTkProgressBar(card, height=8, corner_radius=4)
        self.cloud_bar.pack(fill="x", pady=(10, 0))
        self.cloud_bar.set(0)
        self.lbl_cloud_progress = ctk.CTkLabel(card, text="", font=ui_font(11),
                                               text_color="#9a9a9a", anchor="w")
        self.lbl_cloud_progress.pack(fill="x", pady=(4, 0))

        note = ctk.CTkFrame(scroll, fg_color="#1e1e1e", corner_radius=14)
        note.pack(fill="x", padx=4, pady=(0, 10))
        ctk.CTkLabel(note, text="说明", font=ui_font(14, True),
                     text_color="#8ab4f8").pack(anchor="w", padx=16, pady=(10, 4))
        ctk.CTkLabel(note,
                     text="· 资源来自 GitHub 仓库 zhuyejun520/nabu-cloud\n"
                          "· 大于 2 GiB 的文件会拆成 7z 分卷，下载后自动合并解压\n"
                          "· 下载保存在程序目录的 cloud-download 文件夹\n"
                          "· 全部下载耗时取决于你的带宽",
                     font=ui_font(12), text_color="#9a9a9a", justify="left",
                     anchor="w").pack(fill="x", padx=18, pady=(0, 12))

    # ============================================================ 哔哩哔哩黑屏修复
    def fix_bilibili(self):
        z = filedialog.askopenfilename(
            title="选择哔哩哔哩黑屏修复补丁包",
            filetypes=[("补丁包", "*.zip"), ("所有文件", "*.*")])
        if not z:
            return

        def work():
            import tempfile, zipfile
            tmp = Path(tempfile.mkdtemp(prefix="bilifix-"))
            try:
                with zipfile.ZipFile(z) as zf:
                    zf.extractall(tmp)
                patch = bilifix.load_patch(tmp)
            except Exception as e:
                self.after(0, lambda: messagebox.showerror(
                    APP_TITLE, "补丁包无效：\n\n%s" % e))
                return

            def prog(stage, pct):
                self.after(0, lambda: (
                    self.lbl_ios_progress.configure(text=stage, text_color="#9a9a9a"),
                    self.ios_bar.set((pct or 0) / 100.0)))

            # 先试直接替换已安装应用
            force = False
            while True:
                try:
                    prog("检查设备访问权限…", 5)
                    res = bilifix.patch_via_afc(patch, serial=self._ios_serial,
                                                progress=prog, force=force)
                    msg = res.get("message", "完成")
                    if res.get("backup"):
                        msg += "\n\n原文件已备份为 BiliBiliTweak.dylib.bak-toolbox"
                    self.after(0, lambda: (
                        self.ios_bar.set(1),
                        self.lbl_ios_progress.configure(text="修复完成", text_color="#7ddc7d"),
                        messagebox.showinfo(APP_TITLE, msg)))
                    return
                except bilifix.UnknownSourceError as e:
                    ans = [None]

                    def ask(err=e):
                        ans[0] = messagebox.askyesno(
                            APP_TITLE,
                            "设备上这个 dylib 的摘要不在补丁作者的已知列表里：\n\n"
                            "%s\n（%d 字节）\n\n"
                            "已知的是：\n  %s\n  %s\n\n"
                            "白名单来自作者自己环境的版本，和你装的去广告版不同属正常。\n"
                            "是否仍然替换？（会先备份原文件，可随时恢复）"
                            % (err.sha, err.size,
                               "46eadfce1d121fa6…", "680608538bb126e5…"))

                    self.after(0, ask)
                    while ans[0] is None:
                        time.sleep(0.2)
                    if ans[0]:
                        force = True
                        continue
                    direct_err = "用户取消了强制替换"
                    break
                except Exception as e:
                    direct_err = str(e)
                    break

            # 回退：重打包 IPA 再安装
            def fallback():
                if not messagebox.askyesno(
                        APP_TITLE,
                        "无法直接修改设备上的应用：\n%s\n\n"
                        "改用第二种方式：把一个官方 8.90.1 的 IPA 打上补丁再安装。\n"
                        "需要一个已包含 BiliBiliTweak.dylib 的原始 8.90.1 IPA。\n\n"
                        "现在选择这个 IPA 吗？" % direct_err[:200]):
                    self.lbl_ios_progress.configure(text="已取消", text_color="#8a8a8a")
                    return
                ipa = filedialog.askopenfilename(
                    title="选择哔哩哔哩 8.90.1 原始 IPA",
                    filetypes=[("iOS 应用包", "*.ipa"), ("所有文件", "*.*")])
                if not ipa:
                    return

                def rebuild():
                    out = Path(ipa).with_name(Path(ipa).stem + "-bili-fix.ipa")
                    try:
                        bilifix.patch_ipa(patch, ipa, out, progress=prog)
                        prog("正在安装到设备…", 92)
                        import iosapp
                        iosapp.install_ipa(out, serial=self._ios_serial, progress=prog)
                        self.after(0, lambda: (
                            self.ios_bar.set(1),
                            self.lbl_ios_progress.configure(
                                text="已重新打包并安装", text_color="#7ddc7d"),
                            messagebox.showinfo(
                                APP_TITLE,
                                "完成。\n\n新 IPA 保存在：\n%s\n\n"
                                "从多任务里彻底关掉哔哩哔哩后重新打开。" % out)))
                    except Exception as e:
                        self.after(0, lambda: (
                            self.ios_bar.set(0),
                            self.lbl_ios_progress.configure(
                                text=str(e)[:120], text_color="#e08a8a"),
                            messagebox.showerror(APP_TITLE, "失败：\n\n%s" % e)))

                threading.Thread(target=rebuild, daemon=True).start()

            self.after(0, fallback)

        threading.Thread(target=work, daemon=True).start()

    # ============================================================ 多实例检测
    def _check_instances(self):
        """启动时检测是否已有其它实例。有则询问：关闭它们，还是退出自己。"""
        try:
            others = instance_guard.find_other_instances()
        except Exception:
            return
        if not others:
            return

        n = len(others)
        keep = messagebox.askyesno(
            APP_TITLE,
            f"检测到还有 {n} 个工具箱进程在运行。\n\n"
            "多个实例会互相抢占 iPad 的安装通道，导致安装卡住。\n\n"
            "是 —— 关闭其它进程，只保留当前这个\n"
            "否 —— 退出当前这个，保留其它",
            icon="warning")
        if keep:
            ok, fail = instance_guard.kill_instances(others)
            if fail:
                messagebox.showwarning(
                    APP_TITLE,
                    f"已关闭 {ok} 个，还有 {fail} 个没能关闭。\n"
                    "请手动在任务管理器里结束「iPadOS安装工具箱」。")
        else:
            self.destroy()
            sys.exit(0)

    # ============================================================ 安装应用
    def _build_apps(self, parent):
        scroll = ctk.CTkScrollableFrame(parent, fg_color="transparent",
                                        scrollbar_button_color="#333")
        scroll.pack(fill="both", expand=True)

        card = self._card(scroll, "设备")
        row = ctk.CTkFrame(card, fg_color="transparent")
        row.pack(fill="x")
        self._btn(row, "检测 iPad", self.detect_ios, 110).pack(side="left")
        self._btn(row, "列出已装应用", self.show_ios_apps, 130, muted=True).pack(side="left", padx=8)
        self._btn(row, "诊断", self.diagnose_ios, 70, muted=True).pack(side="left")
        self.lbl_ios_state = ctk.CTkLabel(row, text="未检测", font=ui_font(12),
                                          text_color="#777", anchor="w")
        self.lbl_ios_state.pack(side="left", padx=10, fill="x", expand=True)

        hint = ctk.CTkFrame(card, fg_color="#242018", corner_radius=10)
        hint.pack(fill="x", pady=(10, 0))
        ctk.CTkLabel(hint,
                     text="首次连接时，iPadOS 桌面会弹出「要信任此电脑吗」——请点「信任」，否则无法安装。\n"
                          "设备需解锁，且 Windows 上的 Apple Mobile Device Service 要在运行。",
                     font=ui_font(11), text_color="#c8b06a", justify="left",
                     anchor="w").pack(fill="x", padx=14, pady=10)

        card2 = self._card(scroll, "安装 IPA")
        row2 = ctk.CTkFrame(card2, fg_color="transparent")
        row2.pack(fill="x")
        self._btn(row2, "选择 IPA 文件", self.pick_ipa, 130).pack(side="left")
        self.btn_ios_install = self._btn(row2, "开始安装", self.install_ipa_selected, 110)
        self.btn_ios_install.pack(side="left", padx=8)
        self._btn(row2, "B站黑屏修复", self.fix_bilibili, 120, muted=True).pack(side="left")
        self.lbl_ipa_path = ctk.CTkLabel(card2, text="未选择文件", font=ui_font(11),
                                         text_color="#8a8a8a", anchor="w")
        self.lbl_ipa_path.pack(fill="x", pady=(8, 0))

        self.ios_bar = ctk.CTkProgressBar(card2, height=8, corner_radius=4)
        self.ios_bar.pack(fill="x", pady=(10, 0))
        self.ios_bar.set(0)
        self.lbl_ios_progress = ctk.CTkLabel(card2, text="", font=ui_font(11),
                                             text_color="#9a9a9a", anchor="w")
        self.lbl_ios_progress.pack(fill="x", pady=(4, 0))

        card3 = self._card(scroll, "已安装应用")
        self.ios_apps_box = ctk.CTkScrollableFrame(card3, fg_color="#161616",
                                                   height=240, corner_radius=10)
        self.ios_apps_box.pack(fill="both", expand=True)
        ctk.CTkLabel(self.ios_apps_box, text="点上方「列出已装应用」加载",
                     font=ui_font(11), text_color="#666").pack(pady=20)

        self._ios_serial = None
        self._ipa_selected = None

    def diagnose_ios(self):
        """输出诊断信息，帮助定位"点了信任仍识别不到"。"""
        win = ctk.CTkToplevel(self)
        win.title("设备诊断")
        win.geometry("760x560")
        win.transient(self)
        box = ctk.CTkTextbox(win, font=("Consolas", 11), wrap="none")
        box.pack(fill="both", expand=True, padx=12, pady=12)

        def put(t=""):
            box.insert("end", t + "\n")
            box.see("end")

        def work():
            import iosapp
            put("=== 环境 ===")
            try:
                info = iosapp.diagnose()
            except Exception as e:
                put("诊断失败：%s" % e)
                return

            put("Apple Mobile Device Service : %s"
                % ("运行中" if info["service_running"] else "未运行 ← 需要启动"))
            put("配对记录数量               : %d" % len(info["pair_records"]))
            for r in info["pair_records"][:6]:
                put("    %s" % r)
            put("")
            put("=== USB 上的 Apple 设备 ===")
            if info["usb_devices"]:
                for d in info["usb_devices"]:
                    put("  %s" % d)
                if not any("Mobile Device" in d for d in info["usb_devices"]):
                    put("  ! 没看到 Apple Mobile Device — 驱动可能没装好")
            else:
                put("  （没有匹配 Apple 的设备）")
            put("")
            put("=== usbmuxd 枚举 ===")
            put("设备数: %d" % info["raw_count"])
            if info.get("error"):
                put("  错误: %s" % info["error"])
            for d in info["devices"]:
                put("  serial=%s" % d["serial"])
                put("  type=%s  id=%s" % (d["connection_type"], d["device_id"]))
                put("  raw=%s" % d["repr"])
            put("")
            put("=== 判定 ===")
            if not info["service_running"]:
                put("✗ 服务没运行 — 先装 iTunes/Apple Devices，或在服务里启动")
            elif info["raw_count"] == 0:
                put("✗ usbmuxd 看不到设备。逐一排查：")
                put("  1. 换一根确定能传数据的数据线（充电线不行）")
                put("  2. 拔下重插，换个 USB 口，别用 Hub")
                put("  3. iPad 解锁后重新点「信任此电脑」")
                put("  4. 设备管理器 → 通用串行总线设备，看 Apple Mobile Device 是否带黄叹号")
                put("  5. 装了 iTunes 但驱动没装：重装 iTunes 或 Apple Devices")
                put("  6. 关闭 爱思助手 / iMazing / 沙漏 等占用 usbmuxd 的软件")
            else:
                put("✓ usbmuxd 已看到设备，问题可能在配对记录")
                put("  可尝试：删除 %s 下的 plist 后重新插线配对"
                    % r"C:\ProgramData\Apple\Lockdown")

        threading.Thread(target=work, daemon=True).start()

    def detect_ios(self):
        self.lbl_ios_state.configure(text="正在检测…", text_color="#9a9a9a")

        def work():
            try:
                import iosapp
                if not iosapp.start_service():
                    self.after(0, lambda: self.lbl_ios_state.configure(
                        text="Apple Mobile Device Service 未运行", text_color="#e08a8a"))
                    return
                devs = iosapp.list_devices()
                if not devs:
                    self.after(0, lambda: self.lbl_ios_state.configure(
                        text="未发现设备 —— 点右侧「诊断」看具体原因",
                        text_color="#e08a8a"))
                    return
                d = devs[0]
                self._ios_serial = d["serial"]
                info = iosapp.pair(serial=self._ios_serial, timeout=90)
                txt = "%s · %s · iOS %s" % (
                    info.get("device_name") or info["serial"],
                    info.get("product_type", ""), info.get("ios_version", ""))
                self.after(0, lambda: self.lbl_ios_state.configure(
                    text="已连接：" + txt, text_color="#7ddc7d"))
            except Exception as e:
                msg = str(e)
                if "PairingDialog" in msg or "trust" in msg.lower() or "信任" in msg:
                    msg = "等待你在设备上点「信任此电脑」后重试"
                self.after(0, lambda: self.lbl_ios_state.configure(
                    text="连接失败：" + msg[:80], text_color="#e08a8a"))

        threading.Thread(target=work, daemon=True).start()

    def show_ios_apps(self):
        self.lbl_ios_progress.configure(text="正在读取应用列表…", text_color="#9a9a9a")

        def work():
            try:
                import iosapp
                apps = iosapp.list_apps(serial=self._ios_serial)
                self.after(0, lambda: self._render_ios_apps(apps))
            except Exception as e:
                self.after(0, lambda: self.lbl_ios_progress.configure(
                    text="读取失败：" + str(e)[:80], text_color="#e08a8a"))

        threading.Thread(target=work, daemon=True).start()

    def _render_ios_apps(self, apps):
        for w in self.ios_apps_box.winfo_children():
            w.destroy()
        if not apps:
            ctk.CTkLabel(self.ios_apps_box, text="没有第三方应用",
                         font=ui_font(11), text_color="#666").pack(pady=20)
            self.lbl_ios_progress.configure(text="0 个应用", text_color="#8a8a8a")
            return
        self.lbl_ios_progress.configure(text="%d 个应用" % len(apps), text_color="#7ddc7d")
        for a in apps:
            row = ctk.CTkFrame(self.ios_apps_box, fg_color="transparent")
            row.pack(fill="x", padx=6, pady=2)
            ctk.CTkLabel(row, text=a["name"], font=ui_font(12), anchor="w",
                         width=300).pack(side="left")
            ctk.CTkLabel(row, text=a["version"], font=ui_font(10),
                         text_color="#777", width=70).pack(side="left")
            ctk.CTkButton(row, text="卸载", width=56, height=24, corner_radius=6,
                          font=ui_font(10), fg_color="#4a2020", hover_color="#5a2828",
                          command=lambda b=a["bundle_id"]: self.uninstall_ios(b)).pack(side="right")

    def uninstall_ios(self, bundle_id):
        if not messagebox.askyesno(APP_TITLE, f"卸载 {bundle_id}？"):
            return
        try:
            import iosapp
            iosapp.uninstall(bundle_id, serial=self._ios_serial)
            self.lbl_ios_progress.configure(text="已卸载 " + bundle_id, text_color="#7ddc7d")
            self.show_ios_apps()
        except Exception as e:
            self.lbl_ios_progress.configure(text="卸载失败：" + str(e)[:80],
                                            text_color="#e08a8a")

    def pick_ipa(self):
        f = filedialog.askopenfilename(title="选择 IPA",
                                       filetypes=[("iOS 应用包", "*.ipa"), ("所有文件", "*.*")])
        if not f:
            return
        self._ipa_selected = Path(f)
        self.lbl_ipa_path.configure(text=str(self._ipa_selected), text_color="#c8c8c8")

    def install_ipa_selected(self):
        if not self._ipa_selected or not Path(self._ipa_selected).is_file():
            messagebox.showwarning(APP_TITLE, "先选择一个 .ipa 文件")
            return
        self.install_ipa_file(Path(self._ipa_selected))

    def install_ipa_file(self, ipa: Path):
        if not messagebox.askyesno(
                APP_TITLE,
                "安装前请确认：\n\n"
                "1. iPad 已用数据线连到电脑\n"
                "2. iPad 已解锁\n"
                "3. 如果屏幕弹出「要信任此电脑吗」，点「信任」\n\n"
                "准备好后点「是」开始安装。"):
            return

        self.lbl_ios_progress.configure(text="准备中…", text_color="#9a9a9a")
        self.ios_bar.set(0.02)

        def work():
            try:
                import iosapp

                def prog(stage, pct):
                    self.after(0, lambda: (
                        self.lbl_ios_progress.configure(text=stage, text_color="#9a9a9a"),
                        self.ios_bar.set((pct or 0) / 100.0)))

                iosapp.install_ipa(ipa, serial=self._ios_serial, progress=prog)
                self.after(0, lambda: (
                    self.ios_bar.set(1),
                    self.lbl_ios_progress.configure(
                        text="安装成功：" + ipa.name, text_color="#7ddc7d")))
                self.show_ios_apps()
            except Exception as e:
                self.after(0, lambda: (
                    self.ios_bar.set(0),
                    self.lbl_ios_progress.configure(
                        text=str(e)[:160], text_color="#e08a8a")))

        threading.Thread(target=work, daemon=True).start()

    def refresh_cloud(self):
        self.lbl_cloud_state.configure(text="正在读取云端列表…")
        threading.Thread(target=self._cloud_fetch, daemon=True).start()

    def _cloud_fetch(self):
        try:
            import cloud
            items = cloud.list_items()
            self.after(0, lambda: self._render_cloud(items))
        except Exception as e:
            self.after(0, lambda: self.lbl_cloud_state.configure(
                text=f"读取失败：{e}", text_color="#e08a8a"))

    def _render_cloud(self, items):
        for w in self.cloud_list.winfo_children():
            w.destroy()
        if not items:
            self.lbl_cloud_state.configure(text="云端暂无资源", text_color="#777")
            return

        total = sum(i["size"] for i in items)
        self.lbl_cloud_state.configure(
            text=f"{len(items)} 项，共 {fmt_size(total)}", text_color="#7ddc7d")
        self._cloud_items = items

        # 按文件夹分组，默认收起
        groups = {}
        for it in items:
            groups.setdefault(it["folder"] or "未分类", []).append(it)

        self._folder_bodies = {}
        self._folder_arrows = {}

        for folder in sorted(groups):
            kids = sorted(groups[folder], key=lambda x: x["name"])
            fsize = sum(k["size"] for k in kids)

            head = ctk.CTkFrame(self.cloud_list, fg_color="#232323", corner_radius=8)
            head.pack(fill="x", padx=6, pady=(8, 2))

            arrow = ctk.CTkLabel(head, text="▸", font=ui_font(13, True),
                                 text_color="#8ab4f8", width=20)
            arrow.pack(side="left", padx=(10, 2), pady=6)
            title = ctk.CTkLabel(head, text=f"{folder}",
                                 font=ui_font(13, True), text_color="#8ab4f8", anchor="w")
            title.pack(side="left", pady=6)
            ctk.CTkLabel(head, text=f"{len(kids)} 项 · {fmt_size(fsize)}",
                         font=ui_font(11), text_color="#8a8a8a").pack(side="left", padx=10)
            ctk.CTkButton(head, text="全部下载", width=84, height=26, corner_radius=6,
                          font=ui_font(11),
                          command=lambda ks=kids: self._download_group(ks)).pack(side="right", padx=10)

            body = ctk.CTkFrame(self.cloud_list, fg_color="transparent")
            # 默认不 pack，即收起

            for it in kids:
                row = ctk.CTkFrame(body, fg_color="transparent")
                row.pack(fill="x", padx=(36, 10), pady=2)
                name = it["name"] + (f"  (分卷×{len(it['parts'])})" if it["split"] else "")
                ctk.CTkLabel(row, text=name, font=ui_font(12), anchor="w",
                             width=420).pack(side="left")
                ctk.CTkLabel(row, text=fmt_size(it["size"]), font=ui_font(11),
                             text_color="#8a8a8a", width=90).pack(side="left")
                ctk.CTkButton(row, text="下载", width=64, height=26, corner_radius=6,
                              font=ui_font(11),
                              command=lambda x=it: self.download_cloud_item(x)).pack(side="right")

            self._folder_bodies[folder] = body
            self._folder_arrows[folder] = arrow

            def toggle(f=folder, b=body, a=arrow):
                if b.winfo_ismapped():
                    b.pack_forget()
                    a.configure(text="▸")
                else:
                    b.pack(fill="x", after=head)
                    a.configure(text="▾")

            for w in (head, arrow, title):
                w.bind("<Button-1>", lambda e, t=toggle: t())
                w.bind("<Double-Button-1>", lambda e, t=toggle: t())

    def _toggle_folder(self, folder):
        body = getattr(self, "_folder_bodies", {}).get(folder)
        arrow = getattr(self, "_folder_arrows", {}).get(folder)
        if body is None:
            return
        if body.winfo_ismapped():
            body.pack_forget()
            if arrow:
                arrow.configure(text="▸")
        else:
            body.pack(fill="x")
            if arrow:
                arrow.configure(text="▾")

    def _download_group(self, kids):
        if not kids:
            return
        total = sum(k["size"] for k in kids)
        if not messagebox.askyesno(APP_TITLE,
                                   f"下载这一组 {len(kids)} 项，共 {fmt_size(total)}？"):
            return
        threading.Thread(target=self._cloud_worker, args=(kids,), daemon=True).start()

    def download_all_cloud(self):
        items = getattr(self, "_cloud_items", None)
        if not items:
            messagebox.showwarning(APP_TITLE, "列表还没加载，先点「刷新列表」")
            return
        total = sum(i["size"] for i in items)
        if not messagebox.askyesno(APP_TITLE,
                                   f"将下载 {len(items)} 项，共 {fmt_size(total)}。\n\n"
                                   f"保存到：{cloud.default_download_dir()}\n\n开始？"):
            return
        threading.Thread(target=self._cloud_worker, args=(items,), daemon=True).start()

    def download_cloud_item(self, item):
        threading.Thread(target=self._cloud_worker, args=([item],), daemon=True).start()

    def _cloud_worker(self, items):
        import cloud
        out = cloud.default_download_dir()
        out.mkdir(parents=True, exist_ok=True)
        total = sum(i["size"] for i in items)
        done_base = 0

        for it in items:
            folder = it["folder"]
            target_dir = (out / folder) if folder else out
            target_dir.mkdir(parents=True, exist_ok=True)

            self.after(0, lambda t=it["name"]: self.lbl_cloud_progress.configure(
                text=f"下载 {t}…", text_color="#9a9a9a"))

            part_files = []
            for part in it["parts"]:
                try:
                    # 分卷下载到临时目录，普通文件直接落到目标目录
                    if it["split"]:
                        dest = out / ".parts" / part
                    else:
                        dest = target_dir / it["name"]

                    def prog(d, t, base=done_base):
                        self.after(0, lambda: (
                            self.cloud_bar.set((base + d) / max(total, 1)),
                            self.lbl_cloud_progress.configure(
                                text=f"{fmt_size(base + d)} / {fmt_size(total)}")))

                    f = cloud.download_asset(part, dest, progress=prog)
                    part_files.append(f)
                    done_base += f.stat().st_size
                except Exception as e:
                    self.after(0, lambda m=str(e): self.lbl_cloud_progress.configure(
                        text=f"下载失败：{m}", text_color="#e08a8a"))
                    return

            if it["split"] and part_files:
                self.after(0, lambda t=it["name"]: self.lbl_cloud_progress.configure(
                    text=f"解压 {t}…", text_color="#9a9a9a"))
                ok = cloud.extract_7z(part_files[0], target_dir)
                for f in part_files:
                    try:
                        f.unlink()
                    except Exception:
                        pass
                self.after(0, lambda o=ok: self.lbl_cloud_progress.configure(
                    text="解压完成" if o else "解压失败（需要 7-Zip）",
                    text_color="#7ddc7d" if o else "#e08a8a"))

        self.after(0, lambda: (
            self.cloud_bar.set(1),
            self.lbl_cloud_progress.configure(
                text=f"全部完成，保存于 {out}", text_color="#7ddc7d")))

        # 下载完成后，若含 IPA 则询问是否安装
        ipas = []
        for it in items:
            folder = it["folder"]
            target = (out / folder) if folder else out
            for name in ([it["name"]] if not it["split"] else []):
                fp = target / name
                if fp.suffix.lower() == ".ipa" and fp.is_file():
                    ipas.append(fp)
        if ipas:
            def ask():
                for fp in ipas:
                    if messagebox.askyesno(APP_TITLE,
                                           f"已下载 {fp.name}\n\n现在安装到 iPad？"):
                        self.install_ipa_file(fp)
            self.after(0, ask)

    # ============================================================ 通用
    def _card(self, parent, title):
        wrapper = ctk.CTkFrame(parent, fg_color="#1e1e1e", corner_radius=14)
        wrapper.pack(fill="x", padx=4, pady=(4, 10))
        ctk.CTkLabel(wrapper, text=title, font=ui_font(14, True),
                     text_color="#8ab4f8").pack(anchor="w", padx=16, pady=(10, 4))
        inner = ctk.CTkFrame(wrapper, fg_color="transparent")
        inner.pack(fill="x", padx=12, pady=(0, 12))
        return inner

    def _btn(self, parent, text, cmd, width=BTN_W, danger=False, muted=False):
        return ctk.CTkButton(
            parent, text=text, width=width, height=38, corner_radius=9,
            font=ui_font(13, True), command=cmd,
            fg_color=DANGER if danger else (MUTED if muted else ACCENT),
            hover_color=DANGER_HOVER if danger else (MUTED_HOVER if muted else ACCENT_HOVER))

    def _matrix(self, card, acts, runner):
        matrix = ctk.CTkFrame(card, fg_color="transparent")
        matrix.pack(fill="x")
        for c in range(3):
            matrix.grid_columnconfigure(c, minsize=COL_W, weight=0)
        for i, a in enumerate(acts):
            b = self._btn(matrix, a["title"], (lambda x=a: runner(x)),
                          width=BTN_W, danger=a.get("danger", False))
            b.grid(row=i // 3, column=i % 3, padx=(0, 8), pady=5, sticky="w")
        desc = "    ".join(f"{a['title']}：{a['desc']}" for a in acts)
        ctk.CTkLabel(card, text=desc, font=ui_font(11), text_color="#6f6f6f",
                     wraplength=980, justify="left").pack(anchor="w", pady=(6, 0))

    # ============================================================ iPadOS 页
    def _build_ipados(self, parent):
        scroll = ctk.CTkScrollableFrame(parent, fg_color="transparent",
                                        scrollbar_button_color="#333",
                                        scrollbar_button_hover_color="#444")
        scroll.pack(fill="both", expand=True)

        card = self._card(scroll, "iPadOS 资源包")
        row = ctk.CTkFrame(card, fg_color="transparent")
        row.pack(fill="x")
        self.btn_ip_import = self._btn(row, "导入资源包", lambda: self.import_kit("ipados"), 118)
        self.btn_ip_import.pack(side="left")
        self.btn_ip_open = self._btn(row, "打开目录", lambda: self.open_kit("ipados"), 96, muted=True)
        self.btn_ip_open.configure(state="disabled")
        self.btn_ip_open.pack(side="left", padx=8)
        self.btn_boot = self._btn(row, "boot 管理", self.show_boots, 96, muted=True)
        self.btn_boot.pack(side="left", padx=8)
        self.lbl_ip_kit = ctk.CTkLabel(row, text="尚未导入", font=ui_font(12),
                                       text_color="#777", anchor="w")
        self.lbl_ip_kit.pack(side="left", padx=10, fill="x", expand=True)

        fw = ctk.CTkFrame(card, fg_color="transparent")
        fw.pack(fill="x", pady=(10, 0))
        self.btn_ipsw = self._btn(fw, "导入固件", self.import_ipsw, 118)
        self.btn_ipsw.pack(side="left")
        self.btn_ipsw_clear = self._btn(fw, "清除", self.clear_ipsw, 72, muted=True)
        self.btn_ipsw_clear.pack(side="left", padx=8)
        self.lbl_ipsw = ctk.CTkLabel(fw, text="未导入固件（将自动从 Apple 下载）",
                                     font=ui_font(12), text_color="#777", anchor="w")
        self.lbl_ipsw.pack(side="left", padx=10, fill="x", expand=True)

        for group in IPADOS_GROUPS:
            card = self._card(scroll, group)
            acts = [a for a in IPADOS_ACTIONS if a["group"] == group]
            self._matrix(card, acts, self.run_ipados)

    # ============================================================ Visor 页
    def _build_visor(self, parent):
        scroll = ctk.CTkScrollableFrame(parent, fg_color="transparent",
                                        scrollbar_button_color="#333",
                                        scrollbar_button_hover_color="#444")
        scroll.pack(fill="both", expand=True)

        card = self._card(scroll, "多系统引导资源包")
        row = ctk.CTkFrame(card, fg_color="transparent")
        row.pack(fill="x")
        self.btn_vi_import = self._btn(row, "导入资源包", lambda: self.import_kit("visor"), 118)
        self.btn_vi_import.pack(side="left")
        self.btn_vi_open = self._btn(row, "打开目录", lambda: self.open_kit("visor"), 96, muted=True)
        self.btn_vi_open.configure(state="disabled")
        self.btn_vi_open.pack(side="left", padx=8)
        self.lbl_vi_kit = ctk.CTkLabel(row, text="尚未导入", font=ui_font(12),
                                       text_color="#777", anchor="w")
        self.lbl_vi_kit.pack(side="left", padx=10, fill="x", expand=True)

        card = self._card(scroll, "引导管理")
        matrix = ctk.CTkFrame(card, fg_color="transparent")
        matrix.pack(fill="x")
        for c in range(3):
            matrix.grid_columnconfigure(c, minsize=COL_W, weight=0)
        for i, a in enumerate(VISOR_ACTIONS):
            b = self._btn(matrix, a["title"], (lambda x=a: self.run_visor(x)),
                          width=BTN_W, danger=a.get("danger", False))
            b.grid(row=0, column=i, padx=(0, 8), pady=5, sticky="w")
        ctk.CTkLabel(card, text="    ".join(f"{a['title']}：{a['desc']}" for a in VISOR_ACTIONS),
                     font=ui_font(11), text_color="#6f6f6f", wraplength=980,
                     justify="left").pack(anchor="w", pady=(6, 0))

        note = ctk.CTkFrame(scroll, fg_color="#1e1e1e", corner_radius=14)
        note.pack(fill="x", padx=4, pady=(0, 10))
        ctk.CTkLabel(note, text="说明", font=ui_font(14, True),
                     text_color="#8ab4f8").pack(anchor="w", padx=16, pady=(10, 4))
        ctk.CTkLabel(note,
                     text="· 安装前设备需连接 USB、已授权 root，并在「安装 iPadOS」页装好 iPadOS\n"
                          "· 安装会备份当前 boot 与整棵 ESP，失败可用「回滚引导」还原\n"
                          "· 安装后 boot 分区会被替换，回到「安装 iPadOS」页重建会先自动还原 boot\n"
                          "· adb / fastboot 由工具箱自带（platform-tools 已释放到程序目录）",
                     font=ui_font(12), text_color="#9a9a9a", justify="left",
                     anchor="w").pack(fill="x", padx=18, pady=(0, 12))

    # ============================================================ 更新
    def check_update(self):
        st = load_state()
        repo = (st.get("update_repo") or "").strip() or DEFAULT_REPO
        if repo.count("/") != 1:
            messagebox.showerror(APP_TITLE, f"更新地址无效：{repo}")
            return
        self.btn_update.configure(text="检查中…", state="disabled")
        self.lbl_status.configure(text=f"正在检查 {repo} 的最新版本…")
        threading.Thread(target=self._check_worker, args=(repo,), daemon=True).start()

    def _check_worker(self, repo: str):
        try:
            rel = github_latest(repo)
        except urllib.error.HTTPError as e:
            code = e.code
            msg = {404: "仓库或 Release 不存在", 403: "GitHub API 限流，稍后再试"}.get(code, f"HTTP {code}")
            self.after(0, lambda: self._update_done(None, msg))
            return
        except Exception as e:
            self.after(0, lambda: self._update_done(None, f"网络错误：{e}"))
            return
        self.after(0, lambda: self._update_done(rel, None))

    def _update_done(self, rel, err):
        self.btn_update.configure(text=f"v{VERSION} · 检查更新", state="normal")
        if err:
            self.lbl_status.configure(text=f"检查更新失败：{err}")
            messagebox.showerror(APP_TITLE, f"检查更新失败：\n{err}")
            return
        tag = rel.get("tag_name") or "?"
        latest = parse_ver(tag)
        cur = parse_ver(VERSION)
        asset = pick_asset(rel)
        body = (rel.get("body") or "").strip()
        info = f"当前版本：v{VERSION}\n最新版本：{tag}\n\n"
        if body:
            info += body[:600] + ("\n…" if len(body) > 600 else "") + "\n\n"
        if latest <= cur:
            self.lbl_status.configure(text=f"已是最新版本（{tag}）")
            messagebox.showinfo(APP_TITLE, info + "已经是最新版本。")
            return
        if not asset:
            messagebox.showwarning(APP_TITLE, info + "该 Release 没有 .exe / .zip 附件，无法自动更新。")
            return
        if not messagebox.askyesno(APP_TITLE,
                                   info + f"附件：{asset['name']}（{fmt_size(asset.get('size', 0))}）\n\n"
                                          "下载并替换当前程序？程序会自动重启。"):
            return
        self.btn_update.configure(text="下载中…", state="disabled")
        self.lbl_status.configure(text=f"正在下载 {asset['name']}…")
        threading.Thread(target=self._download_worker, args=(asset,), daemon=True).start()

    def _download_worker(self, asset):
        try:
            tmp = Path(tempfile.gettempdir()) / asset["name"]
            download(asset["browser_download_url"], tmp,
                     progress=lambda d, t: self.after(0, lambda: self.lbl_status.configure(
                         text=f"下载中 {fmt_size(d)}" + (f" / {fmt_size(t)}" if t else ""))))
            new_exe = tmp
            if tmp.suffix.lower() == ".zip":
                with zipfile.ZipFile(tmp) as zf:
                    exe_name = next((n for n in zf.namelist() if n.lower().endswith(".exe")), None)
                    if not exe_name:
                        self.after(0, lambda: self._update_failed("压缩包里没有 exe"))
                        return
                    extracted = tmp.parent / Path(exe_name).name
                    with zf.open(exe_name) as src, open(extracted, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    new_exe = extracted
            if not self_replace(new_exe):
                self.after(0, lambda: self._update_failed("无法启动替换脚本"))
                return
            self.after(0, lambda: self.lbl_status.configure(text="更新已就绪，程序即将重启…"))
            self.after(1500, self.destroy)
        except Exception as e:
            self.after(0, lambda: self._update_failed(str(e)))

    def _update_failed(self, msg):
        self.btn_update.configure(text=f"v{VERSION} · 检查更新", state="normal")
        self.lbl_status.configure(text=f"更新失败：{msg}")
        messagebox.showerror(APP_TITLE, f"更新失败：\n{msg}")

    # ============================================================ 资源包 / 固件
    def _auto_detect(self):
        k = find_ipados_kit(app_dir())
        if k:
            self.set_kit("ipados", k)
        v = find_visor_kit(app_dir())
        if v:
            self.set_kit("visor", v)
        self._refresh_ipsw()

    def _refresh_ipsw(self):
        st = load_state()
        p = st.get("ipsw")
        if p and Path(p).is_file():
            self.lbl_ipsw.configure(
                text=f"{Path(p).name}  （{fmt_size(Path(p).stat().st_size)}）",
                text_color="#7ddc7d")
            self.btn_ipsw.configure(text="更换固件")
        else:
            self.lbl_ipsw.configure(text="未导入固件（将自动从 Apple 下载）", text_color="#777")
            self.btn_ipsw.configure(text="导入固件")

    def import_ipsw(self):
        p = filedialog.askopenfilename(
            title="选择系统固件（IPSW）",
            filetypes=[("IPSW 固件", "*.ipsw"), ("所有文件", "*.*")])
        if not p:
            return
        st = load_state()
        st["ipsw"] = p
        save_state(st)
        self._refresh_ipsw()
        self.lbl_status.configure(text=f"已导入固件：{Path(p).name}")

    def clear_ipsw(self):
        st = load_state()
        st.pop("ipsw", None)
        save_state(st)
        self._refresh_ipsw()
        self.lbl_status.configure(text="已清除固件，将自动下载")

    def import_kit(self, which):
        title = "选择 iPadOS 资源包" if which == "ipados" else "选择多系统引导资源包"
        z = filedialog.askopenfilename(title=title,
                                       filetypes=[("资源包", "*.zip"), ("所有文件", "*.*")])
        if not z:
            return
        # 两类包结构不同：iPadOS 解压后自带一层目录，Visor 解压后是一堆散文件。
        # 统一解到程序目录下的 tool 子文件夹，避免散文件污染根目录，
        # 也不会和已经导入的另一套包混在一起。
        dest = app_dir() / "tool"
        # 同一套包重复导入时先清掉旧的 tool 目录，避免残留文件干扰
        try:
            if dest.exists():
                import shutil
                shutil.rmtree(dest, ignore_errors=True)
        except Exception:
            pass
        try:
            dest.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            messagebox.showerror(APP_TITLE, f"无法创建 tool 目录：{e}")
            return

        btn = self.btn_ip_import if which == "ipados" else self.btn_vi_import
        btn.configure(state="disabled")
        self.lbl_status.configure(text=f"正在解压 {Path(z).name} 到 tool/ …")
        threading.Thread(target=self._unzip, args=(which, Path(z), dest), daemon=True).start()

    def _unzip(self, which, z, dest):
        try:
            with zipfile.ZipFile(z) as zf:
                names = zf.namelist()
                total = len(names)
                for i, n in enumerate(names, 1):
                    zf.extract(n, dest)
                    if i % 80 == 0 or i == total:
                        self.after(0, lambda i=i, t=total: self.lbl_status.configure(
                            text=f"解压中 {i}/{t}"))
            kit = find_kit_in(dest, which)
            if not kit:
                listing = ""
                try:
                    listing = "\n\n顶层内容：\n" + "\n".join(
                        p.name + ("/" if p.is_dir() else "")
                        for p in sorted(dest.iterdir())[:12])
                except Exception:
                    pass
                self.after(0, lambda: messagebox.showerror(
                    APP_TITLE,
                    "解压完成，但没有找到可用的工具包根目录。"
                    + listing
                    + "\n\n如果包里只有一层目录，请确认它包含 installer.py；"
                      "如果是压缩包套压缩包，请先解压一层再导入。"))
                self.after(0, lambda: self.btn_ip_import.configure(state="normal"))
                self.after(0, lambda: self.btn_vi_import.configure(state="normal"))
                return
            self.after(0, lambda k=kit, w=which: self.set_kit(w, k))
        except Exception as e:
            self.after(0, lambda: messagebox.showerror(APP_TITLE, f"解压失败：{e}"))
            self.after(0, lambda: self.btn_ip_import.configure(state="normal"))
            self.after(0, lambda: self.btn_vi_import.configure(state="normal"))

    def set_kit(self, which, kit):
        if which == "ipados":
            self.ipados_kit = kit
            self.lbl_ip_kit.configure(text=str(kit), text_color="#7ddc7d")
            self.btn_ip_open.configure(state="normal")
            self.btn_ip_import.configure(state="normal")
        else:
            self.visor_kit = kit
            self.lbl_vi_kit.configure(text=str(kit), text_color="#7ddc7d")
            self.btn_vi_open.configure(state="normal")
            self.btn_vi_import.configure(state="normal")
        self.lbl_status.configure(text=f"已就绪：{kit.name}")

    def open_kit(self, which):
        kit = self.ipados_kit if which == "ipados" else self.visor_kit
        if kit:
            os.startfile(kit)

    def kill_adb(self):
        try:
            r = subprocess.run(["taskkill", "/F", "/IM", "adb.exe"],
                               capture_output=True, text=True,
                               creationflags=CREATE_NO_WINDOW, timeout=10)
            out = (r.stdout or "") + (r.stderr or "")
            n = sum(1 for l in out.splitlines() if "SUCCESS" in l.upper() or "成功" in l)
            return f"已结束 {n} 个 adb.exe" if n else "未发现 adb.exe"
        except Exception as e:
            return f"清理 adb 出错：{e}"

    def show_boots(self):
        if not self.ipados_kit:
            messagebox.showwarning(APP_TITLE, "请先导入 iPadOS 资源包")
            return
        data = BootGuard(self.ipados_kit, self.adb, self.fb)._load()
        if not data["boots"]:
            messagebox.showinfo(APP_TITLE, "还没有 boot 备份。\n\n"
                                           "执行「开始部署」时会提示备份或导入（需要 root）。")
            return
        lines = [f"{b['file']}\n  Android {b['android']} / {b['incremental']}\n  "
                 f"{b['size'] // 1048576} MiB  {b['time']}\n  {b['sha256'][:16]}…"
                 for b in data["boots"]]
        messagebox.showinfo(APP_TITLE, "已备份的 boot：\n\n" + "\n\n".join(lines))

    def _busy_guard(self):
        if self.run_win and self.run_win.winfo_exists():
            messagebox.showinfo(APP_TITLE, "已有一个任务窗口在运行，请先处理它。")
            self.run_win.lift()
            return False
        return True

    # ============================================================ 执行
    def run_ipados(self, act):
        if not self.ipados_kit:
            messagebox.showwarning(APP_TITLE,
                                   "还没有 iPadOS 工具包。\n\n"
                                   "请在本页点「导入资源包」选择 zip，\n"
                                   "或把 exe 放进工具包目录后再打开。")
            return
        if not self._busy_guard():
            return
        if act.get("confirm"):
            if not messagebox.askyesno(APP_TITLE, act.get("confirm_text", "确认执行？")):
                return

        args = list(act.get("args", []))
        if act.get("need_session"):
            s = filedialog.askdirectory(title="选择本次部署的工作目录")
            if not s:
                return
            args = [s if x == "{session}" else x for x in args]

        self.lbl_status.configure(text=self.kill_adb())

        if act["kind"] == "pnputil":
            d = self.ipados_kit / "host" / "usb-driver"
            if not list(d.glob("*.inf")):
                messagebox.showerror(APP_TITLE, "host\\usb-driver 下没有 .inf 文件")
                return
            rc = ctypes.windll.shell32.ShellExecuteW(
                None, "runas", "pnputil.exe",
                f'/add-driver "{d}" /subdirs /install', str(self.ipados_kit), 1)
            messagebox.showinfo(APP_TITLE,
                                f"已请求管理员权限安装驱动（返回值 {rc}）。\n"
                                "结果请在系统通知或事件查看器里确认。")
            return

        prelude = []
        if act.get("boot_guard"):
            guard = BootGuard(self.ipados_kit, self.adb, self.fb,
                              log=lambda m: self.lbl_status.configure(text=m))
            if not guard.prepare("rebuild" if act.get("rebuild_choice") else "deploy"):
                self.run_win = RunWindow(self, "boot 守卫（已中止）", ["cmd", "/c", "echo aborted"],
                                         self.ipados_kit, "", prelude=guard.lines)
                self.lbl_status.configure(text="部署已中止（boot 校验未通过）")
                return
            prelude = guard.lines

        py = self.ipados_kit / PY_REL
        if not py.is_file():
            messagebox.showerror(APP_TITLE, f"缺少内置 Python：\n{py}")
            return

        lines = []
        if act.get("rebuild_choice"):
            lines.append("1")
        if act.get("feed_session"):
            lines.append("")
        if act.get("feed_ipsw"):
            ipsw = (load_state().get("ipsw") or "").strip()
            lines.append(ipsw)
        if act.get("feed_yes"):
            lines.append("yes")
        stdin_text = "\n".join(lines) + "\n" if lines else ""

        cmd = [str(py), "-X", "utf8", str(self.ipados_kit / act["script"])] + args
        self.run_win = RunWindow(self, act["title"], cmd, self.ipados_kit,
                                 stdin_text, prelude=prelude)
        self.lbl_status.configure(text=f"正在运行：{act['title']}")

    def run_visor(self, act):
        if not self.visor_kit:
            messagebox.showwarning(APP_TITLE,
                                   "还没有多系统引导工具包。\n\n"
                                   "请在本页点「导入资源包」选择 Nabu-Visor-Installer 的 zip。")
            return
        if not self._busy_guard():
            return
        if act.get("confirm"):
            if not messagebox.askyesno(APP_TITLE, act.get("confirm_text", "确认执行？")):
                return
        self.lbl_status.configure(text=self.kill_adb())
        py = self.visor_kit / "tools" / "python" / "python.exe"
        if not py.is_file():
            messagebox.showerror(APP_TITLE, f"缺少内置 Python：\n{py}")
            return
        cmd = [str(py), "-X", "utf8", str(self.visor_kit / act["script"])] + list(act.get("args", []))
        self.run_win = RunWindow(self, act["title"], cmd, self.visor_kit, act.get("stdin", ""))
        self.lbl_status.configure(text=f"正在运行：{act['title']}")


if __name__ == "__main__":
    Toolbox().mainloop()
