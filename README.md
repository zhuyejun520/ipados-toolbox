# iPadOS 安装工具箱

小米平板 5（nabu）的 iPadOS 部署工具，图形界面封装。

## 功能

- **安装 iPadOS**：设备扫描、分区规划、格式化、写入系统镜像、引导
- **多系统引导**：基于 Nabu-Visor 的 Android + iPadOS 双系统引导（安装 / 校验 / 回滚）
- **故障恢复**：接续格式化、接续写入、回收日志、首屏只读检查
- **boot 守卫**：部署前自动备份 boot，检测到被多系统引导替换时先还原再继续
- **固件导入**：网络慢时可跳过 Apple CDN，直接使用本地 IPSW
- **在线更新**：从本仓库 Releases 检查并自动更新

## 使用

1. 下载最新 Release 里的 `iPadOS安装工具箱.exe`
2. 双击运行（内置 adb/fastboot，首次运行自动释放到程序目录）
3. 「安装 iPadOS」页导入 `hackios010-Installer` / `hackios054-Installer` 资源包
4. 需要固件时点「导入固件」选择本地 `.ipsw`
5. 点「开始部署」

## 前提

- 小米平板 5（nabu），bootloader 已解锁
- Android 侧已 root（Magisk）
- USB 调试已授权

## 版本

当前 v1.1.0
