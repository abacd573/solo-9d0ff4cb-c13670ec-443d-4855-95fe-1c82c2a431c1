# -*- coding: utf-8 -*-
"""内置的文本开机画面库。

每幅画面都是普通 UTF-8 文本（含中文与制表符），引擎按原始字节切分，
因此中文等多字节字符可能被切在段边界上——浏览器只在整幅收齐后才整体
解码显示，天然不会出现半个字符上屏的问题。
"""

SCREEN_BIOS_POST = {
    "id": "bios-post",
    "title": "BIOS POST 自检",
    "tag": "固件自检",
    "description": "服务器上电后的 BIOS/POST 硬件自检画面，含带外管理口状态。",
    "text": """╔══════════════════════════════════════════════════════════════╗
║        OOB-NODE  Server BIOS  v4.2.1   (Out-of-Band Mgmt)   ║
╚══════════════════════════════════════════════════════════════╝

  CPU  : Intel Xeon Gold 6430 @ 2.10GHz (32C/64T) ......... OK
  MEM  : 131072 MB DDR5 ECC RDIMM .......................... OK
  PCIe : Broadcom MegaRAID 9560-8i ......................... OK
  DISK : 2 x Samsung PM9A3 960GB NVMe (RAID1 VD0) .......... OK
  NIC  : eth0  10.0.0.11/24   业务网 ...................... Link Up
  OOB  : ipmi0 192.168.7.20/24  带外管理口 ................ Link Up
  BMC  : IPMI 2.0 / Redfish 1.8 / Web KVM ................. Ready

  POST 自检完成：用时 3.8 s，未发现硬件告警。
  按 <Del> 进入 BIOS 设置，按 <F11> 选择一次性启动项。
""",
}

SCREEN_RAID = {
    "id": "raid-ctrl",
    "title": "RAID 控制器初始化",
    "tag": "存储控制器",
    "description": "RAID 卡扫描物理盘与虚拟盘，确认阵列状态。",
    "text": """Broadcom MegaRAID 9560-8i  BIOS Configuration Utility
Firmware Ver 5.32.00   Controller SN: MR9560-8I-0042

  Controller initialization ............................ OK
  Scanning PCIe devices ................................ OK

  PD 00  Samsung PM9A3 960GB NVMe  FW GDC5D .......... Online
  PD 01  Samsung PM9A3 960GB NVMe  FW GDC5D .......... Online
  PD 02  (empty slot) ................................ Absent

  VD 0  RAID-1  "oob-system"  Size 893.25 GB ......... Optimal
  VD 0  Cache policy: Write Back (BBU) / Read Ahead
  BBU/Capacitor: 状态正常，电量 100%，学习周期已推迟

  正在导入外部配置 ... 未发现外来阵列。
  按 <Ctrl+R> 进入 MegaRAID 配置工具。
""",
}

SCREEN_GRUB = {
    "id": "grub-menu",
    "title": "GRUB 启动菜单",
    "tag": "引导程序",
    "description": "GRUB 引导菜单与倒计时，值班员可在此选择启动项。",
    "text": """GNU GRUB  version 2.06
Minimal BASH-like line editing is supported.

  ┌────────────────────────────────────────────────────────────┐
  │ * Ubuntu Server 24.04.2 LTS                               │
  │   Advanced options for Ubuntu                             │
  │   Memory test (memtest86+ 6.00)                           │
  │   EFI Firmware Settings                                   │
  └────────────────────────────────────────────────────────────┘

  默认启动项：Ubuntu Server 24.04.2 LTS
  倒计时：10 秒后自动启动（本次演练中由分段传输节奏驱动）

  操作：↑/↓ 选择    Enter 启动    e 编辑    c 命令行
  带外管理控制台会话：已连接（限速演练模式，每步字节上限可调）
""",
}

