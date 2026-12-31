# -*- coding: utf-8 -*-
"""ADR-0139 应用自更新：渠道判定 / PyPI 选版 / 状态文件 / API 门禁 / 更新器原语。

不碰真实 pip、不碰真实进程：
- check_latest 用 monkeypatch 替换 urlopen；
- apply 在开发态（源码树）必须 404——测试跑在源码树，天然覆盖「开发版无入口」；
- 更新器的 discover / graceful_stop 用假 psutil 模块注入。
"""
import asyncio
import json
import io
import os
import time
from pathlib import Path

import pytest

from doclens import updater
from doclens import update_agent as ua
from doclens.update_agent import acquire_lock, discover_instances, lock_path
from doclens.web_v2.api import update as update_api
from doclens.web_v2.api.errors import CortexAPIError, register_error_handlers


# ---------------------------------------------------------------------------
# 渠道与选版（用户明确的规则：dev 跟 dev、正式跟正式，不提供手动切换）
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("ver,channel", [
    ("1.2.126.dev30", "dev"),
    ("1.2.0rc1", "dev"),
    ("1.2.0b2", "dev"),
    ("1.2.125", "stable"),
    ("not-a-version", "stable"),
])
def test_channel_follows_installed_version(ver, channel):
    assert updater.channel_for(ver) == channel


def test_pick_latest_stable_excludes_pre():
    assert updater.pick_latest(["1.2.125", "1.2.126.dev30", "1.2.124"], "stable") == "1.2.125"


def test_pick_latest_dev_takes_all_max():
    assert updater.pick_latest(["1.2.125", "1.2.126.dev30", "1.2.124"], "dev") == "1.2.126.dev30"


def test_pick_latest_dev_does_not_miss_higher_stable():
    """PEP 440：1.2.126.dev30 < 1.2.127 → dev 渠道取全量最大值不会漏稳定版。"""
    assert updater.pick_latest(["1.2.125", "1.2.126.dev30", "1.2.127"], "dev") == "1.2.127"


def test_pick_latest_ignores_garbage_and_empty():
    assert updater.pick_latest(["garbage", "1.2.1"], "stable") == "1.2.1"
    assert updater.pick_latest([], "stable") is None


def test_check_latest_dev_channel(monkeypatch):
    class _Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    payload = json.dumps({"releases": {"1.2.125": [{}], "1.2.126.dev30": [{}], "1.2.126.dev31": [{}]}}).encode()
    monkeypatch.setattr(updater, "urlopen", lambda *a, **k: _Resp(payload))
    chk = updater.check_latest("1.2.126.dev30")
    assert chk.channel == "dev"
    assert chk.latest == "1.2.126.dev31"
    assert chk.has_update is True
    assert chk.error is None


def test_check_latest_stable_channel_no_update(monkeypatch):
    class _Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    payload = json.dumps({"releases": {"1.2.125": [{}], "1.2.126.dev30": [{}]}}).encode()
    monkeypatch.setattr(updater, "urlopen", lambda *a, **k: _Resp(payload))
    chk = updater.check_latest("1.2.125")
    assert chk.channel == "stable"
    assert chk.latest == "1.2.125"
    assert chk.has_update is False


def test_check_latest_network_error_lands_in_error_field(monkeypatch):
    def boom(*a, **k):
        raise OSError("pypi unreachable")

    monkeypatch.setattr(updater, "urlopen", boom)
    chk = updater.check_latest("1.2.125")
    assert chk.has_update is False
    assert "unreachable" in (chk.error or "")


# ---------------------------------------------------------------------------
# 状态文件（跨进程 / 跨重启契约）
# ---------------------------------------------------------------------------

