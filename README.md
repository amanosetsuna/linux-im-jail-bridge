# linux-im-jail-bridge

[English](#english) | [中文](#中文)

---

## English

A lightweight, privacy-focused scaffolding for running a desktop IM client inside an unprivileged Linux LXC container (`Xvfb`) and relaying read-only notification snapshots to a self-hosted Matrix (Element) room via zero-polling X11 event watching (`xprop -spy`), paired with explicit user-initiated remote-view controls.

> **Disclaimer**: This is an unofficial personal tool. It does **not** reverse-engineer protocols, hook memory, read encrypted databases, or redistribute any third-party client binaries. It is intended strictly for personal single-account use. Users are responsible for complying with applicable laws and third-party terms of service.

### Architecture & Isolation

1. **Dual-user separation**: The desktop client and the Matrix relay run under distinct unprivileged accounts. Code (`0750`), config/token (`0600`), and temporary screenshots (`0700`) are unreadable by the client user. `PrivateTmp=yes`, `NoNewPrivileges=yes`, and `UMask=0077` are enabled on the relay service.
2. **Container-side `nftables`**: `scripts/setup-container.sh` installs a firewall inside the container that drops all inbound connections and rejects private/multicast egress (RFC1918, CGNAT, link-local, multicast), allowing only DNS and public internet egress (plus an optional single LAN Matrix endpoint).
3. **Optional host-side hardening (`scripts/harden-pve-host.sh`)**: For Proxmox VE users, adds read-only bind-mount masks for `/sys` hardware paths (DMI, firmware, PCI, virtual block) and `/proc/{cmdline,modules}`, plus a guest-level `<CTID>.fw` firewall.
4. **Security boundary note**: Container-side `nftables` prevents the unprivileged client process from scanning the LAN. Protecting against container-root privilege escalation and hiding host `/sys` metadata still require host- or router-level controls.

### Features

- **Matrix E2EE**: Uses `matrix-nio` + `vodozemac` for Megolm message encryption (`m.megolm.v1.aes-sha2`) and AES-256-CTR encrypted image attachments (automatically enabled when `enable_e2ee` is `true`; SQLite key store isolated under `0700` `nio_store`).
- **Zero-polling event alerts**: `xprop -spy _NET_WM_STATE` blocks in the kernel (~0% idle CPU). On message attention, the relay briefly raises the window, takes a **read-only** snapshot of the left chat list sidebar, sends it to Matrix, and minimizes the window again.
- **Explicit manual remote control**: `!shot` (with configurable coordinate grid), `!shot raw`, `!click X Y`, `!key <keysym>`, `!chats`, `!qr`, `!min`, `!status`, `!help`.
- **Host-derived dynamic naming**: Setup prompts for custom client user, relay user, directory name, and process name. Pressing Enter harvests collision-checked word stems directly from the local host (`bridge/namegen.py`) with no small hardcoded wordlist.
- **Clean modular layout**: All X11 window lookup, cropping, grid drawing, and click/key actions are isolated in `bridge/ui_driver.py` with tunable settings (`action_delay_sec`, `grid_step`, `window_class`, etc.) in `config.json` so different desktop environments or client versions can be adapted cleanly.
- **Safe `!restart` without `sudo`**: Triggers a rate-limited systemd `PathExists` unit.

### Quick Start

1. Create an unprivileged Debian/Ubuntu LXC container and install your official IM client package inside it.
2. Run inside the container:
   ```bash
   sudo ./scripts/setup-container.sh
   ```
   Press Enter at the naming prompts to auto-generate collision-free local names, or type your own.
3. (Optional, on Proxmox VE host) Harden container metadata & add outer firewall:
   ```bash
   sudo ./scripts/harden-pve-host.sh <CTID> [GATEWAY_IP]
   ```

### License

Licensed under the **GNU General Public License v3.0** (`LICENSE`). Provided "as is" without warranty of any kind.

---

## 中文

这是一个注重隐私隔离的轻量级 Linux LXC 脚手架：在非特权虚拟桌面（`Xvfb`）容器中运行桌面端即时通讯客户端，通过零轮询 X11 事件监听（`xprop -spy`）向自建 Matrix（Element）房间推送**只读**提醒截图，并提供由用户明确指令触发的手动远程控制能力。

> **免责声明**：本项目为非官方个人工具，**不**逆向私有协议、**不** Hook 内存、**不**读取加密数据库、**不**打包或分发任何第三方客户端安装包。仅限个人单账号自用，严禁用于群控、营销或批量自动化操作；使用者需自行承担遵守相关法律法规及第三方服务条款的责任。

### 架构与多层隔离

1. **容器内双账号隔离**：客户端与 Matrix 转发服务分别运行在两个独立的低权限用户下；程序（`0750`）、配置/令牌（`0600`）与临时截图（`0700`）对客户端用户均不可读，并启用 `PrivateTmp=yes`、`NoNewPrivileges=yes`、`UMask=0077`。
2. **容器内 `nftables` 出站隔离**：`scripts/setup-container.sh` 会自动在容器内配置防火墙，默认拒绝全部入站以及私网/组播出站（RFC1918、CGNAT、链路本地、组播），仅放行 DNS 与公网出站（可选放行单个内网 Matrix 地址）。
3. **可选宿主机外层加固（`scripts/harden-pve-host.sh`）**：针对 Proxmox VE 用户，提供 `/sys`（DMI、固件、PCI、虚拟块设备）与 `/proc/{cmdline,modules}` 的只读空挂载遮蔽，以及 `<CTID>.fw` 外层防火墙。
4. **安全边界说明**：容器内 `nftables` 能有效阻止普通权限的客户端进程扫描内网；但若需防御容器内提权以及隐藏宿主机硬件信息，仍建议配合宿主机或路由器层隔离。

### 主要特性

- **Matrix 端到端加密（E2EE）**：内置 `matrix-nio` + `vodozemac` 支持 Megolm 消息加密（`m.megolm.v1.aes-sha2`）与 AES-256-CTR 加密图片附件（默认开启 `enable_e2ee: true`，密钥库隔离在 `0700` 的 `nio_store` 目录中）。
- **零轮询事件提醒**：使用 `xprop -spy _NET_WM_STATE` 阻塞监听（空闲 CPU ≈ 0%）。收到新消息提醒时短暂还原窗口，截取**只读**的左侧会话列表发往 Matrix，然后立即最小化。
- **纯手动远程控制**：`!shot`（可配置坐标网格）、`!shot raw`、`!click X Y`、`!key <keysym>`、`!chats`、`!qr`、`!min`、`!status`、`!help`。
- **本机动态取材命名**：部署时提示自定义客户端用户名、转发用户名、目录名与进程名；直接回车则通过 `bridge/namegen.py` 从本机词典/系统文档/服务名动态采样并查重，不依赖硬编码小词库。
- **清晰模块化**：所有 X11 窗口查找、裁剪、网格绘制和点击/按键动作均集中在 `bridge/ui_driver.py`，常用参数（`action_delay_sec`、`grid_step`、`window_class` 等）外置于 `config.json`，便于适配不同桌面布局或客户端版本。
- **无 `sudo` 安全重启**：`!restart` 通过带频率限制的 systemd `PathExists` 触发器实现。

### 快速开始

1. 创建一个非特权 Debian/Ubuntu LXC 容器，并在容器内从官方渠道安装所需桌面端 IM 客户端。
2. 在容器内运行：
   ```bash
   sudo ./scripts/setup-container.sh
   ```
   按提示填写 Matrix 参数；用户名、目录名和进程名直接回车即可由本机自动随机生成。
3. （可选，Proxmox VE 宿主机）执行外层隐私遮蔽与宿主机防火墙加固：
   ```bash
   sudo ./scripts/harden-pve-host.sh <CTID> [GATEWAY_IP]
   ```

### 许可证

采用 **GNU GPL v3.0**（见 `LICENSE`）。按「原样」提供，不附带任何担保。
