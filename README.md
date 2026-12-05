# VPS 探针 v0.2：按来源公网 IP 看流量

单台 Linux VPS 的私有监控面板。把连到你 **指定的 sing-box 端口**的公网客户端按 IP 汇总，从大到小显示上传、下载和合计。无需改 sing-box 或客户端配置，不修改防火墙，不开公网面板端口，不上传数据。

| 来源 IP（例） | 上传（客户端 → VPS） | 下载（VPS → 客户端） | 合计 |
|---|---:|---:|---:|
| 家里公网 IP | 220 MiB | 2.8 GiB | 约 3.0 GiB |
| 手机网络公网 IP | 65 MiB | 730 MiB | 795 MiB |

同一宽带、同一个可见公网 IP 的设备会合并。如果客户端分别走不同的公网 IPv6，可能分成多行；手机公网 IP 动态变化后也会出现新行。不能用来源 IP 判断具体用户或设备。

## 先看界面

把压缩包解开，双击 `demo.html`，可离线查看示例。示例数据不来自你的 VPS。

## 一键部署

适用于 Ubuntu 22.04+、Debian 12+ 等运行 systemd 的 Linux VPS。需要 `bash`、`curl`、`tar`、`ip`、`ss`、`flock` 和 `/usr/bin/python3`（3.8+），以及 `root` 或 `sudo`。流量采集需要 VPS 支持 `AF_PACKET` 和 `CAP_NET_RAW`。

将下面的命令粘贴到 VPS 终端运行。源码从公开仓库下载，无需 GitHub 令牌。

```bash
curl -fsSL https://raw.githubusercontent.com/xiedonge/vps-probe/main/deploy.sh | bash
```

首次安装会选择默认路由网卡及其全局作用域的本机地址，默认统计 **TCP 28609**。用其他端口时，把命令末尾的 `bash` 改成 `bash -s -- --port tcp:443 --port udp:8443`，并填入实际端口。需要指定网卡或地址时追加 `--iface eth0 --local-address 192.0.2.10`，将示例替换为实际网卡和绑定地址。`--port` 和 `--local-address` 可以重复。

重新运行同一条命令会沿用 `/etc/vps-probe-traffic.conf` 并重启探针。要修改已有配置，用 `sudoedit /etc/vps-probe-traffic.conf` 更新 `VPS_TRAFFIC_ARGS` 和 `VPS_PANEL_ARGS`，然后运行 `sudo systemctl restart vps-probe-capture.service vps-probe.service`。服务模板会随安装更新，自定义 systemd 设置可放在 `systemctl edit` 创建的覆盖文件里。