def test_state_roundtrip_and_clear(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(updater, "state_dir", lambda: tmp_path)
    st = updater.UpdateState(status="pending", target="1.2.127", channel="stable",
                             from_version="1.2.126", started_at=time.time(), token="t")
    updater.write_state(st)
    back = updater.read_state()
    assert back is not None and back.target == "1.2.127" and back.token == "t"
    updater.clear_state()
    assert updater.read_state() is None


def test_state_corrupt_returns_none(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(updater, "state_dir", lambda: tmp_path)
    (tmp_path / updater.STATE_FILENAME).write_text("{not json", encoding="utf-8")
    assert updater.read_state() is None


def test_state_ignores_unknown_keys(tmp_path: Path, monkeypatch):
    """旧 agent 写的多余字段不让新 GUI 崩（契约向前兼容）。"""
    monkeypatch.setattr(updater, "state_dir", lambda: tmp_path)
    (tmp_path / updater.STATE_FILENAME).write_text(
        json.dumps({"status": "ok", "target": "1.2.127", "future_field": 1}), encoding="utf-8")
    assert updater.read_state().status == "ok"  # type: ignore[union-attr]


# ---------------------------------------------------------------------------
# API 门禁
# ---------------------------------------------------------------------------

def test_check_in_dev_mode_404():
    """源码树运行 = 开发版 → 无入口（测试本身跑在源码树，_DEV_MODE 为真）。"""
    with pytest.raises(CortexAPIError) as ei:
        asyncio.run(update_api.check_update())
    assert ei.value.status == 404


def _force_installed(monkeypatch):
    """绕过发行版门禁：prepare 在 token 校验前先查安装模式，源码树测试需伪造。"""
    from doclens.web_v2 import app as app_mod
    monkeypatch.setattr(app_mod, "_DEV_MODE", False)
    monkeypatch.setattr("doclens.config.is_installed_mode", lambda: True)


def test_prepare_rejects_bad_or_missing_token(monkeypatch):
    _force_installed(monkeypatch)
    monkeypatch.setattr(updater, "read_state", lambda: None)
    with pytest.raises(CortexAPIError) as ei:
        asyncio.run(update_api.prepare_update(_FakeRequest(), update_api.PrepareRequest(token="x")))
    assert ei.value.status == 403

    st = updater.UpdateState(status="pending", token="right")
    monkeypatch.setattr(updater, "read_state", lambda: st)
    with pytest.raises(CortexAPIError) as ei:
        asyncio.run(update_api.prepare_update(_FakeRequest(), update_api.PrepareRequest(token="wrong")))
    assert ei.value.status == 403


def test_apply_rejects_target_mismatch(monkeypatch):
    """前端传来的 target 不可信：与 PyPI 最新不一致 → 409，不拉更新器。"""
    _force_installed(monkeypatch)
    monkeypatch.setattr(updater, "_installed_version", lambda: "1.2.125")
    monkeypatch.setattr(
        updater, "check_latest",
        lambda v, **k: updater.UpdateCheck(current="1.2.125", latest="1.2.127", channel="stable",
                                           has_update=True),
    )
    spawned = []
    monkeypatch.setattr(updater, "spawn_agent", lambda **k: spawned.append(k) or {"ok": True})
    with pytest.raises(CortexAPIError) as ei:
        asyncio.run(update_api.apply_update(_FakeRequest(), update_api.UpdateApplyRequest(target="9.9.9")))
    assert ei.value.status == 409
    assert not spawned


class _FakeState:
    runtime_port = 7860
    runtime_host = "127.0.0.1"


class _FakeRequest:
    app = type("A", (), {"state": _FakeState()})()


# ---------------------------------------------------------------------------
# 更新器原语：安装级锁 / 实例发现过滤 / pip 命令
# ---------------------------------------------------------------------------

def test_install_lock_exclusive_and_stale_recovery(tmp_path: Path):
    lp = lock_path(tmp_path)
    h = acquire_lock(lp)
    assert h is not None
    try:
        assert acquire_lock(lp) is None, "第二个 agent 必须拿不到锁"
    finally:
        h.close()
        lp.unlink()
    h1 = acquire_lock(lp)
    assert h1 is not None
    h1.close()
    lp.unlink()
    # 残留锁超 30 分钟 → 视为陈旧可抢
    lp.parent.mkdir(parents=True, exist_ok=True)
    lp.touch()
    import os
    old = time.time() - 3600
    os.utime(lp, (old, old))
    h2 = acquire_lock(lp)
    assert h2 is not None
    h2.close()
    lp.unlink(missing_ok=True)


def test_same_install_uv_venv_forms(monkeypatch):
    """2026-12-26 腾讯云 Linux 真机：uv venv 下 psutil exe = base 解释器，sys.executable
    = venv 路径——按 exe 比较 discover 返回 0 个进程，老实例一个没杀。判据必须看
    cmdline[0] 的解释器路径（uv venv 下 realpath 与 sys.executable 一致）。"""
    import sys
    base = r"C:\base\python.exe"
    venv = r"C:\venvs\doclens\Scripts\python.exe"
    other = r"C:\other\.venv\Scripts\python.exe"
    cmd = f"{venv} -m doclens gui --port 7060"
    # uv venv 发行版实例：exe=base（psutil），cmdline[0]=venv；agent 的 sys.executable=venv
    monkeypatch.setattr(sys, "executable", venv)
    assert ua._same_install(base, cmd, venv) is True, "uv venv 发行版实例必须被发现"
    # 另一 venv（不同安装）：False
    assert ua._same_install(other, f"{other} -m doclens gui", other) is False
    # 发行版 agent（sys.executable=base）看 dev-venv 实例：False（开发版不被误杀）
    monkeypatch.setattr(sys, "executable", base)
    assert ua._same_install(base, cmd, venv) is False


def test_discover_finds_linux_bin_entrypoint(monkeypatch):
    """2026-12-30 腾讯云 Linux 真机：GUI 经 `<venv>/bin/doclens gui` 启动，而
    _GUI_MARKERS 只有 scripts\doclens / doclens.exe / -m doclens——Linux 的
    `bin/doclens` 一个都匹配不上，结果 discover 只发现 mcp、发现不了 GUI。"""
    import sys
    me = sys.executable
    bin_dir = os.path.dirname(me)
    procs = [
        {"pid": 101, "ppid": 1, "name": "python", "exe": me,
         "cmdline": [me, bin_dir + "/bin/doclens", "gui", "--port", "7060"]},
        {"pid": 102, "ppid": 101, "name": "python", "exe": me,
         "cmdline": [me, "-m", "doclens.arxiv"]},
    ]

    class _FakePsutil:
        NoSuchProcess = type("NoSuchProcess", (Exception,), {})
        AccessDenied = type("AccessDenied", (Exception,), {})

        @staticmethod
        def process_iter(attrs=None):
            for p in procs:
                yield type("P", (), {"info": p, "pid": p["pid"]})()

    monkeypatch.setitem(sys.modules, "psutil", _FakePsutil)
    out = {i["pid"]: i["kind"] for i in ua.discover_instances()}
    assert out == {101: "gui", 102: "mcp"}, "bin/doclens 形态必须发现为 gui，mcp 仍是 mcp"


def test_discover_filters_by_interpreter_and_kind(monkeypatch):
    """同解释器 → gui/mcp；开发版 venv 解释器 → 排除；无关 python → 排除。"""
    import sys
    # 测试跑在 venv 下；发行版更新器的 sys.executable 是 base 解释器——伪造之，
    # 否则「排除 venv」规则会把所有候选（cmdline 含测试 venv 路径）一并排掉
    me = r"C:\Python313\python.exe"
    monkeypatch.setattr(sys, "executable", me)
    fake_procs = [
        {"pid": 101, "ppid": 1, "name": "python.exe", "exe": me,
         "cmdline": [me, "-m", "doclens", "gui", "--port", "7860"]},
        {"pid": 102, "ppid": 101, "name": "python.exe", "exe": me,
         "cmdline": [me, "-m", "doclens.arxiv"]},
        {"pid": 103, "ppid": 1, "name": "python.exe", "exe": me,
         "cmdline": [me, "tmp/fig1.py"]},
        {"pid": 104, "ppid": 1, "name": "python.exe", "exe": r"C:\dev\.venv\Scripts\python.exe",
         "cmdline": ["x", "-m", "doclens", "gui"]},
        # dev33 真机事故形态：exe 是 base 解释器（venv trampoline 误报），
        # 但 cmdline[0] 暴露 .venv —— 必须靠 cmdline 排除
        {"pid": 106, "ppid": 1, "name": "python.exe", "exe": me,
         "cmdline": [r"C:\Users\x\github\cortex\.venv\Scripts\python.exe", "-m", "doclens", "gui", "--port", "7861"]},
        {"pid": 105, "ppid": 1, "name": "doclens.exe",
         "exe": r"C:\Python313\Scripts\doclens.exe", "cmdline": ["doclens.exe"]},
    ]

    class _FakePsutil:
        NoSuchProcess = type("NoSuchProcess", (Exception,), {})
        AccessDenied = type("AccessDenied", (Exception,), {})

        @staticmethod
        def process_iter(attrs=None):
            for p in fake_procs:
                yield type("P", (), {"info": p, "pid": p["pid"]})()

    monkeypatch.setitem(__import__("sys").modules, "psutil", _FakePsutil)
    out = {i["pid"]: i["kind"] for i in discover_instances()}
    assert out == {101: "gui", 102: "mcp", 105: "launcher"}, "venv 实例（含 exe 误报形态）必须被排除"


def test_discover_never_lists_self_or_parent(monkeypatch):
    """更新器自己是 GUI 的子进程——入列就会被杀树逻辑干掉（dev33 事故根因）。"""
    import os
    import sys
    me = r"C:\Python313\python.exe"
    monkeypatch.setattr(sys, "executable", me)
    procs = [
        {"pid": os.getpid(), "ppid": os.getppid(), "name": "python.exe", "exe": me,
         "cmdline": [me, "-m", "doclens", "gui"]},
        {"pid": os.getppid(), "ppid": 1, "name": "python.exe", "exe": me,
         "cmdline": [me, "-m", "doclens", "gui"]},
        {"pid": 999, "ppid": 1, "name": "python.exe", "exe": me,
         "cmdline": [me, "-m", "doclens", "gui"]},
    ]

    class _FakePsutil:
        NoSuchProcess = type("NoSuchProcess", (Exception,), {})
        AccessDenied = type("AccessDenied", (Exception,), {})

        @staticmethod
        def process_iter(attrs=None):
            for p in procs:
                yield type("P", (), {"info": p, "pid": p["pid"]})()

    monkeypatch.setitem(__import__("sys").modules, "psutil", _FakePsutil)
    assert [i["pid"] for i in discover_instances()] == [999]


def test_graceful_stop_kill_loop_skips_self_and_parent(monkeypatch):
    """即使 self/parent 混进 instances，强杀循环也不动它们。"""
    import os
    import sys

    me_pid, parent_pid = os.getpid(), os.getppid()
    killed: list[int] = []

    class _Proc:
        def __init__(self, pid):
            self.pid = pid

        def is_running(self):
            return True

        def cwd(self):
            return ""

        def children(self, recursive=False):
            # 把 agent 自己伪装成 GUI 的子进程（真实父子关系）
            return [_Proc(me_pid)] if self.pid == 9999 else []

        def kill(self):
            killed.append(self.pid)

    class _FakePsutil:
        NoSuchProcess = type("NoSuchProcess", (Exception,), {})
        AccessDenied = type("AccessDenied", (Exception,), {})
        Error = Exception
        CONN_LISTEN = "LISTEN"

        @staticmethod
        def Process(pid):
            return _Proc(pid)

        @staticmethod
        def pid_exists(pid):
            return True

        @staticmethod
        def wait_procs(procs, timeout=None):
            return ([], [])

    monkeypatch.setitem(sys.modules, "psutil", _FakePsutil)
    monkeypatch.setattr(ua, "_list_ports_of_pid", lambda pid: [])
    monkeypatch.setattr(ua, "_probe_prepare", lambda port, token: None)
    monkeypatch.setattr(ua.time, "sleep", lambda s: None)
    instances = [{"pid": me_pid, "ppid": 1, "kind": "gui", "cmdline": ""},
                 {"pid": parent_pid, "ppid": 1, "kind": "launcher", "cmdline": ""},
                 {"pid": 9999, "ppid": 1, "kind": "gui", "cmdline": ""}]
    ua.graceful_stop(instances, token="t", known={})
    assert me_pid not in killed and parent_pid not in killed
    assert 9999 in killed


def test_run_pip_command_only_doclens_with_pre_for_dev(monkeypatch):
    monkeypatch.setattr(ua, "pip_writable", lambda: True)
    monkeypatch.setattr(ua, "pip_target_flags", lambda: [])
    seen = {}

    class _R:
        returncode = 0
        stdout = "ok"
        stderr = ""

    def fake_run(cmd, **k):
        seen["cmd"] = cmd
        return _R()

    monkeypatch.setattr(ua.subprocess, "run", fake_run)
    ok, _ = ua.run_pip("dev")
    assert ok
    assert seen["cmd"][-1] == "doclens"
    assert "--pre" in seen["cmd"]
    assert "planify" not in seen["cmd"] and "treesearchlib" not in seen["cmd"]
    ua.run_pip("stable")
    assert "--pre" not in seen["cmd"]


def test_agent_main_refuses_when_lock_held(tmp_path: Path):
    held = acquire_lock(lock_path(tmp_path))
    assert held is not None
    try:
        rc = ua.main(["--target", "1.2.127", "--channel", "stable", "--pid", "1",
                      "--port", "7860", "--global-dir", str(tmp_path)])
    finally:
        held.close()
    assert rc == 2
    st = json.loads((tmp_path / "update_state.json").read_text(encoding="utf-8"))
    assert st["status"] == "failed" and "in progress" in st["message"]


# ---------------------------------------------------------------------------
# Linux 分流（ADR-0139 §7）：pip 目标按安装位置判定 / 不可写不试 sudo /
# relaunch 策略按运行环境 / 重启命令保留原始 argv
# ---------------------------------------------------------------------------

def test_pip_target_user_site_when_installed_there(monkeypatch, tmp_path):
    """装在用户 site（pip install --user）→ 加 --user；否则不加（venv/系统原处）。"""
    import types

    user_site = str(tmp_path / ".local" / "lib" / "python3.12" / "site-packages")
    fake_sysconfig = types.SimpleNamespace(get_path=lambda *a, **k: user_site)
    fake_dist = types.SimpleNamespace(locate_file=lambda p: user_site)

    class _MD:
        @staticmethod
        def distribution(name):
            return fake_dist

    monkeypatch.setitem(__import__("sys").modules, "importlib.metadata", _MD)
    monkeypatch.setitem(__import__("sys").modules, "sysconfig", fake_sysconfig)
    assert ua.pip_target_flags() == ["--user"]

    fake_sysconfig.get_path = lambda *a, **k: str(tmp_path / "venv" / "site-packages")
    assert ua.pip_target_flags() == []


def test_run_pip_refuses_when_not_writable_without_sudo(monkeypatch):
    """安装位置不可写 → 直接失败 + 平台化提示，绝不加 sudo 试（半升级更糟）。"""
    called = []
    monkeypatch.setattr(ua, "pip_writable", lambda: False)
    monkeypatch.setattr(ua.subprocess, "run", lambda cmd, **k: called.append(cmd))
    monkeypatch.setattr(ua.sys, "platform", "linux")
    ok, msg = ua.run_pip("stable")
    assert ok is False
    assert "sudo" in msg and "venv" in msg
    assert not called, "不可写时不得调用 pip"
    monkeypatch.setattr(ua.sys, "platform", "win32")
    _, msg = ua.run_pip("stable")
    assert "管理员" in msg


def test_run_pip_user_flag_replaces_no_user(monkeypatch):
    """Linux --user 安装：旧 --no-user 让它必然失败，新实现按位置加 --user。"""
    monkeypatch.setattr(ua, "pip_writable", lambda: True)
    monkeypatch.setattr(ua, "pip_target_flags", lambda: ["--user"])
    seen = {}

    class _R:
        returncode = 0
        stdout = ""
        stderr = ""

    monkeypatch.setattr(ua.subprocess, "run", lambda cmd, **k: seen.update(cmd=cmd) or _R())
    ua.run_pip("stable")
    assert "--user" in seen["cmd"]
    assert "--no-user" not in seen["cmd"]


def test_run_pip_pins_target_and_verifies_installed_version(monkeypatch):
    """dev35 真机：pip exit=0 但什么都没装（simple 索引未同步）。现在钉死
    doclens==<target> 且装完比对版本；索引未就绪时重试，不等则 failed。"""
    monkeypatch.setattr(ua, "pip_writable", lambda: True)
    monkeypatch.setattr(ua, "pip_target_flags", lambda: [])
    seen: list[list[str]] = []
    versions = iter(["1.2.126.dev34", "1.2.126.dev34", "1.2.126.dev35"])
    monkeypatch.setattr(ua, "_installed_version_now", lambda: next(versions))

    class _R:
        returncode = 0
        stdout = "Requirement already satisfied"
        stderr = ""

    monkeypatch.setattr(ua.subprocess, "run", lambda cmd, **k: seen.append(cmd) or _R())
    monkeypatch.setattr(ua.time, "sleep", lambda s: None)
    ok, msg = ua.run_pip("dev", "1.2.126.dev35", retries=3, retry_wait=0)
    assert ok is True, "第三次索引同步后装上即成功"
    assert len(seen) == 3, "版本不符必须重试而不是 exit=0 就宣布成功"
    assert all(c[-1] == "doclens==1.2.126.dev35" for c in seen), "目标必须钉死版本"
    assert all("--no-cache-dir" in c for c in seen), "必须绕开 pip HTTP 缓存（本地缓存层）"


def test_run_pip_fails_when_version_never_matches(monkeypatch):
    monkeypatch.setattr(ua, "pip_writable", lambda: True)
    monkeypatch.setattr(ua, "pip_target_flags", lambda: [])
    monkeypatch.setattr(ua, "_installed_version_now", lambda: "1.2.126.dev34")

    class _R:
        returncode = 0
        stdout = ""
        stderr = ""

    monkeypatch.setattr(ua.subprocess, "run", lambda cmd, **k: _R())
    monkeypatch.setattr(ua.time, "sleep", lambda s: None)
    ok, msg = ua.run_pip("dev", "1.2.126.dev35", retries=2, retry_wait=0)
    assert ok is False and "索引" in msg


def test_run_pip_pip_error_no_retry(monkeypatch):
    """真失败（依赖冲突等）不重试——只有「目标版本不在索引里」才重试。"""
    monkeypatch.setattr(ua, "pip_writable", lambda: True)
    monkeypatch.setattr(ua, "pip_target_flags", lambda: [])
    calls = []

    class _R:
        returncode = 1
        stdout = ""
        stderr = "ResolutionImpossible: dependency conflict"

    monkeypatch.setattr(ua.subprocess, "run", lambda cmd, **k: calls.append(cmd) or _R())
    ok, msg = ua.run_pip("dev", "1.2.126.dev35", retries=3, retry_wait=0)
    assert ok is False and len(calls) == 1 and "conflict" in msg


def test_index_not_synced_classifier():
    assert ua._index_not_synced("ERROR: No matching distribution found for doclens==1.2.126.dev39", "1.2.126.dev39")
    assert ua._index_not_synced("Could not find a version that satisfies the requirement doclens==1.2.126.dev39", "1.2.126.dev39")
    # 报的是别的版本（不是目标）→ 不是「目标未同步」，不重试
    assert not ua._index_not_synced("No matching distribution found for other==1.0", "1.2.126.dev39")
    assert not ua._index_not_synced("PermissionError", "1.2.126.dev39")
    assert not ua._index_not_synced("", "1.2.126.dev39")
    assert not ua._index_not_synced("No matching distribution found for doclens==1.2.126.dev39", "")


def test_run_pip_retries_when_target_not_in_index(monkeypatch):
    """dev39 真机：pip exit=1 + No matching distribution found for doclens==target
    = simple 索引未同步，**必须重试**——原来被当成真失败，直接 failed + relaunch 旧版本。"""
    monkeypatch.setattr(ua, "pip_writable", lambda: True)
    monkeypatch.setattr(ua, "pip_target_flags", lambda: [])
    monkeypatch.setattr(ua.time, "sleep", lambda s: None)
    calls = []

    class _R:
        def __init__(self, i):
            self.returncode = 1 if i < 2 else 0
            self.stdout = ""
            self.stderr = ("ERROR: No matching distribution found for doclens==1.2.126.dev39"
                           if i < 2 else "")

    def fake_run(cmd, **k):
        calls.append(cmd)
        return _R(len(calls) - 1)

    monkeypatch.setattr(ua.subprocess, "run", fake_run)
    monkeypatch.setattr(ua, "_installed_version_now", lambda: "1.2.126.dev39")
    ok, _ = ua.run_pip("dev", "1.2.126.dev39", retries=3, retry_wait=0)
    assert ok is True and len(calls) == 3, "前两次索引未同步应重试，第三次装上即成功"


def test_discover_finds_distlib_launcher_gui(monkeypatch):
    """dev35 真机：发行版 GUI 的 cmdline 是 `python.exe ...Scripts\\doclens`（无 .exe），
    旧 marker 匹配不上 → 发起实例没被发现、没 prepare、没重启。"""
    import sys
    me = r"C:\Python313\python.exe"
    monkeypatch.setattr(sys, "executable", me)
    procs = [{"pid": 101, "ppid": 1, "name": "python.exe", "exe": me,
              "cmdline": [me, r"C:\Python313\Scripts\doclens"]}]
    # 没有 --port：端口靠 psutil 连接表（此处不测）

    class _FakePsutil:
        NoSuchProcess = type("NoSuchProcess", (Exception,), {})
        AccessDenied = type("AccessDenied", (Exception,), {})

        @staticmethod
        def process_iter(attrs=None):
            for p in procs:
                yield type("P", (), {"info": p, "pid": p["pid"]})()

    monkeypatch.setitem(sys.modules, "psutil", _FakePsutil)
    out = discover_instances()
    assert [i["kind"] for i in out] == ["gui"]
    assert out[0]["argv"] == procs[0]["cmdline"], "argv 要带回（relaunch / 取 --port 用）"


def test_launch_cmd_always_safe_path_for_m_module(monkeypatch):
    """2026-12-26 真机：python -m doclens 在仓库根启动时 cwd 进 sys.path[0]，
    import doclens 命中源码树 → is_installed_mode() 判 False → 数据目录变 .cortex
    （发行版升级后变成开发版）。-m 形态必须带 -P（safe_path，Python 3.11+）。"""
    import sys
    c = ua.launch_cmd_for({"argv": [], "port": 8001, "workdir": "D:/kb"})
    assert c[:4] == [sys.executable, "-P", "-m", "doclens"]
    c = ua.launch_cmd_for({"argv": [sys.executable, "-m", "doclens", "gui", "--port", "8000"],
                            "port": 8000, "workdir": ""})
    assert c[1] == "-P"
    # 幂等：已有 -P 不重复
    assert ua._ensure_safe_path([sys.executable, "-P", "-m", "doclens"]).count("-P") == 1
    # 非 -m（启动器路径）不动
    assert "-P" not in ua._ensure_safe_path([sys.executable, r"C:\Scripts\doclens.exe", "gui"])


def test_launch_cmd_discards_argv_without_gui(monkeypatch):
    """dev35 真机：argv 只有启动器一项，归一后成裸 `python -m doclens`（无子命令 →
    WinError 87）。没有 gui 的 argv 不可信，按 port/workdir 重组。"""
    import sys
    out = ua.launch_cmd_for({"argv": [r"C:\x\Scripts\doclens"], "port": 8000, "workdir": "D:/kb"})
    assert out == [sys.executable, "-P", "-m", "doclens", "gui", "--port", "8000", "-C", "D:/kb"]
    # 含 gui 的完整 argv 原样保留
    out = ua.launch_cmd_for({"argv": [sys.executable, "-P", "-m", "doclens", "gui", "--host", "0.0.0.0"]})
    assert out == [sys.executable, "-P", "-m", "doclens", "gui", "--host", "0.0.0.0"]


def test_port_from_argv():
    assert ua._port_from_argv(["py", "-m", "doclens", "gui", "--port", "7861", "-C", "x"]) == 7861
    assert ua._port_from_argv(["py", "--port=8000"]) == 8000
    assert ua._port_from_argv(["py", "gui"]) is None
    assert ua._port_from_argv(None) is None


def test_workdir_from_argv():
    assert ua._workdir_from_argv(["py", "-C", "D:/a"]) == "D:/a"
    assert ua._workdir_from_argv(["py", "--workdir", "D:/b"]) == "D:/b"
    assert ua._workdir_from_argv(["py", "--workdir=D:/c"]) == "D:/c"
    assert ua._workdir_from_argv(["py", "gui"]) == ""
    assert ua._workdir_from_argv(None) == ""


def test_graceful_stop_no_prepare_falls_back_to_cwd_then_argv(monkeypatch):
    """2026-12-25 真机：8001 实例没应答 prepare → workdir 被塞成空串 → 重启落到更新器的
    cwd ~/.doclens。没应答时 workdir 必须兜底：进程 cwd → cmdline -C → 空。"""
    import os
    import sys

    class _NoSuch(Exception):
        pass

    class _P:
        def __init__(self, cwd="D:/from-cwd"):
            self._cwd = cwd

        def cwd(self):
            if self._cwd is None:
                raise _NoSuch()
            return self._cwd

        def is_running(self):
            return False

    class _FakePsutil:
        NoSuchProcess = _NoSuch
        AccessDenied = type("AccessDenied", (Exception,), {})
        Error = Exception
        CONN_LISTEN = "LISTEN"
        cwd_override: str | None = "D:/from-cwd"

        @staticmethod
        def Process(pid):
            return _P(_FakePsutil.cwd_override)

        @staticmethod
        def pid_exists(pid):
            return False

        @staticmethod
        def wait_procs(procs, timeout=None):
            return ([], [])

    monkeypatch.setitem(sys.modules, "psutil", _FakePsutil)
    monkeypatch.setattr(ua, "_probe_prepare", lambda port, token: None)
    monkeypatch.setattr(ua.time, "sleep", lambda s: None)
    me, parent = os.getpid(), os.getppid()
    insts = [
        {"pid": 101, "kind": "gui", "argv": ["py", "-m", "doclens", "gui", "--port", "8001"]},
        {"pid": 102, "kind": "gui", "argv": ["py", "-m", "doclens", "gui", "--port", "8002", "-C", "D:/from-argv"]},
    ]
    out = ua.graceful_stop(insts, token="t", known={101: 8001, 102: 8002})
    by = {c["pid"]: c["workdir"] for c in out}
    assert by[101] == "D:/from-cwd", "优先进程 cwd"
    assert by[102] == "D:/from-cwd", "cwd 可用时优先于 argv"
    # cwd 拿不到 → argv 的 -C
    _FakePsutil.cwd_override = None
    out = ua.graceful_stop(insts, token="t", known={102: 8002})
    assert {c["pid"]: c["workdir"] for c in out}[102] == "D:/from-argv"
    assert me not in {c["pid"] for c in out} and parent not in {c["pid"] for c in out}


def test_launch_cmd_never_passes_empty_workdir():
    """空 workdir → 不传 -C（读 CORTEX_WORKDIR 配置），绝不能传空串。"""
    import sys
    cmd = ua.launch_cmd_for({"argv": [], "port": 8001, "workdir": ""})
    assert "-C" not in cmd
    assert cmd == [sys.executable, "-P", "-m", "doclens", "gui", "--port", "8001"]


def test_launch_cmd_overrides_mismatched_argv_workdir():
    """自报 workdir 是运行时真实 search_path；argv 里的 -C 不一致时以自报为准。"""
    import sys
    base = [sys.executable, "-P", "-m", "doclens", "gui", "--port", "8001"]
    cmd = ua.launch_cmd_for({"argv": base + ["-C", "D:/wrong"], "port": 8001, "workdir": "D:/right"})
    assert cmd == base + ["-C", "D:/right"]
    cmd = ua.launch_cmd_for({"argv": base + ["--workdir=D:/wrong"], "port": 8001, "workdir": "D:/right"})
    assert cmd == base + ["-C", "D:/right"], "--port 不能被误删"
    cmd = ua.launch_cmd_for({"argv": base + ["-C", "D:/right"], "port": 8001, "workdir": "D:/right"})
    assert cmd == base + ["-C", "D:/right"], "一致时原样保留"
    # 自报为空 → 保留 argv 的 -C
    cmd = ua.launch_cmd_for({"argv": base + ["-C", "D:/argv"], "port": 8001, "workdir": ""})
    assert cmd == base + ["-C", "D:/argv"]


def test_relaunch_sets_cwd_to_workdir(monkeypatch, tmp_path):
    """子进程 cwd = 实例工作目录，不继承更新器的 ~/.doclens。"""
    import subprocess
    import sys
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ua, "relaunch_plan", lambda: "self")
    seen = {}
    monkeypatch.setattr(ua.subprocess, "Popen", lambda cmd, **kw: seen.update(kw=kw, cmd=cmd))
    wd = tmp_path / "kb"
    wd.mkdir()
    ua.relaunch([{"pid": 1, "port": 8001, "workdir": str(wd), "argv": []}])
    assert seen["kw"]["cwd"] == str(wd)
    assert seen["cmd"][-2:] == ["-C", str(wd)]
    # workdir 不存在 → 不传 cwd（避免 Popen 直接报错），-C 仍带上让 doclens 自己处理
    ua.relaunch([{"pid": 1, "port": 8002, "workdir": "Z:/nope", "argv": []}])
    assert "cwd" not in seen["kw"]
    assert "stdin" not in seen["kw"]
    assert seen["kw"]["creationflags"] & subprocess.CREATE_NEW_CONSOLE


@pytest.mark.parametrize("env,exists,plan", [
    ({}, lambda p: False, "self"),
    ({"INVOCATION_ID": "abc"}, lambda p: p == "/run/systemd/system", "supervisor"),
    ({}, lambda p: p == "/.dockerenv", "container"),
    ({"KUBERNETES_SERVICE_HOST": "10.0.0.1"}, lambda p: False, "container"),
])
def test_relaunch_plan_by_environment(monkeypatch, env, exists, plan):
    for k in ("INVOCATION_ID", "KUBERNETES_SERVICE_HOST"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(ua.os.path, "exists", exists)
    assert ua.relaunch_plan() == plan


def test_relaunch_skipped_under_supervisor_or_container(monkeypatch):
    """systemd / 容器：不自拉起（否则双实例），只返回 plan。"""
    monkeypatch.setattr(ua, "relaunch_plan", lambda: "supervisor")
    popped = []
    monkeypatch.setattr(ua.subprocess, "Popen", lambda *a, **k: popped.append(a))
    assert ua.relaunch([{"pid": 1, "port": 7860, "workdir": "", "argv": []}]) == "supervisor"
    assert not popped


def test_relaunch_windows_new_console_not_detached(monkeypatch):
    """Windows relaunch 用 CREATE_NEW_CONSOLE（有窗口、可 Ctrl+C），**不得**叠 DETACHED
    ——两者互斥，叠加即 WinError 87（dev35）；只 DETACHED 则是无窗口孤儿（dev37）。"""
    import subprocess
    import sys
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ua, "relaunch_plan", lambda: "self")
    seen = {}

    def fake_popen(cmd, **kw):
        seen["cmd"] = cmd
        seen["kw"] = kw

    monkeypatch.setattr(ua.subprocess, "Popen", fake_popen)
    ua.relaunch([{"pid": 1, "port": 8000, "workdir": "D:/kb", "argv": []}])
    flags = seen["kw"]["creationflags"]
    assert flags & subprocess.CREATE_NEW_CONSOLE, "必须有新控制台（否则升级后窗口消失）"
    assert not flags & subprocess.DETACHED_PROCESS, "DETACHED 与 NEW_CONSOLE 互斥"
    assert "stdin" not in seen["kw"] and "stdout" not in seen["kw"], (
        "传 stdin=DEVNULL 会把 stdout/stderr 一并绑成父进程的句柄（重定向到 update.log），"
        "导致新窗口是黑窗——dev41 真机探针实证"
    )
    assert "gui" in seen["cmd"]


def test_relaunch_posix_new_session(monkeypatch):
    import sys
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(ua, "relaunch_plan", lambda: "self")
    seen = {}
    monkeypatch.setattr(ua.subprocess, "Popen", lambda cmd, **kw: seen.update(kw=kw))
    ua.relaunch([{"pid": 1, "port": 8000, "workdir": "", "argv": []}])
    assert seen["kw"]["start_new_session"] is True
    assert "creationflags" not in seen["kw"]


@pytest.mark.parametrize("argv,expected", [
    # python -m doclens gui ... → 首项归一到 sys.executable，其余原样（含 --host）
    (["C:\\py\\python.exe", "-m", "doclens", "gui", "--port", "8000", "--host", "0.0.0.0", "-C", "/kb"],
     ["{py}", "-P", "-m", "doclens", "gui", "--port", "8000", "--host", "0.0.0.0", "-C", "/kb"]),
    # doclens.exe 启动器 → 补 -m doclens
    (["C:\\Scripts\\doclens.exe", "gui", "--port", "8000"],
     ["{py}", "-P", "-m", "doclens", "gui", "--port", "8000"]),
    # __main__.py 路径 → 补 -m doclens
    (["/srv/doclens/__main__.py", "gui", "--port", "8000"],
     ["{py}", "-P", "-m", "doclens", "gui", "--port", "8000"]),
    # python3 名 → 原样
    (["/usr/bin/python3", "-m", "doclens", "gui"], ["{py}", "-P", "-m", "doclens", "gui"]),
])
def test_launch_cmd_preserves_original_argv(argv, expected):
    import sys
    out = ua.launch_cmd_for({"argv": argv})
    assert out == [sys.executable if e == "{py}" else e for e in expected]


def test_launch_cmd_fallback_without_argv():
    import sys
    out = ua.launch_cmd_for({"port": 7861, "workdir": "D:/kb"})
    assert out == [sys.executable, "-P", "-m", "doclens", "gui", "--port", "7861", "-C", "D:/kb"]


def test_docker_disables_update_entry(monkeypatch):
    """容器内整个入口 404（重建镜像才是正解）。"""
    _force_installed(monkeypatch)
    monkeypatch.setattr(ua.os.path, "exists", lambda p: p == "/.dockerenv")
    with pytest.raises(CortexAPIError) as ei:
        asyncio.run(update_api.check_update())
    assert ei.value.status == 404
    assert "容器" in ei.value.detail


# ---------------------------------------------------------------------------
# 经 FastAPI 序列化层的回归（dev31 真机 500 的根因：直接 asyncio.run 调函数
# 绕过了 response 校验，dataclass 返回值没被抓到）
# ---------------------------------------------------------------------------

def _router_client():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    register_error_handlers(app)
    app.include_router(update_api.router, prefix="/api")
    return TestClient(app, raise_server_exceptions=False)


def test_check_endpoint_passes_fastapi_response_validation(monkeypatch):
    """/update/check 返回必须是 dict——dataclass 会被 ResponseValidationError 拒成 500。"""
    _force_installed(monkeypatch)
    monkeypatch.setattr(
        updater, "check_latest",
        lambda v, **k: updater.UpdateCheck(current="1.2.126.dev31", latest="1.2.126.dev31",
                                           channel="dev", has_update=False),
    )
    r = _router_client().get("/api/update/check")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body == {"current": "1.2.126.dev31", "latest": "1.2.126.dev31",
                    "channel": "dev", "has_update": False, "error": None}


def test_check_endpoint_network_error_is_200_with_error_field(monkeypatch):
    _force_installed(monkeypatch)
    monkeypatch.setattr(
        updater, "check_latest",
        lambda v, **k: updater.UpdateCheck(current="1.2.125", latest=None, channel="stable",
                                           has_update=False, error="timeout"),
    )
    r = _router_client().get("/api/update/check")
    assert r.status_code == 200
    assert r.json()["error"] == "timeout"


def test_check_endpoint_404_in_dev_mode(monkeypatch):
    """开发态经 HTTP 层也是 404（不是 500）。"""
    from doclens.web_v2 import app as app_mod
    monkeypatch.setattr(app_mod, "_DEV_MODE", True)
    r = _router_client().get("/api/update/check")
    assert r.status_code == 404
    assert r.json()["code"] == "UPDATE_NOT_AVAILABLE"


def test_result_endpoint_none_and_pending(monkeypatch, tmp_path):
    _force_installed(monkeypatch)
    monkeypatch.setattr(updater, "state_dir", lambda: tmp_path)
    r = _router_client().get("/api/update/result")
    assert r.status_code == 200 and r.json() == {"status": "none"}
    updater.write_state(updater.UpdateState(status="pending", target="1.2.127",
                                            started_at=time.time(), token="t"))
    body = _router_client().get("/api/update/result").json()
    assert body["status"] == "pending" and body["target"] == "1.2.127"
    # token 不该外泄给前端对账接口
    assert "token" not in body or body["token"] == ""


def test_stale_pending_clears_orphan_lock(monkeypatch, tmp_path):
    """agent 中途死（dev33 事故）：状态停 pending 超 15 分钟 → stale 且清残留锁。"""
    _force_installed(monkeypatch)
    monkeypatch.setattr(updater, "state_dir", lambda: tmp_path)
    updater.write_state(updater.UpdateState(status="pending", target="1.2.127",
                                            started_at=time.time() - 16 * 60, token="t"))
    lp = lock_path(tmp_path)
    lp.parent.mkdir(parents=True, exist_ok=True)
    lp.touch()
    body = _router_client().get("/api/update/result").json()
    assert body["status"] == "stale"
    assert not lp.exists(), "stale 对账必须清掉残留锁，否则下次 apply 被挡 30 分钟"


def test_apply_blocks_only_on_fresh_pending(monkeypatch, tmp_path):
    """锁存在：状态 fresh pending → 409；状态 stale/none（agent 已死）→ 清锁放行。"""
    _force_installed(monkeypatch)
    monkeypatch.setattr(updater, "state_dir", lambda: tmp_path)
    monkeypatch.setattr(updater, "_installed_version", lambda: "1.2.125")
    monkeypatch.setattr(
        updater, "check_latest",
        lambda v, **k: updater.UpdateCheck(current="1.2.125", latest="1.2.127", channel="stable",
                                           has_update=True),
    )
    spawned = []
    monkeypatch.setattr(updater, "spawn_agent", lambda **k: spawned.append(k) or {"ok": True, "target": "1.2.127"})
    lp = lock_path(tmp_path)
    lp.parent.mkdir(parents=True, exist_ok=True)
    lp.touch()

    # fresh pending → 409
    updater.write_state(updater.UpdateState(status="pending", started_at=time.time()))
    with pytest.raises(CortexAPIError) as ei:
        asyncio.run(update_api.apply_update(_FakeRequest(), update_api.UpdateApplyRequest(target="1.2.127")))
    assert ei.value.status == 409 and ei.value.code == "UPDATE_IN_PROGRESS"
    assert not spawned

    # stale pending → 清锁放行
    updater.write_state(updater.UpdateState(status="pending", started_at=time.time() - 16 * 60))
    asyncio.run(update_api.apply_update(_FakeRequest(), update_api.UpdateApplyRequest(target="1.2.127")))
    assert spawned and not lp.exists()
