# iPadOS 安装工具箱

小米平板 5（nabu）的 iPadOS 部署工具，图形界面封装。

![Version](https://img.shields.io/badge/version-1.1.0-blue)
![License](https://img.shields.io/badge/license-GPL--3.0-green)

## 功能

- **安装 iPadOS**：设备扫描、分区规划、格式化、写入系统镜像、引导
- **多系统引导**：基于 Nabu-Visor 的 Android + iPadOS 双系统引导（安装 / 校验 / 回滚）
- **故障恢复**：接续格式化、接续写入、回收日志、首屏只读检查
- **boot 守卫**：部署前自动备份 boot；检测到被多系统引导替换时，先 fastboot 还原再继续
- **固件导入**：网络慢时可跳过 Apple CDN，直接使用本地 IPSW
- **在线更新**：从本仓库 Releases 检查并自动更新

## 下载

前往 [Releases](https://github.com/zhuyejun520/ipados-toolbox/releases) 下载最新的
`iPadOS-Toolbox-vX.Y.Z.exe`，双击即用（内置 adb / fastboot，首次运行自动释放到程序目录）。

## 使用

1. 双击 `iPadOS安装工具箱.exe`
2. 「安装 iPadOS」页点「导入资源包」，选择 `hackios010-Installer` 或 `hackios054-Installer` 的 zip
3. （可选）点「导入固件」选择本地 `.ipsw`，避免在线下载
4. 需要双系统时，切到「多系统引导」页导入 `Nabu-Visor-Installer` 的 zip
5. 点「开始部署」或「重建部署」

## 前提

- 小米平板 5（nabu），bootloader 已解锁
- Android 侧已 root（Magisk）
- USB 调试已授权

## 目录结构

```
ipados_toolbox.py      主程序（GUI）
publish_github.py      发布到 GitHub 的辅助脚本
LICENSE                GPL-3.0
```

运行时会在 exe 同目录生成：

```
platform-tools/   从 exe 内释放的 adb / fastboot
toolbox-state.json  固件路径、更新仓库等配置
boot-backup/       boot 分区备份与索引
<资源包目录>/      解压后的工具包
```

## 源码构建

```bash
pip install customtkinter pyinstaller
pyinstaller --onefile --windowed --name "iPadOS安装工具箱"   --collect-all customtkinter --add-data "C:\platform-tools;platform-tools"   ipados_toolbox.py
```

## 许可

本项目以 **GNU General Public License v3.0** 发布，详见 [LICENSE](LICENSE)。

你需要遵守 GPL-3.0 的条款：可以自由使用、修改、分发，但分发时必须提供源代码并保留同样的许可。

## 免责声明

本项目仅用于在**自己拥有的设备**上部署系统。刷机有风险，可能导致设备无法启动、数据丢失；
使用前请自行备份，并确认已理解每一步的作用。
