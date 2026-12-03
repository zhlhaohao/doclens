"""SMTP 发信模块（2026-12-03 决议，ADR-0066）。

doclens 内置能力，定位与 ``doclens.jimeng`` 同级（三件套共享同一核心）：

- ``client``：核心——MIME 组装（Markdown/HTML 正文 + 纯文本替代 + 附件 +
  CID 内嵌图 + 签名）+ ``smtplib`` 投递
- ``contacts``：通讯录（人名 → 邮箱；``me`` 保留条目；多命中拒发）
- ``signature``：约定文件 ``signature.html`` / ``signature.txt`` 读取
- ``render``：Markdown → HTML（markdown-it-py，放行 ``cid:`` 链接）
- ``server``：MCP stdio server 壳（GUI 内置注册，工具名 ``mcp__mailer__send``）
- ``cli``：``doclens mail send`` / ``doclens mail contacts`` 子命令

配置 = 全局 .env 的 ``SMTP_*`` 键（配了 ``SMTP_HOST`` 才挂载工具）；
不进 dist-workspace、不单独发版。只管投递，不读收件箱。
"""
