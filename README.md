# 小睿 CM360（RTD1296）→ Linux 6.6 + 飞牛 fnOS

<p align="center">
  <strong>把小睿 CM360（Realtek RTD1296）双盘位 NAS 刷成飞牛 fnOS 的完整板级支持包</strong><br/>
  一键线刷镜像 · 原生硬件 PWM 温控风扇 · 完整存储/共享/回收站兼容 · 可复现构建链
</p>

<p align="center">
  <a href="https://github.com/xiaoabiao/CM360-RTD1296-fnnas/releases/latest">
    <img src="https://img.shields.io/github/v/release/xiaoabiao/CM360-RTD1296-fnnas?label=最新刷机镜像&color=0ea5e9" alt="Release" />
  </a>
  <a href="https://github.com/xiaoabiao/CM360-RTD1296-fnnas/actions/workflows/release.yml">
    <img src="https://img.shields.io/github/actions/workflow/status/xiaoabiao/CM360-RTD1296-fnnas/release.yml?label=CI%20Build" alt="CI" />
  </a>
  <a href="LICENSE">
    <img src="https://img.shields.io/badge/License-MITNC--1.0-red.svg" alt="License" />
  </a>
</p>

---

## 硬件与系统规格

| 项目 | 规格 / 当前状态 |
|---|---|
| **设备平台** | 小睿 CM360 — Realtek RTD1296（4× Cortex-A53 / 2 GiB DDR4 / 8 GiB eMMC） |
| **接口外设** | 2× SATA 6 Gbps · 千兆以太网（原生 GMAC）· 2× USB-A + 1× Type-C · 2× 盘位 LED · 4 线 PWM 风扇 |
| **操作系统** | **fnOS 1.2.0302**（ARM64） |
| **内核版本** | 自编译 **Linux 6.6.54**（板级 DTS + 8 个定制内核补丁 + OpenZFS 2.4.1 + `trim-compat` 用户态兼容层） |
| **桌面应用** | 内置/附带飞牛原生桌面窗口应用 **`cm360-fan.fpk`**（手动调速 + 硬盘温度自动曲线调速） |

---

## 功能支持总览（实机验证）

| 子系统 / 功能 | 状态 | 说明 |
|---|:---:|---|
| **基础系统**（四核 SMP / 2G 内存 / GIC / 串口 UART0 / 看门狗 / `reboot`） | ✅ | 独立从 eMMC 启动，不依赖 TFTP 或 SATA |
| **eMMC（HS200 7.28 GiB） & 双盘 SATA（6 Gbps）** | ✅ | `rtkemmc` + `ahci_rtk`，双盘稳定 6.0 Gbps |
| **千兆网卡（`eth0` 原生 GMAC + 网口灯）** | ✅ | `r8169soc` + `etn_led_pins`（`etn_led_link`/`etn_led_rxtx`），满速稳定、网口灯正常闪烁 |
| **存储空间（btrfs / ext4 / RAID / LVM / ZFS）** | ✅ | 新建 **btrfs** 与 **ext4** 存储空间均可**直接挂载**，无需重启；支持 OpenZFS 2.4.1 |
| **面板文件管理（上传 / 共享文件夹 / FTP / SMB / 回收站）** | ✅ | 已内置 `trim-compat` 兼容层，开箱即用 |
| **硬件 PWM 风扇调速** | ✅ | 修正 ISO pinmux 基址 `0x98007300`（`nat_led_1` → `pwm3-1`），原生 `/sys/.../duty_rate3`（`0`~`99`）全段可调 |
| **飞牛桌面风扇调速应用（`cm360-fan.fpk`）** | ✅ | 飞牛桌面原生窗口（`iframe`），支持手动调速、SMART 硬盘温度监控（不唤醒休眠盘）及可视化拖拽曲线 |
| **USB-A ×2 & Type-C** | ✅ | USB 3.0 / 2.0 均正常识别移动硬盘与 U 盘 |
| **盘位指示灯（HDD LED ×2）** | ✅ | `cm360-hdd-led` 守护：在位常亮 / 读写闪烁 / 无盘熄灭 |
| **SoC 内部温度传感器** | ✅ | 修正寄存器基址为 `0x9801d150`，`/sys/class/thermal/thermal_zone0/temp` 实时可读（约 55~60°C） |

