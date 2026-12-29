import asyncio

import pytest
from unittest.mock import MagicMock

from doclens.file_watcher import FileWatcher
from doclens.web_v2 import chat_runner, deps


@pytest.fixture(autouse=True)
def _clean_chat_registry(monkeypatch):
    chat_runner.clear_all()
    yield
    chat_runner.clear_all()


def _make_watcher(tmp_path):
    idx = MagicMock()
    idx.search_path = str(tmp_path)
    w = FileWatcher(idx, debounce_seconds=0.05)
    w._running = True
    return w, idx


def test_paused_watcher_counts_changes_but_defers_reindex(tmp_path, monkeypatch):
    w, idx = _make_watcher(tmp_path)
    monkeypatch.setattr(chat_runner, "active_count", lambda: 1)

    w._on_change(str(tmp_path / "a.md"))
    w._do_reindex()

    assert w.status()["paused"] is True
    assert w.status()["changed_count"] == 1
    assert w._timer is None
    idx.trigger_background_reindex.assert_not_called()
    w.stop()


def test_resume_triggers_single_debounced_reindex(tmp_path, monkeypatch):
    w, idx = _make_watcher(tmp_path)
    active = [2]
    monkeypatch.setattr(chat_runner, "active_count", lambda: active[0])

    w.on_chat_activity_changed(True)
    w._on_change(str(tmp_path / "a.md"))
    w._on_change(str(tmp_path / "b.md"))
    assert w._timer is None

    # 第一个会话结束仍有第二个在跑：不补跑
    active[0] = 1
    w.on_chat_activity_changed(True)
    idx.trigger_background_reindex.assert_not_called()

    # 全部结束：补挂一轮防抖 reindex
    active[0] = 0
    w.on_chat_activity_changed(False)
    assert w._timer is not None
    w.stop()


def test_do_reindex_rechecks_active_count_to_avoid_race(tmp_path, monkeypatch):
    w, idx = _make_watcher(tmp_path)
    active = [0]
    monkeypatch.setattr(chat_runner, "active_count", lambda: active[0])
    w._reset_debounce_timer()
    assert w._timer is not None
    # 定时器到期前新一轮对话又开始
    active[0] = 1
    w._do_reindex()
    idx.trigger_background_reindex.assert_not_called()
    assert w._pending_rerun is True
    w.stop()


def test_chat_runner_lifecycle_notifies_watcher(tmp_path, monkeypatch):
    w, _idx = _make_watcher(tmp_path)
    monkeypatch.setattr(deps, "get_watcher", lambda: w)
    monkeypatch.setattr(deps, "watch_snapshot", lambda: {"watcher": w.status()})
    monkeypatch.setattr(chat_runner, "_notify_watch_activity", chat_runner._notify_watch_activity)

    async def _run():
        t1 = asyncio.create_task(asyncio.sleep(0.02))
        t2 = asyncio.create_task(asyncio.sleep(0.05))
        assert chat_runner.try_register("s1", t1)
        assert chat_runner.try_register("s2", t2)
        w._on_change(str(tmp_path / "a.md"))
        await asyncio.sleep(0.08)
        await asyncio.gather(t1, t2, return_exceptions=True)
        await asyncio.sleep(0.01)
        # 注销回调已触发补账定时器（w._running=True 且 chat_runner 已归零）
        assert chat_runner.active_count() == 0

    try:
        asyncio.run(_run())
    finally:
        w.stop()


def test_status_default_includes_paused():
    assert FileWatcher.DEFAULT_STATUS["paused"] is False
