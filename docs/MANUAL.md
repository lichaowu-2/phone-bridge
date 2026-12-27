# Manual acceptance · 真机手工验收

Run every step separately on iPhone and Android. Record actual results, including lock-screen behavior. No results have been recorded yet.

两台手机各做一遍。记录系统、浏览器版本、锁屏实际表现和异常。以下均未实测。

| Device / 设备 | OS & browser / 系统和浏览器 | Result / 结果 | While locked / 锁屏实际表现 | After unlock / 解锁后 |
|---|---|---|---|---|
| iPhone | — | 未试 / untested | — | — |
| Android | — | 未试 / untested | — | — |

- [ ] Turn off Wi-Fi, use cellular and verify the private VPN. Sign in, open the inbox, press Start receiving. 手机关 Wi-Fi，用流量和私网 VPN 登录收件页，点开始接收。
- [ ] Send two known MP3 or M4A clips and a Chinese message. Verify order, title, readable history and unchanged volume. 发两段可播放的声音和一条中文文字，核对顺序、标题、历史文字和音量。
- [ ] Pause mid-clip, resume and replay the last completed clip. Check for overlap. 播放中暂停、继续、重听上一段，确认没有叠音。
- [ ] Lock the screen, send more messages, record what happens and reopen. 锁屏后再发，记录锁屏时实际发生了什么，解锁重开看能否接着收。
- [ ] Close during playback and reopen. Confirm the unfinished item resumes from its beginning and completed items stay skipped. 播到一半关页面再开，未收完的从该条开头重放，已完成的不重放。
- [ ] Send an invalid audio file with a supported extension followed by text. Verify the failed ID, explanation and continuation. 发一个扩展名支持但内容损坏的声音，后跟文字，确认显示失败编号、原因并继续。
- [ ] iPhone: set the ring/silent switch to silent, then receive a clip. Record whether it is audible. iPhone 静音开关打开时收声音，记录有没有声。
- [ ] While a large clip downloads, switch the phone to airplane mode for 30 seconds, then restore it. The clip must still arrive, not be skipped. 大段声音下载中开飞行模式 30 秒再关，这条要能收到，不能被跳过。
- [ ] Send a clip close to 20 MiB over a slow cellular link. It should finish even if it takes more than 40 seconds. 用慢流量收接近 20 MiB 的声音，超过 40 秒也应收完。
- [ ] Stop the bridge, empty `inbox/`, start it again with a page that is behind. The missed-messages line appears once, not every 25 seconds. 停服务、清空 inbox 再开，落后的页面只提示一次「太旧没留住」。
- [ ] On the sign-in page tick Show token and sign in with the typed token. 登录页勾「显示口令」，照着手打登录。
- [ ] Stop the bridge while waiting. Look for a connection error, restart and verify automatic recovery. 等待时停服务，确认提示连不上电脑，再启动会自动接上。
- [ ] Open the relayed website, verify images, scripts and read-only behavior. 打开被转网页，检查图片、脚本和默认只读限制。