---

## 快速上手：三步一键线刷

> ⚠️ **刷前提示**：线刷仅写入板载 **eMMC**（会重置 fnOS 系统账号与配置），**不会影响**两块 SATA 硬盘上已有的数据和存储空间。

| 步骤 | 操作 |
|---|---|
| **1. 下载镜像** | 前往 **[Releases](https://github.com/xiaoabiao/CM360-RTD1296-fnnas/releases/latest)** 下载：<br/>• `install-cm360-fnos-<版本>-slim-p2.img.gz`（**推荐**，约 1.05 GiB，刷写 ≈7 分钟，首启自动扩容至 7.0 GiB）<br/>• 或 `-full-p2.img.gz`（完整包，约 1.66 GiB，刷写 ≈24 分钟，需使用 64 位 RTD-Flasher）<br/>用 7-Zip / `gzip -d` 解压得到 `.img` 文件。 |
| **2. 准备线刷工具** | 下载并安装 **[RTD-Flasher](https://github.com/xiaoabiao/rtd129x-usb-flasher/releases)**（64 位 Rust 重写版，支持 Windows 7+，安装一次原厂 UMDF 驱动即可，**切勿**用 Zadig 替换为 WinUSB）。 |
| **3. 进下载模式并烧录** | 板子**断电** → **按住电源口旁的 SW5 按键** → 仅插 Type-C 线连电脑（**不接 DC 电源**）约 3 秒 → 在 RTD-Flasher 中选择镜像、`DDR = 4DDR4_2GB` → 开始烧写 → 完成后断电接 DC 重启即可进入 fnOS（`http://<设备IP>:5666`）。 |

<details>
<summary>命令行一键烧录示例（RTD-Flasher CLI）</summary>

```bat
set TOOL=%LOCALAPPDATA%\Programs\RTD-Flasher
set IMG=D:\images\install-cm360-fnos-1.2.0302-slim-p2.img
set DDR=4DDR4_2GB

"%TOOL%\rtd-flash.exe" devices
"%TOOL%\rtd-flash.exe" burn "%IMG%" %DDR%
```

</details>

---

## 风扇温控应用：`cm360-fan.fpk`

本仓库提供了专为小睿 CM360 打造的飞牛原生桌面应用 **[`tools/cm360-fan-fpk/cm360-fan.fpk`](tools/cm360-fan-fpk/cm360-fan.fpk)**：

- **桌面原生窗口**：以 `iframe` 模式集成在飞牛网页端桌面内，仅管理员可见。
- **手动模式**：0%～100% 滑块及快捷档位（停转 / 静音 / 均衡 / 强冷 / 全速），自动将 100% 映射为驱动安全的 `99` 防止溢出。
- **自动温控模式**：
  - 通过 `smartctl -A -n standby` 实时采集各 SATA 硬盘温度，**不唤醒休眠硬盘**；
  - 支持在网页上**鼠标/触摸直接拖拽曲线控制点**（双击添加点、右键删除点），实时显示当前最高硬盘温度对应点；
  - 可自定义采样间隔与硬盘休眠时的默认转速，配置自动持久化。

**安装方式**：在飞牛「应用中心 → 手动安装」上传 `cm360-fan.fpk`，或 SSH 执行：
```bash
sudo appcenter-cli install-fpk cm360-fan.fpk --volume 1
```

---

## 近期重要修复（2026-12）

1. **新建存储空间直接挂载（btrfs & ext4）**：
   - 修复 `trim-compat`（`trimcompat.c`）中 `CMD_IS_MOUNTPOINT` 在挂载点目录尚未创建时返回 `-EINVAL` 导致 `is_mountpoint()` 误判为已挂载的问题；
   - 修复内核补丁 `0008-ext4-accept-fnos-mount-options.patch` 中 `Opt_trimacl`/`Opt_trimafs` 分支误用 `break;` 导致 `ext4_parse_param()` 触发 `WARN_ON` 并拒绝挂载的问题（改为 `return 0;`）。
2. **硬件 PWM3 风扇调速完全打通**：
   - 修复 `rtd1296-cm360.dts` 中 `realtek,rtd1295-iso-pinctrl` 基址错误（从 `0x1a000` 修正为正确的 ISO pinmux 基址 `0x7300`），将 `nat_led_1`（`iso_gpio_30`）正确复用为 `pwm_1`（`pwm3-1`），并移除 `usb_port1` 上冗余的 `iso_gpio 31` 供电定义。
3. **修复 SoC 内部温度传感器 & 网卡指示灯**：
   - 修正 `rtd1296-cm360.dts` 中 `thermal-sensor` 寄存器基址（`0x1d100` → `0x1d150`），`/sys/class/thermal/thermal_zone0/temp` 恢复实时温度读数；
   - 在 `pinctrl@7300` 中新增 `etn_led_pins`（`etn_led_link` / `etn_led_rxtx`）并绑定到 `r8169soc@16000`，恢复网口连接与读写指示灯。
4. **新增飞牛桌面风扇调速应用 `cm360-fan.fpk`**。

---

## eMMC 分区布局与救砖说明

启动链：`Mask ROM → bootcode → hwsetting → FSBL → BL31(TEE) → u-boot 2015.07 → 内核(p1) → rootfs(p2)`

| 区域 | 位置 | 内容 |
|---|---|---|
| **低区** | LBA `0` – `0x12FFF`（38 MiB） | MBR + hwsetting + bootcode + u-boot + BL31/TEE + env + factory |
| **p1** | LBA `0x13000`（256 MiB ext4） | `Image-6.6.uimage` + `rtd1296-cm360.dtb`（含 `.bak` 兜底） |
| **p2** | LBA `0x93000`（7.0 GiB btrfs） | fnOS 1.2.0302 根文件系统（子卷 `root`，zstd 压缩） |

> 只要还能按住 **SW5** 进入 USB 下载模式（`0BDA:1195`），随时可用 RTD-Flasher 重新线刷整包救砖，无需拆机接串口。

---

## 仓库结构与本地构建

```text
├── boards/rtd1296-cm360/      # 板级设备树 (rtd1296-cm360.dts)、trim-compat 兼容层、板端脚本
├── patches/                   # Linux 6.6.54 内核补丁 (0000~0008) 及 OpenZFS 补丁
├── scripts/                   # 内核/DTB/ZFS/initramfs 构建脚本
├── tools/                     # 线刷打包工具、cm360-fan-fpk 风扇调速应用源码与 fpk
├── .github/workflows/         # GitHub Actions 自动构建与发布 Release 工作流 (release.yml)
└── docs/                      # 移植记录、逆向分析报告与打包指南
```

本地交叉编译内核与 DTB（Ubuntu/Debian，需 `gcc-aarch64-linux-gnu`、`u-boot-tools`、`device-tree-compiler`）：
```bash
./scripts/setup-deps.sh        # 拉取锁定的 XpressReal 6.6.54 内核源码
./scripts/build-kernel.sh      # 应用补丁并编译 Image-6.6.uimage + rtd1296-cm360.dtb
# 仅修改设备树时：
DTB_ONLY=1 ./scripts/build-kernel.sh
```

---

## 交流群

<img width="700" height="900" alt="357ee3153b5a5f72c8b16e9b9f9d008a" src="https://github.com/user-attachments/assets/644433a0-0d62-44db-9963-93a84c616131" />

---

## 如果您觉得项目对您有帮助，麻烦打赏一点AI Token费用，最近面临失业已经付不起AI使用费

<img width="600" height="800" alt="二合一收款码_1791190303167" src="https://github.com/user-attachments/assets/d25f97e8-51ea-41d5-9715-3da3d20b2d59" />

---

## 致谢与许可

- 本项目基于 [MIT + NO CLAUDE License (MITNC-1.0)](LICENSE) 协议开源（内核补丁源自 Linux 内核，相关内核部分仍遵循上游 GPL-2.0）。
- 详细开发历程与逆向笔记见 [`CHANGELOG.md`](CHANGELOG.md) 与 [`docs/`](docs/) 目录。
