"""运行中 GUI 实例注册表（ADR-0069）。

覆盖：登记/注销幂等、按工作目录匹配、多实例并存、按 pid 覆盖旧条目。
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from doclens import runtime_info as ri


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(ri, "_path", lambda: Path(tmp_path) / "runtime_instances.json")
    yield


def test_register_and_list():
    ri.register_instance(7860, "127.0.0.1", "C:/kb")
    items = ri.list_instances()
    assert len(items) == 1
    assert items[0]["port"] == 7860
    assert items[0]["pid"] == os.getpid()


def test_register_same_pid_overwrites():
    """同 pid 重复登记 → 覆盖而非堆叠（进程重启后旧条目不残留）。"""
    ri.register_instance(7860, "127.0.0.1", "C:/kb")
    ri.register_instance(7861, "127.0.0.1", "C:/kb")
    items = ri.list_instances()
    assert len(items) == 1
    assert items[0]["port"] == 7861


def test_unregister_removes_entry():
    ri.register_instance(7860, "127.0.0.1", "C:/kb")
    ri.unregister_instance(7860)
    assert ri.list_instances() == []


def _register_as(pid: int, port: int, workdir: str) -> None:
    """以指定 pid 登记（模拟多个 GUI 实例并存）。"""
    real_getpid = os.getpid
    try:
        os.getpid = lambda: pid  # type: ignore[assignment]
        ri.register_instance(port, "127.0.0.1", workdir)
    finally:
        os.getpid = real_getpid  # type: ignore[assignment]


def test_find_by_workdir_prefers_match():
    """按工作目录匹配到对应实例（多实例并存时的消歧）。"""
    _register_as(1001, 7860, "C:/kb-a")
    _register_as(1002, 7861, "C:/kb-b")
    assert ri.find_instance("C:/kb-a")["port"] == 7860
    assert ri.find_instance("C:/kb-b")["port"] == 7861


def test_find_falls_back_to_newest():
    """工作目录不匹配时退到最新登记的实例（单实例机器上总是对的）。"""
    _register_as(1001, 7860, "C:/kb-a")
    _register_as(1002, 7861, "C:/kb-b")
    assert ri.find_instance("C:/other")["port"] == 7861
    assert ri.find_instance(None)["port"] == 7861


def test_find_returns_none_when_empty():
    assert ri.find_instance("C:/kb") is None


def test_update_workdir_follows_hot_swap():
    """工作目录热切换后登记条目跟着更新（否则派活发到旧知识库）。"""
    ri.register_instance(7860, "127.0.0.1", "C:/kb-a")
    ri.update_workdir("C:/kb-b")
    assert ri.find_instance("C:/kb-b")["port"] == 7860
    assert ri.find_instance("C:/kb-a")["workdir"] != "C:/kb-a"