默认面板只监听 VPS 的 `127.0.0.1:17890`。若已在本机配置 `vps` SSH 别名，另开本机终端运行以下命令，再访问 [本机面板](http://127.0.0.1:17890)。

```bash
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:17890:127.0.0.1:17890 vps
```

### 用公网 IPv4 在浏览器直连

从需要访问面板的电脑用 IPv4 SSH 登录 VPS，再执行下面的一行。更新会沿用已有采集配置，并把当前 SSH 客户端的 IPv4 加入已有直连名单。可以在 Windows 和 Mac 上各执行一次。

```bash
curl -fsSL https://raw.githubusercontent.com/xiedonge/vps-probe/main/deploy.sh | bash -s -- --direct
```

使用 UFW 时，从同一个 SSH 会话放行该地址。服务商的云防火墙如有启用，也要对同一个地址放行 TCP 17890。

```bash
sudo ufw allow from "${SSH_CONNECTION%% *}" to any port 17890 proto tcp
```

浏览器访问 `http://VPS公网IPv4:17890`。直连使用 HTTP，只允许名单里的 IPv4。浏览器与 SSH 使用不同出口时，可将 `--direct` 换成 `--append-from 浏览器出口IPv4`。需要替换整个名单时使用 `--allow-from IPv4`，可重复指定。使用 `--local-only` 可恢复仅本机监听。更改地址后同步修改防火墙规则。

## 从本地源码部署

解压 GitHub 的源码归档，在 VPS 上运行 `bash install.sh`。附件原始 ZIP 会作为 Release 资产保留，可解压后双击 `demo.html` 浏览离线示例。

### 手动部署

适用于原生 Linux 网卡、服务直接监听宿主机端口、Python 3.8+、支持动态服务用户与 ambient capabilities 的 systemd（建议 Ubuntu 22.04+ / Debian 12+）。不适合禁止 CAP_NET_RAW 的容器型 VPS。代码默认不会自动装到你的服务器。

#### 1. 确认网卡、地址和端口

在 VPS 上：

```bash
ip -br address
ip route show default
sudo ss -lntup
command -v python3
```

记录默认出口的实际网卡名，以及 **这块网卡本机绑定的地址**（不带 `/24` 或 `/64`）。如果服务商公网地址做了 NAT，填 VPS 网卡实际看到的地址，不是外面访问用的映射地址。根据 `ss` 核实 TCP/UDP 监听端口。以前的 VLESS 端口是 TCP 28609；HY2 不填猜测值。

#### 2. 上传并装入独立目录

从 Mac 上解压后的目录上传：

```bash
scp -r vps-probe-v0.2 用户名@VPS公网IP:~/
ssh 用户名@VPS公网IP
cd ~/vps-probe-v0.2
```

如果 v0.1 正在前台运行，先在其终端按 Ctrl+C；如果已装了同名面板服务，先备份自己的旧文件和 service 再覆盖。下面的命令只装探针文件，既不重启 sing-box，也不启停防火墙。

```bash
getent group vpsprobe-view >/dev/null || sudo groupadd --system vpsprobe-view
sudo install -d -m 0755 /opt/vps-probe
sudo install -m 0644 probe.py traffic.py index.html app.js style.css /opt/vps-probe/
sudo install -m 0644 vps-probe.service vps-probe-capture.service /etc/systemd/system/
sudo install -m 0640 vps-probe-traffic.conf.example /etc/vps-probe-traffic.conf
sudoedit /etc/vps-probe-traffic.conf
```

将 `eth0`、`192.0.2.10` 换为实际网卡和地址。如也要统计 HY2，在引号内追加 `--port udp:实际端口`，不要把“实际端口”这四个字原样复制。IPv6 客户端连接 VPS 的 IPv6 地址时，再加一次 `--local-address 你的VPS网卡IPv6`。两个监听必须在同一网卡路径上。面板原有「服务与端口」检查独立设置；修改配置文件只影响新的流量排行。如果 `python3` 不是 `/usr/bin/python3`，修改两份服务模板中的解释器路径。

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now vps-probe-capture.service vps-probe.service
sudo systemctl restart vps-probe-capture.service vps-probe.service
systemctl status vps-probe-capture.service vps-probe.service --no-pager
```

只有独立采集进程获得 CAP_NET_RAW 权限，面板进程保持非 root、无抓包能力。采集器读短包头、不保存包内容，只把 IP 和聚合计数写入 `/run/vps-probe-traffic/clients.json`。文件仅采集服务及授权查看组可读；面板仍只监听本机。不要把这组权限加给无关账户，也不要反代到公网。

#### 3. 在 Mac 看效果

另开 Mac 终端，保持 SSH 隧道打开：

```bash
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:17890:127.0.0.1:17890 用户名@VPS公网IP
```

打开 http://127.0.0.1:17890 。让自己的一台设备通过代理加载网页或下载一个文件，等约 5–10 秒，观察该公网 IP 的下载计数；再切手机数据做一次，来源不同时会出现第二行。此时可以用 `sudo journalctl -u vps-probe-capture -n 30 --no-pager` 查看采集服务是否报错。如果一直空白，先核对网卡、本机地址和端口，不要用错误地址的空表判断没有流量。

仅关闭来源统计（原监控面板不受影响）：`sudo systemctl disable --now vps-probe-capture.service`。如希望连空的来源模块也隐藏，从面板 service 的 ExecStart 移除 `--traffic-file` 和其路径、daemon-reload 并重启面板。

## 怎么读这些数

- 这是**指定端口的 IP 层观测量**，包含握手、重传和加密封装，也可能包括打到监听端口但最终未通过验证的流量。不是每个 sing-box 用户的应用数据或服务商月度账单。网络加速合并、IP 分片及高负载漏收也可能造成偏差。
- 只统计直接到达网卡且地址匹配的客户端。若流量经过其他中转，不会绕过中转去识别原始 IP。不会探测或校验这些客户端设备。
- 刷新约 5 秒，从本次采集器启动累计，重启清零。最多跟踪 4,096 个 IP，页面显示前 100 行，余量放在「其他」。快照超时、缓冲区漏包或达到容量上限时会提示。
- 技术参考：[Linux packet(7)](https://man7.org/linux/man-pages/man7/packet.7.html)、[Python socket](https://docs.python.org/3/library/socket.html)。
- 自测：`python3 -m unittest -v test_probe test_traffic`。这些测试验证了模拟 TCP/UDP IPv4/IPv6 包头、聚合、快照以及普通 Linux 面板 HTTP。当前云环境没有 CAP_NET_RAW，真实网卡捕获留到 VPS 首次安装时验证。
