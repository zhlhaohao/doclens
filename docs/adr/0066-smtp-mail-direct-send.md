# SMTP 发信工具：直接投递（无发送前确认）+ 通讯录 fail-closed 兜底

状态：accepted（2026-12-03）

## 背景

用户需要一个 doclens 级别的发邮件能力：全局配置 SMTP 服务器（含密码），支持
标题 / 附件 / HTML 正文 / 抄送 / 个性化签名，并规划移除已装的 MailCraft MCP
（桌面邮箱客户端桥接，依赖 GUI 进程在跑）。发信是**对外、不可撤回**的动作——
邮件一经 SMTP 接收就收不回，而本系统的 agent 工具调用是模型自主发起的。

## 决定

**形态**：复刻 jimeng 模式（2026-10-28）——仓库内模块 `doclens/mailer/`
（client + MCP stdio server 壳 + CLI `doclens mail send|contacts`），代码级内置
注册（`mcp_client.builtin_server_configs()` 配了 `SMTP_HOST` 才挂载，不进设置页），
不单独发版。单账户，配置走全局 `.env` 的 `SMTP_*` 键（与 .env 同等保护，已被
Git 同步排除），不进模型预设体系。

**直接投递**：工具 `mcp__mailer__send` **无发送前确认**，调用即发。动机：邮件由
用户本人在对话中明确要求发出，再弹预览确认是重复劳动（与即梦「同步生成无需
确认」同哲学）。有意否决「默认总是确认 + `SMTP_CONFIRM=never` 全局关闭」——
既然单人使用场景下每次都会关掉，不如不做开关。

**安全网**（替代确认闸的三道）：

1. **通讯录 fail-closed**：人名 → 邮箱对照表 `contacts.json`（机器级本地资产，
   不参与同步）。人名**精确/别名**匹配；**多命中拒发**并返回候选清单让模型
   转问用户；**不像邮箱又不在通讯录的输入也拒发**（防「张总」被当地址投出去）；
   裸邮箱照发不拦（通讯录是便利不是白名单）。`me` 为保留字，指向用户本人邮箱，
   与 `SMTP_FROM` 独立（发信账户可能是公司 noreply）。
2. **工具描述约束**：要求模型「收件人不明确时先 ask_user_question 再调用」。
3. **cid 名白名单** `[A-Za-z0-9_-]+` + Markdown 渲染器 `validateLink` 只放行
   合法 cid——内嵌图路径注入不能把 `<img src>` 变成任意标签。

**正文默认 Markdown**（模型写 Markdown 比写 HTML 稳），`html=true` 可选；两种
模式都带纯文本替代部分（multipart/alternative）。Markdown → HTML 用
`markdown-it-py`（原本只是 rich 的传递依赖，显式升为直接依赖；零新增安装）。

**内嵌图片与附件参数分离**：`inline_images: {cid: 路径}` 走 `multipart/related`
+ `Content-Disposition: inline`；`attachments` 走 `multipart/mixed` 下载件。
同一文件可两者各挂一份。签名文件内不支持 cid（静态文件无路径映射）。

**签名 = 约定文件、零配置键**：`signature.html` / `signature.txt` 放数据目录，
不存在即无签名，单封 `signature=false` 可关。

**同步投递**：阻塞到 SMTP 接受/拒绝才返回（MCP 条目 timeout 120s 兜底）。

## 有意不做

- 多账户 / 预设体系接入（单人单机，会把「发一封」膨胀成「选账户再发」）
- 读信（IMAP）——本期只做投递，读信另立项；配置键预留 `IMAP_*` 命名空间
- 密码进 Windows 凭据管理器——与现有所有凭据口径（.env 明文）分叉，收益不抵复杂度
- 附件路径门禁——信任模型同直接投递；发 `Downloads\xxx.pdf` 是常见场景，拦了反而不便

## 后果

- 误发不可撤回的风险由「通讯录降错 + 描述约束」承担，而非确认闸；若将来出现
  误发事故，加确认是可逆改动（工具描述加一句 + 一个 `confirm` 参数），不翻本决策。
- MailCraft 退场**不与本决策耦合**：新工具真机验收通过前两条通道并存，之后另起
  一步移除 `mcp_servers.json` 条目并退役对应记忆。
- `test_architecture.py` 红线不受影响：mailer 是宿主模块，经 MCP 插槽暴露，planify
  零改动。