SCREEN_KERNEL = {
    "id": "kernel-boot",
    "title": "Linux 内核启动日志",
    "tag": "操作系统引导",
    "description": "内核与 systemd 启动日志，带外链路限速策略在此生效。",
    "text": """[    0.000000] Linux version 6.8.0-147-generic (buildd@lcy02)
[    0.000000] Command line: BOOT_IMAGE=/vmlinuz-6.8.0-147 root=/dev/mapper/oob--vg-root ro
[    0.214533] ACPI: RSDP 0x000000007A3E1000 000024 (v02 DELL  )
[    0.842113] systemd[1]: Started Journal Service.
[    1.011204] device-mapper: ioctl: 4.48.0-ioctl (2023-04-12)
[    1.102245] [  OK  ] Reached target Local File Systems.
[    1.330988] [  OK  ] Started OpenSSH Secure Shell Server.
[    1.551002] [  OK  ] Started Network Time Synchronization.
[    1.802331] [  OK  ] Started Login Service.
[    2.018774] oob-link: ipmi0 carrier UP; rate-limit policy active (step cap = 96 bytes)
[    2.104552] BMC proxy: remote KVM frame pipeline ready.
[    2.400110] systemd[1]: Reached target Multi-User System.
""",
}

SCREEN_LOGIN = {
    "id": "login-prompt",
    "title": "系统登录提示符",
    "tag": "登录就绪",
    "description": "操作系统启动完成后的登录提示，代表值班员最终可接管控制台。",
    "text": """Ubuntu 24.04.2 LTS oob-node-01 tty1

oob-node-01 login: administrator
Password: ********

Last login: Thu Dec  4 09:12:31 2026 from 192.168.7.88 on ipmi0
Welcome to Ubuntu 24.04.2 LTS (GNU/Linux 6.8.0-147-generic x86_64)

 * 带外管理网当前处于限速状态：每步最多发送设定字节数
 * 开机画面按 UTF-8 分段到达，收齐整幅后才在控制台整屏显示
 * 中途换画面遵循所选策略；断线重连后当前画面从头传输

administrator@oob-node-01:~$ _
""",
}

SCREEN_MEMTEST = {
    "id": "memtest",
    "title": "MemTest86+ 内存检测",
    "tag": "内存检测",
    "description": "在 GRUB 菜单选中 Memory test (memtest86+) 后改发的内存检测画面。",
    "text": """MemTest86+  v6.00.00   Memory Diagnostic Tool
==================================================

  Test Information
  ----------------
  Test #        : 01  Walking 1s (Random Pattern)
  Pass          : 1
  Errors        : 0
  Test Progress :  42%
  Time Elapsed  : 00:01:24
  Remaining     : 00:03:12

  System
  ------
  CPU           : Intel Xeon Gold 6430 @ 2.10 GHz  (32C/64T)
  Memory        : 131072 MB  DDR5 ECC RDIMM  4800 MT/s
  Slots         : DIMM_A1 DIMM_B1 DIMM_C1 DIMM_D1
                  DIMM_E1 DIMM_F1 DIMM_G1 DIMM_H1  (8 x 16 GB)
  Cache         : L1 48 KB / L2 2 MB / L3 60 MB

  内存检测正在运行：请勿断电、不要拔出内存条。
  本画面由「启动演练」在内存检测启动键组于 GRUB 菜单开放窗口内
  收齐并选定 Memory test 之后，于下一步推进时改发；
  链路字节仍按每步上限分段送达，整幅收齐后才在终端整屏显示。
  按 <Esc> 可中止检测并返回 GRUB 菜单。
""",
}

BOOT_SCREENS = [
    SCREEN_BIOS_POST,
    SCREEN_RAID,
    SCREEN_GRUB,
    SCREEN_KERNEL,
    SCREEN_LOGIN,
    SCREEN_MEMTEST,
]

_SCREEN_BY_ID = {s["id"]: s for s in BOOT_SCREENS}


def get_screen(screen_id: str) -> dict:
    """按 id 取画面；未知 id 抛 KeyError（由 Flask 层转 400）。"""
    return _SCREEN_BY_ID[screen_id]


def screen_meta(screen: dict) -> dict:
    """列表/状态接口用的元数据（不含正文，正文按需通过 screens 接口获取）。"""
    text = screen["text"]
    raw = text.encode("utf-8")
    return {
        "id": screen["id"],
        "title": screen["title"],
        "tag": screen["tag"],
        "description": screen["description"],
        "chars": len(text),
        "bytes": len(raw),
        "lines": text.count("\n") + (0 if text.endswith("\n") else 1),
    }
