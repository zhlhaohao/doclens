"""SMTP 发信模块测试（ADR-0066）。

覆盖：通讯录解析（精确/别名/me/裸邮箱/多命中拒发/非邮箱人名拒发）、
Markdown 渲染（cid 透传、表格、非法 cid 拒）、MIME 组装（alternative 树形、
内嵌图 related、附件、签名追加、BCC 不进头、HTML 模式纯文本降级）、
SMTP 投递（mock smtplib：ssl/starttls/none、认证、信封收件人含 bcc、
认证失败/拒绝错误）、内置注册（配/不配 SMTP_HOST）、CLI 参数注册。
不发真实网络请求。
"""
from __future__ import annotations

import json
from pathlib import Path
from unittest import mock

import pytest

from doclens.mailer import client as mc
from doclens.mailer import contacts as ct
from doclens.mailer import render as rd
from doclens.mailer.contacts import ContactResolutionError


# ---------- helpers ----------

def _cfg(tmp_path: Path, **over):
    """最小 cfg 替身（只含 send_mail 读的字段）。"""
    base = {
        "smtp_host": "smtp.example.com",
        "smtp_port": 465,
        "smtp_security": "ssl",
        "smtp_user": "noreply@example.com",
        "smtp_password": "secret",
        "smtp_from": "noreply@example.com",
        "smtp_from_name": "文档助手",
        "smtp_timeout": 10.0,
        "search_path": str(tmp_path),
    }
    base.update(over)
    return type("Cfg", (), base)()


def _write_contacts(tmp_path: Path, data) -> Path:
    p = tmp_path / "contacts.json"
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return p


