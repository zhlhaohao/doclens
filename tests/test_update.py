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
import time
from pathlib import Path

import pytest

from doclens import updater
from doclens import update_agent as ua
from doclens.update_agent import acquire_lock, discover_instances, lock_path
from doclens.web_v2.api import update as update_api
from doclens.web_v2.api.errors import CortexAPIError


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


def test_discover_filters_by_interpreter_and_kind(monkeypatch):
    """同解释器 → gui/mcp；开发版 venv 解释器 → 排除；无关 python → 排除。"""
    import sys
    me = sys.executable
    fake_procs = [
        {"pid": 101, "ppid": 1, "name": "python.exe", "exe": me,
         "cmdline": [me, "-m", "doclens", "gui", "--port", "7860"]},
        {"pid": 102, "ppid": 101, "name": "python.exe", "exe": me,
         "cmdline": [me, "-m", "doclens.arxiv"]},
        {"pid": 103, "ppid": 1, "name": "python.exe", "exe": me,
         "cmdline": [me, "tmp/fig1.py"]},
        {"pid": 104, "ppid": 1, "name": "python.exe", "exe": r"C:\dev\.venv\Scripts\python.exe",
         "cmdline": ["x", "-m", "doclens", "gui"]},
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
    assert out == {101: "gui", 102: "mcp", 105: "launcher"}


def test_run_pip_command_only_doclens_with_pre_for_dev(monkeypatch):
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
