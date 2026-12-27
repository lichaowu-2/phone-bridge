# 手机私下连接 · [English](TAILSCALE.md)

本说明没对照 Tailscale 最新官方文档，菜单、命令和设备上的步骤也没实测。占位符换成自己的值。不要做路由器端口映射，别用 Funnel 或任何把服务公开到互联网的功能。

## 连起来

1. 电脑和手机都装 Tailscale，登同一个账号。在管理后台 Machines 列表中给电脑关掉密钥到期，免得到期那天在外面连不上。设备丢失及时移除。Windows 打开 **Run unattended**，不然重启后没人登录可能连不上。
2. 手机保持连接。Android 在系统 VPN 设置里找到 Tailscale，打开「始终开启的 VPN」。iPhone 在 Tailscale 里打开 **VPN On Demand**，覆盖蜂窝网络和 Wi-Fi。
3. config.json 的 `listen` 填电脑的 `<PC_TAILSCALE_IP>`（IPv4），端口保留 8770。重启服务。在家在外都打开 `http://<PC_TAILSCALE_IP>:8770/_phone/`。
4. 三个系统都用 Tailscale 的访问规则（ACL）限定只有指定手机能连电脑的 TCP 8770。一起检查已有的宽泛放行规则，新增窄规则不会取消原有授权。Linux 上 Tailscale 默认先把从它来的流量全部放行，普通系统防火墙拦不住，要靠访问规则。分别用允许和不允许的设备验证。
5. 手机关 Wi-Fi，用流量跑一次[手工验收](MANUAL.md)。

### Windows

```powershell
New-NetFirewallRule -DisplayName "phone-bridge" -Direction Inbound -Action Allow -Protocol TCP -LocalAddress <PC_TAILSCALE_IP> -LocalPort 8770 -RemoteAddress 100.64.0.0/10
Get-NetFirewallRule -DisplayName "phone-bridge" | Get-NetFirewallAddressFilter
Get-NetFirewallRule -DisplayName "phone-bridge" | Get-NetFirewallPortFilter
Get-NetFirewallRule -Direction Inbound -Enabled True -Action Allow | Get-NetFirewallPortFilter | Where-Object { $_.LocalPort -in @("Any","8770") } | Get-NetFirewallRule | Select-Object DisplayName
```

只有 Windows 防火墙确实需要额外放行时，才用管理员 PowerShell 手工执行上面第一条。后几条用来核对，确认本地地址只选电脑的 Tailscale IP、TCP 8770、来源只有 Tailscale IPv4 网段。还要在高级防火墙里看其他入站允许规则，包括 Python、任意端口和覆盖 8770 的端口范围，检查程序和地址范围。用没连 Tailscale 的局域网设备确认连不上。第一次监听时 Windows 弹的防火墙框如果点了取消，系统会给 Python 生成入站阻止规则。阻止规则压过上面的放行规则，要把它删掉。

## 开机启动

先用实际运行账号生成口令，手动试通再停掉手动实例。路径用绝对路径，数据目录保持一致。重启后用 status 和手机核对。

- Windows 任务计划程序 → 创建任务，选运行账号，不管用户是否登录都运行。触发器选启动时，程序填 `<PYTHON>`，参数填 `-B "<DIR>\phone_bridge.py" serve`，起始位置填 `<DIR>`。使用账号默认数据目录，或给任务设好 PHONE_BRIDGE_HOME。取消运行时长上限。
- Linux 用 systemd，把下面的内容替换占位符后存为 `/etc/systemd/system/phone-bridge.service`。依次运行 `sudo systemctl daemon-reload` 和 `sudo systemctl enable --now phone-bridge.service`。

```ini
[Unit]
Description=phone-bridge
After=network-online.target tailscaled.service

[Service]
User=<USER>
Environment="PHONE_BRIDGE_HOME=<DATA_DIR>"
ExecStart="<PYTHON>" -B "<DIR>/phone_bridge.py" serve
Restart=on-failure
RestartSec=10

[Install]
WantedBy=multi-user.target
```

- macOS 用 launchd。替换大写占位符，保存为 `/Library/LaunchDaemons/local.phone-bridge.plist`，属主和组为 root:wheel，权限 644。用 `plutil -lint <PLIST_PATH>` 检查，再运行 `sudo launchctl bootstrap system <PLIST_PATH>`。登录前 VPN 也要能用。

```xml
<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict>
  <key>Label</key><string>local.phone-bridge</string>
  <key>UserName</key><string>USER_NAME</string>
  <key>EnvironmentVariables</key><dict>
    <key>PHONE_BRIDGE_HOME</key><string>DATA_PATH</string>
  </dict>
  <key>ProgramArguments</key><array>
    <string>PYTHON_PATH</string><string>-B</string>
    <string>PROJECT_PATH/phone_bridge.py</string><string>serve</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
</dict></plist>
```

## 可选的 HTTPS

开证书时机器名会进公开的证书透明度记录，介意先改机器名。给 Tailscale 网络启用 HTTPS。Serve 转发到本机，`listen` 留在 `127.0.0.1`，`allowed_hosts` 加上 Tailscale 分配的 `<PC_DNS_NAME>`，`https` 设为 true，重启服务。先看本机 `tailscale serve --help`，版本支持时用 `tailscale serve --bg http://127.0.0.1:8770`，用 `tailscale serve status` 核对。打开 `https://<PC_DNS_NAME>/_phone/`，访问规则改为限制 HTTPS 端口 443。不要启用公开分享。