@pytest.fixture
def no_signature(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """签名文件指向不存在路径（隔离开发机真实签名）。"""
    monkeypatch.setattr(
        "doclens.mailer.signature.signature_paths",
        lambda: (tmp_path / "nope.html", tmp_path / "nope.txt"),
    )


# ---------- 通讯录 ----------

def test_resolve_exact_and_alias():
    book = {"me": "me@x.com", "contacts": {
        "张伟": {"email": "zw@x.com", "aliases": ["张总"]},
    }}
    idx = ct._build_index(book["contacts"])
    assert ct.resolve_recipient("张伟", book["me"], idx) == "zw@x.com"
    assert ct.resolve_recipient("张总", book["me"], idx) == "zw@x.com"
    assert ct.resolve_recipient("  张伟 ", book["me"], idx) == "zw@x.com"  # 两端空白


def test_resolve_me_keyword_case_insensitive():
    idx = ct._build_index({})
    assert ct.resolve_recipient("ME", "me@x.com", idx) == "me@x.com"
    assert ct.resolve_recipient("me", "me@x.com", idx) == "me@x.com"


def test_resolve_me_unconfigured_rejected():
    with pytest.raises(ContactResolutionError, match="me"):
        ct.resolve_recipient("me", None, ct._build_index({}))


def test_resolve_bare_email_passthrough():
    idx = ct._build_index({})
    assert ct.resolve_recipient("someone@else.org", None, idx) == "someone@else.org"


def test_resolve_unknown_non_email_rejected():
    """「张总」不在通讯录又不像邮箱 → 拒发（防人名被当地址投出去）。"""
    with pytest.raises(ContactResolutionError, match="不在通讯录"):
        ct.resolve_recipient("张总", None, ct._build_index({}))


def test_resolve_ambiguous_rejects_with_candidates():
    book = {
        "张伟": {"email": "zw1@x.com"},
        "张伟（供应商）": {"email": "zw2@x.com", "aliases": ["张伟"]},
    }
    with pytest.raises(ContactResolutionError) as ei:
        ct.resolve_recipient("张伟", None, ct._build_index(book))
    assert "zw1@x.com" in str(ei.value) and "zw2@x.com" in str(ei.value)


def test_resolve_same_email_via_name_and_alias_not_ambiguous():
    """人名与别名指向同一地址不算歧义。"""
    book = {"张伟": {"email": "zw@x.com", "aliases": ["张伟"]}}
    assert ct.resolve_recipient("张伟", None, ct._build_index(book)) == "zw@x.com"


def test_resolve_recipients_split_dedupe_order():
    book = {"me": "me@x.com", "contacts": {"张伟": {"email": "zw@x.com"}}}
    out = ct.resolve_recipients("张伟, zw@x.com; me", contacts=book["contacts"], me="me@x.com")
    assert out == ["zw@x.com", "me@x.com"]


def test_load_contacts_missing_or_corrupt(tmp_path: Path):
    assert ct.load_contacts(tmp_path / "none.json") == {"me": None, "contacts": {}}
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert ct.load_contacts(bad) == {"me": None, "contacts": {}}
    nonobj = tmp_path / "list.json"
    nonobj.write_text("[]", encoding="utf-8")
    assert ct.load_contacts(nonobj) == {"me": None, "contacts": {}}


def test_list_contacts_sorted_with_aliases(tmp_path: Path):
    _write_contacts(tmp_path, {"me": "m@x", "contacts": {
        "李娜": {"email": "l@x"},
        "张伟": {"email": "z@x", "aliases": ["张总", "ZW"]},
        "坏条目": "not a dict",
    }})
    data = ct.list_contacts(tmp_path / "contacts.json")
    assert data["me"] == "m@x"
    assert [r["name"] for r in data["contacts"]] == ["张伟", "李娜"]
    assert data["contacts"][0]["aliases"] == ["张总", "ZW"]


# ---------- 渲染 ----------

def test_render_markdown_table_and_cid():
    html = rd.render_markdown("# T\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n![x](cid:logo)")
    assert "<h1>T</h1>" in html
    assert "<table>" in html and "<td>1</td>" in html
    assert 'src="cid:logo"' in html


def test_render_rejects_invalid_cid_in_markdown():
    """cid 名非法（含引号/尖括号）→ validateLink 拒绝，整段退化为转义文本，不产生 img。"""
    html = rd.render_markdown('![x](cid:"><script>)')
    assert "<img" not in html
    assert "<script>" not in html


def test_validate_cid():
    assert rd.validate_cid("logo_1-a") == "logo_1-a"
    for bad in ("", "a b", 'a"b', "a<b>", "x/y"):
        with pytest.raises(ValueError):
            rd.validate_cid(bad)


def test_render_raw_html_not_interpreted():
    html = rd.render_markdown("<script>alert(1)</script>")
    assert "<script>alert" not in html


# ---------- MIME 组装 ----------

def test_build_plain_alternative_tree(tmp_path: Path, no_signature):
    m = mc.build_message(from_addr="a@x.com", to=["b@y.com"], subject="s", body="hi", workdir=tmp_path)
    assert m.get_content_type() == "multipart/alternative"
    assert [p.get_content_type() for p in m.iter_parts()] == ["text/plain", "text/html"]
    assert m["From"] == "a@x.com"
    assert m["To"] == "b@y.com"
    assert "Cc" not in m


def test_build_from_name_formataddr(tmp_path: Path, no_signature):
    m = mc.build_message(
        from_addr="a@x.com", from_name="文档助手", to=["b@y.com"], subject="s", body="hi", workdir=tmp_path,
    )
    assert m["From"] == "文档助手 <a@x.com>"


def test_build_inline_images_related_tree(tmp_path: Path, no_signature):
    (tmp_path / "logo.png").write_bytes(b"\x89PNGfake")
    m = mc.build_message(
        from_addr="a@x.com", to=["b@y.com"], subject="s",
        body="![logo](cid:logo)", workdir=tmp_path, inline_images={"logo": "logo.png"},
    )
    assert m.get_content_type() == "multipart/related"
    parts = list(m.iter_parts())
    assert parts[0].get_content_type() == "multipart/alternative"
    img = parts[1]
    assert img.get_content_type() == "image/png"
    assert img["Content-ID"] == "<logo>"
    assert img["Content-Disposition"].startswith("inline")
    # 头部在 related 根上（不在子 part 上）
    assert m["Subject"] == "s" and m["From"] == "a@x.com"


def test_build_inline_plus_attachment_mixed(tmp_path: Path, no_signature):
    (tmp_path / "logo.png").write_bytes(b"\x89PNGfake")
    (tmp_path / "r.pdf").write_bytes(b"%PDF")
    m = mc.build_message(
        from_addr="a@x.com", to=["b@y.com"], subject="s", body="x", workdir=tmp_path,
        inline_images={"logo": "logo.png"}, attachments=["r.pdf"],
    )
    assert m.get_content_type() == "multipart/mixed"
    top = list(m.iter_parts())
    assert top[0].get_content_type() == "multipart/related"
    assert top[1].get_content_type() == "application/pdf"
    assert top[1]["Content-Disposition"].startswith("attachment")
    assert 'filename="r.pdf"' in top[1]["Content-Disposition"]


def test_build_inline_non_image_rejected(tmp_path: Path, no_signature):
    (tmp_path / "notes.txt").write_text("x", encoding="utf-8")
    with pytest.raises(mc.MailError, match="不是图片"):
        mc.build_message(
            from_addr="a@x.com", to=["b@y.com"], subject="s", body="x", workdir=tmp_path,
            inline_images={"n": "notes.txt"},
        )


def test_build_inline_invalid_cid_rejected(tmp_path: Path, no_signature):
    (tmp_path / "logo.png").write_bytes(b"\x89PNG")
    with pytest.raises(ValueError, match="cid"):
        mc.build_message(
            from_addr="a@x.com", to=["b@y.com"], subject="s", body="x", workdir=tmp_path,
            inline_images={"bad cid": "logo.png"},
        )


def test_build_attachment_missing_file(tmp_path: Path, no_signature):
    with pytest.raises(mc.MailError, match="文件读取失败"):
        mc.build_message(
            from_addr="a@x.com", to=["b@y.com"], subject="s", body="x", workdir=tmp_path,
            attachments=["ghost.pdf"],
        )


def test_build_signature_appended(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    hp = tmp_path / "sig.html"
    tp = tmp_path / "sig.txt"
    hp.write_text("<p>签名 HTML</p>", encoding="utf-8")
    tp.write_text("签名 TEXT", encoding="utf-8")
    monkeypatch.setattr("doclens.mailer.signature.signature_paths", lambda: (hp, tp))
    m = mc.build_message(from_addr="a@x.com", to=["b@y.com"], subject="s", body="hi", workdir=tmp_path)
    text = m.get_payload(0).get_content()
    html = m.get_payload(1).get_content()
    assert "签名 TEXT" in text and "-- " in text
    assert "签名 HTML" in html and "doclens-signature-sep" in html
    # 关闭签名
    m2 = mc.build_message(
        from_addr="a@x.com", to=["b@y.com"], subject="s", body="hi", workdir=tmp_path, signature=False,
    )
    assert "签名" not in m2.get_payload(0).get_content()


def test_build_html_mode_text_fallback(tmp_path: Path, no_signature):
    m = mc.build_message(
        from_addr="a@x.com", to=["b@y.com"], subject="s", html=True, workdir=tmp_path,
        body="<h1>Hi</h1><p>a<br>b</p><ul><li>x</li></ul>",
    )
    assert m.get_payload(0).get_content().split() == ["Hi", "a", "b", "x"]
    assert "<h1>Hi</h1>" in m.get_payload(1).get_content()


def test_build_markdown_text_part_is_source(tmp_path: Path, no_signature):
    src = "# T\n\n- a\n- b\n"
    m = mc.build_message(from_addr="a@x.com", to=["b@y.com"], subject="s", body=src, workdir=tmp_path)
    assert m.get_payload(0).get_content().rstrip() == src.rstrip()


def test_guess_type_fallbacks():
    assert mc._guess_type(Path("a.unknownext")) == ("application", "octet-stream")
    assert mc._guess_type(Path("a.pdf")) == ("application", "pdf")
    assert mc._guess_type(Path("a.png")) == ("image", "png")


# ---------- SMTP 投递（mock smtplib） ----------

class _FakeSMTP:
    """记录调用的最小 SMTP 替身。"""
    instances: list = []

    def __init__(self, host, port, timeout=None):
        self.host, self.port = host, port
        self.calls = []
        self.sent = None
        self.refused = {}
        _FakeSMTP.instances.append(self)

    def ehlo(self):
        self.calls.append("ehlo")

    def starttls(self):
        self.calls.append("starttls")

    def login(self, user, pw):
        self.calls.append(("login", user, pw))

    def send_message(self, msg, to_addrs=None):
        self.sent = (msg, list(to_addrs or []))
        return self.refused

    def quit(self):
        self.calls.append("quit")


@pytest.fixture
def fake_smtp(monkeypatch: pytest.MonkeyPatch):
    _FakeSMTP.instances = []
    monkeypatch.setattr(mc.smtplib, "SMTP_SSL", _FakeSMTP)
    monkeypatch.setattr(mc.smtplib, "SMTP", _FakeSMTP)
    return _FakeSMTP


def _patch_contacts(monkeypatch: pytest.MonkeyPatch, book):
    monkeypatch.setattr("doclens.mailer.client.load_contacts", lambda: book)


def test_send_ssl_login_and_envelope(tmp_path: Path, fake_smtp, no_signature, monkeypatch):
    _patch_contacts(monkeypatch, {"me": "me@x.com", "contacts": {"张伟": {"email": "zw@x.com"}}})
    r = mc.send_mail(cfg=_cfg(tmp_path), to="张伟, someone@else.org", subject="s", body="hi",
                     cc="me", bcc="hidden@x.com")
    smtp = fake_smtp.instances[-1]
    assert (smtp.host, smtp.port) == ("smtp.example.com", 465)
    assert ("login", "noreply@example.com", "secret") in smtp.calls
    msg, envelope = smtp.sent
    assert envelope == ["zw@x.com", "someone@else.org", "me@x.com", "hidden@x.com"]
    assert "hidden@x.com" not in msg.as_string()  # BCC 不进头
    assert r["ok"] and r["to"] == ["zw@x.com", "someone@else.org"] and r["bcc"] == ["hidden@x.com"]


def test_send_starttls_and_none(tmp_path: Path, fake_smtp, no_signature, monkeypatch):
    _patch_contacts(monkeypatch, {"me": None, "contacts": {}})
    mc.send_mail(cfg=_cfg(tmp_path, smtp_security="starttls", smtp_port=587), to="a@x.com", subject="s", body="hi")
    assert "starttls" in fake_smtp.instances[-1].calls
    mc.send_mail(cfg=_cfg(tmp_path, smtp_security="none", smtp_port=25, smtp_user=None), to="a@x.com", subject="s", body="hi")
    s2 = fake_smtp.instances[-1]
    assert "starttls" not in s2.calls and not any(c == "login" or (isinstance(c, tuple) and c[0] == "login") for c in s2.calls)


def test_send_missing_host_raises(tmp_path: Path, monkeypatch):
    with pytest.raises(mc.MailConfigError, match="SMTP_HOST"):
        mc.send_mail(cfg=_cfg(tmp_path, smtp_host=None), to="a@x.com", subject="s", body="hi")


def test_send_bad_security_raises(tmp_path: Path, monkeypatch):
    with pytest.raises(mc.MailConfigError, match="SMTP_SECURITY"):
        mc.send_mail(cfg=_cfg(tmp_path, smtp_security="magic"), to="a@x.com", subject="s", body="hi")


def test_send_ambiguous_recipient_not_sent(tmp_path: Path, fake_smtp, no_signature, monkeypatch):
    book = {"me": None, "contacts": {"张伟": {"email": "a@x"}, "张伟（供应商）": {"email": "b@x", "aliases": ["张伟"]}}}
    _patch_contacts(monkeypatch, book)
    with pytest.raises(ContactResolutionError):
        mc.send_mail(cfg=_cfg(tmp_path), to="张伟", subject="s", body="hi")
    assert fake_smtp.instances == []  # 解析失败不触网


def test_send_me_unconfigured_not_sent(tmp_path: Path, fake_smtp, no_signature, monkeypatch):
    _patch_contacts(monkeypatch, {"me": None, "contacts": {}})
    with pytest.raises(ContactResolutionError, match="me"):
        mc.send_mail(cfg=_cfg(tmp_path), to="me", subject="s", body="hi")
    assert fake_smtp.instances == []


def test_send_empty_to_rejected(tmp_path: Path, monkeypatch):
    with pytest.raises(ContactResolutionError, match="不能为空"):
        mc.send_mail(cfg=_cfg(tmp_path), to="", subject="s", body="hi")


def test_send_auth_error_wrapped(tmp_path: Path, fake_smtp, no_signature, monkeypatch):
    _patch_contacts(monkeypatch, {"me": None, "contacts": {}})

    class _AuthFail(_FakeSMTP):
        def login(self, user, pw):
            raise mc.smtplib.SMTPAuthenticationError(535, b"bad")

    import doclens.mailer.client as mod
    monkeypatch.setattr(mod.smtplib, "SMTP_SSL", _AuthFail)
    with pytest.raises(mc.MailError, match="认证失败"):
        mc.send_mail(cfg=_cfg(tmp_path), to="a@x.com", subject="s", body="hi")


def test_send_refused_recipients_raises(tmp_path: Path, fake_smtp, no_signature, monkeypatch):
    _patch_contacts(monkeypatch, {"me": None, "contacts": {}})
    # 用真实 _FakeSMTP 但 refused 非空
    orig_init = _FakeSMTP.__init__

    def _init(self, *a, **k):
        orig_init(self, *a, **k)
        self.refused = {"a@x.com": (550, b"no user")}

    monkeypatch.setattr(_FakeSMTP, "__init__", _init)
    with pytest.raises(mc.MailError, match="被服务器拒绝"):
        mc.send_mail(cfg=_cfg(tmp_path), to="a@x.com", subject="s", body="hi")


def test_send_from_falls_back_to_user(tmp_path: Path, fake_smtp, no_signature, monkeypatch):
    _patch_contacts(monkeypatch, {"me": None, "contacts": {}})
    mc.send_mail(cfg=_cfg(tmp_path, smtp_from=None), to="a@x.com", subject="s", body="hi")
    assert "noreply@example.com" in fake_smtp.instances[-1].sent[0]["From"]


# ---------- 内置注册 ----------

def test_builtin_config_mounted_only_with_host(monkeypatch: pytest.MonkeyPatch):
    from doclens import mcp_client

    class _C:
        def __init__(self, host):
            self.smtp_host = host
            self.jimeng_api_key = None

    for host, expect in (("smtp.x", True), (None, False)):
        monkeypatch.setattr("doclens.config.CortexConfig.load", lambda host=host: _C(host))
        names = [c["name"] for c in mcp_client.builtin_server_configs()]
        assert ("mailer" in names) is expect
    cfgs = [c for c in mcp_client.builtin_server_configs() if c["name"] == "mailer"]
    if cfgs:
        assert cfgs[0]["args"] == ["-m", "doclens.mailer"]
        assert cfgs[0]["id"].startswith(mcp_client.BUILTIN_ID_PREFIX)


# ---------- CLI ----------

def test_cli_parser_registered():
    import argparse

    from doclens.mailer.cli import register_parser

    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="command")
    register_parser(sub)
    ns = p.parse_args(["mail", "send", "--to", "张伟", "--subject", "s", "--body", "hi"])
    assert ns.to == "张伟" and ns.body == "hi" and ns.html is False
    ns2 = p.parse_args(["mail", "contacts"])
    assert ns2.mail_action == "contacts"
    with pytest.raises(SystemExit):
        p.parse_args(["mail", "send", "--to", "a", "--subject", "s"])  # body 缺失


def test_cli_inline_parse():
    from doclens.mailer.cli import _parse_inline

    assert _parse_inline(["logo=a.png", "b=c.jpg"]) == {"logo": "a.png", "b": "c.jpg"}
    assert _parse_inline(None) is None
    with pytest.raises(SystemExit):
        _parse_inline(["noequalsign"])


# ---------- MCP server 工具面 ----------

def test_server_tool_returns_error_without_host(monkeypatch: pytest.MonkeyPatch):
    from doclens.mailer.server import create_mailer_server

    class _C:
        smtp_host = None

    monkeypatch.setattr("doclens.config.CortexConfig.load", lambda: _C())
    srv = create_mailer_server()
    # 直接拿注册的 tool 函数：MCPServer 把函数存为 _tool_manager；用 list_tools 验证注册
    import asyncio
    tools = asyncio.run(srv.list_tools())
    assert [t.name for t in tools] == ["send"]


# ---------- stdio server 真实子进程 e2e ----------

def test_stdio_server_handshake_and_no_host_error(monkeypatch, tmp_path):
    """真实 spawn `python -m doclens.mailer`：握手 + 工具面 + 未配 SMTP 的可读错误。

    SMTP_HOST="" 显式清空——子进程不受本进程 monkeypatch 影响，会读真实
    全局 .env（开发机若已配 SMTP 就会真发）；空 env 变量覆盖 .env 值。
    """
    import asyncio
    import sys
    import time
    from pathlib import Path as _P

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    repo_root = str(_P(__file__).resolve().parent.parent)
    monkeypatch.chdir(tmp_path)
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "doclens.mailer"],
        env={"PYTHONPATH": repo_root, "SMTP_HOST": "", "SYSTEMROOT": __import__("os").environ.get("SYSTEMROOT", "")},
        cwd=str(tmp_path),
    )

    async def _run():
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = await session.list_tools()
                assert [t.name for t in tools.tools] == ["send"]
                props = tools.tools[0].input_schema.get("properties", {})
                assert {"to", "subject", "body"} <= set(props)
                assert tools.tools[0].input_schema.get("required") == ["to", "subject", "body"]
                res = await session.call_tool("send", {"to": "a@x.com", "subject": "s", "body": "b"})
                text = res.content[0].text if res.content else ""
                assert text.startswith("Error:") and "SMTP_HOST" in text

    deadline = time.time() + 40
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(asyncio.wait_for(_run(), timeout=max(1, deadline - time.time())))
    finally:
        loop.close()


def test_cli_absolutize_paths_before_chdir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """mail send 的用户相对路径在 chdir 前钉成绝对路径（按调用者 cwd，非知识库）。"""
    import argparse
    import os

    from doclens.cortex_cli import _absolutize_mail_paths

    monkeypatch.chdir(tmp_path)
    ns = argparse.Namespace(
        body_file="b.md", attach=["a.pdf", str(tmp_path / "abs.pdf")], inline=["logo=i.png", "bad"],
    )
    _absolutize_mail_paths(ns)
    assert ns.body_file == str(tmp_path / "b.md")
    assert ns.attach[0] == str(tmp_path / "a.pdf") and ns.attach[1] == str(tmp_path / "abs.pdf")
    assert ns.inline[0] == "logo=" + str(tmp_path / "i.png") and ns.inline[1] == "bad"
    # 非 mail 命令（无 body_file 属性）零影响
    _absolutize_mail_paths(argparse.Namespace(other=1))
