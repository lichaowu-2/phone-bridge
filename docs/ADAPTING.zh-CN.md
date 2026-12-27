# 修改 phone-bridge 1.0.4 · [English](ADAPTING.md)

## 文件分工和常改处

- `phone_bridge.py` 解析命令、直连监听地址、检查网页资源，不走系统代理。`bridge.py` 负责监听、验证、会话、编号、收件保留和分段读取。`forwarding.py` 过滤请求头和响应头，转一个本机网页。
- `phone.html` 集中页面、样式、中英文文字和播放逻辑。改样子找 CSS，改文案找 words，语言跟随浏览器。浏览器用 localStorage 按同源地址记位置。
- `config.example.json` 提供默认值。改数据目录里 config.json 的 `retain`，填正整数，调小后重启会清理旧消息。登录多久改 bridge.py 的 `TTL`，同时影响 cookie 和服务端期限，重启后让旧登录作废。
- `tests/test_bridge.py` 测 HTTP 服务和命令行。浏览器看[手工验收单](MANUAL.md)。换掉 Tailscale 时，选可信私网，监听填私网 IP，用访问规则限制设备。用本机代理做 HTTPS 时保留 Host 和 Origin，打开 `https`，允许名单加上手机实际用的私网主机名。

## 存储

每份服务用独立目录。`token.txt` 存随机口令，`sessions.lock` 协调多个进程。服务运行时一直锁着 `server.lock`，进程一结束系统就会放开，文件留着没关系。`sessions.json` 用 cookie 哈希对应登录时间、上次来访、取到的最大编号。`inbox/` 放 JSON 和声音文件，带编号却没有对应记录的声音文件启动时会清掉。`sequence.json` 单独记发过和清过的最大编号。迁移前停服务，连同收件夹一起复制这个文件，才能在换电脑时保持编号。新电脑没有历史记录时，单靠时钟无法保证不回头。`bridge.log` 约 1 MiB 后重新记录。

## HTTP 接入

请求头用 `Authorization: Bearer <TOKEN>`，不要把口令放进网址。POST `/_phone/api/send`，文字用 application/json 和 `{"text":"你好"}`。声音直接发文件字节，Content-Type 写声音类型，标题可用编码后的 `?title=...`。超过 200 字或含控制字符的标题丢弃。成功返回整数 id，过大回 413，格式不支持回 415。回 500 就是没送到。没等到回应就断了，可能已经送到，不要直接重发。

GET `/_phone/api/next?after=-1` 返回空 id 和 latest。记下 latest，随后用 `after=<ID>` 轮询，客户端超时要超过 25 秒。id 为空就继续等。检查 missed 判断是否有遗漏，不用编号相减。显示文字或带验证去取声音 url，完成后记位置。连不上电脑时一直重试。电脑回应了但三次都不对（内容不全或错误状态）或格式放不了时，页面提示并跳过。服务端记录的位置只供查看。

## 不能动的几条

没口令不启动。本机也要口令。默认只听本机。默认只读。推送不认 cookie。

**你可以自己加**　用带口令的推送接口接入自己的程序。
