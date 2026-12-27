# Private phone access · [中文](TAILSCALE.zh-CN.md)

This guide has not been checked against the current official Tailscale documentation, and its menus, commands and device steps have not been tested. Replace placeholders with your own values. Never use router port forwarding, Funnel or any feature publishing the service to the internet.

## Connect

1. Install Tailscale on the computer and phone. Sign in to the same account. In the admin console's Machines list, disable key expiry for this computer so it won't expire while you're away. Remove lost devices promptly. On Windows enable **Run unattended** so Tailscale connects after reboot before login.
2. Keep the VPN connected. On Android select Tailscale in system VPN settings and enable **Always-on VPN**. On iPhone enable **VPN On Demand** in Tailscale for both cellular and Wi-Fi.
3. Set `listen` in config.json to `<PC_TAILSCALE_IP>` (IPv4). Keep port 8770. Restart and open `http://<PC_TAILSCALE_IP>:8770/_phone/` both at home and away.
4. On all three systems restrict TCP 8770 on this computer to the intended phone using Tailscale access rules (ACLs). Review existing broad grants too. A narrow allow rule cannot cancel a broader allow. On Linux, default Tailscale firewall rules accept incoming Tailscale traffic before ordinary host firewall rules can block it. Rely on tailnet policy. Verify from an allowed and a denied device.
5. Turn off phone Wi-Fi and repeat the [manual test](MANUAL.md) over cellular.

### Windows

```powershell
New-NetFirewallRule -DisplayName "phone-bridge" -Direction Inbound -Action Allow -Protocol TCP -LocalAddress <PC_TAILSCALE_IP> -LocalPort 8770 -RemoteAddress 100.64.0.0/10
Get-NetFirewallRule -DisplayName "phone-bridge" | Get-NetFirewallAddressFilter
Get-NetFirewallRule -DisplayName "phone-bridge" | Get-NetFirewallPortFilter
Get-NetFirewallRule -Direction Inbound -Enabled True -Action Allow | Get-NetFirewallPortFilter | Where-Object { $_.LocalPort -in @("Any","8770") } | Get-NetFirewallRule | Select-Object DisplayName
```

Only if needed, run the first command above in administrator PowerShell. The remaining commands inspect scope. Verify local IP, TCP 8770 and only the Tailscale IPv4 range as source. Review other inbound allows including Python, wildcard ports and port ranges in Advanced Firewall. Check their address and application filters. Test that a LAN-only device cannot connect. If you clicked Cancel in the Windows firewall prompt at the first listen, Windows created inbound block rules for Python. A block rule wins over the allow rule above, so delete those block rules.

## Start at boot

First generate the token and test manually as the intended account. Stop the manual instance. Use absolute paths and the same data directory. After reboot verify with status and a phone.

- Windows Task Scheduler → Create Task. Choose that account, run whether logged on or not, trigger at startup, program `<PYTHON>`, arguments `-B "<DIR>\phone_bridge.py" serve`, start in `<DIR>`. Use the account's default data directory or set PHONE_BRIDGE_HOME for the task. Disable the execution time limit.
- Linux systemd. Save the unit below as `/etc/systemd/system/phone-bridge.service`, replace placeholders, then run `sudo systemctl daemon-reload` and `sudo systemctl enable --now phone-bridge.service`.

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

- macOS launchd. Replace uppercase placeholders, save as `/Library/LaunchDaemons/local.phone-bridge.plist` owned by root:wheel with mode 644. Validate using `plutil -lint <PLIST_PATH>` then run `sudo launchctl bootstrap system <PLIST_PATH>`. The VPN must also be available before login.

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

## Optional HTTPS

Certificate issuance places the machine name in public certificate transparency records. Rename the machine beforehand if that matters. Enable HTTPS for the tailnet, keep `listen` at `127.0.0.1` for the local Serve backend, add `<PC_DNS_NAME>` to `allowed_hosts`, set `https` to true and restart. Check `tailscale serve --help` locally. For versions supporting this syntax run `tailscale serve --bg http://127.0.0.1:8770` and verify with `tailscale serve status`. Open `https://<PC_DNS_NAME>/_phone/` and restrict the HTTPS port (443) in tailnet policy. Never enable public sharing.
