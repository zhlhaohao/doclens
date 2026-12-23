# -*- coding: utf-8 -*-
"""git 子进程编码口径（AP-42）。

旧实现部分调用 `subprocess.run(text=True)` 不带 encoding：Windows 下按
locale（cp936）解码 git 输出的 UTF-8 路径 → `--show-toplevel` 乱码 →
normcase 比较失败 → 中文路径知识库被判「不是 git 根」，GitSync 整体停摆、
`/api/git/*` 一律 400。

本环境 Python 默认编码是 UTF-8，缺陷不会自然复现——测试用「模拟 locale 解码」
的假 subprocess 来固定契约。
"""
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from doclens import git_command


class _FakeRun:
    """模拟 Windows 默认解码：未指定 encoding 时按 gbk 解（必然乱码）。"""

    def __init__(self, stdout: str, returncode: int = 0):
        self.calls: list[dict] = []
        self._stdout = stdout
        self._rc = returncode

    def __call__(self, cmd, **kwargs):
        self.calls.append({"cmd": cmd, **kwargs})
        raw = self._stdout.encode("utf-8")
        enc = kwargs.get("encoding")
        text = raw.decode(enc or "gbk", errors=kwargs.get("errors") or "strict")
        return subprocess.CompletedProcess(
            cmd, self._rc, stdout=text if kwargs.get("text") or enc else raw,
            stderr="",
        )


class TestEncodingContract:
    def test_run_git_pins_utf8(self, monkeypatch):
        fake = _FakeRun("x")
        monkeypatch.setattr(git_command.subprocess, "run", fake)
        git_command.run_git("root", "status")
        assert fake.calls[0]["encoding"] == "utf-8"
        assert fake.calls[0]["errors"] == "replace"
        assert fake.calls[0]["text"] is True

    def test_is_git_root_survives_non_ascii_path(self, monkeypatch, tmp_path):
        """中文目录：解码正确才能 normcase 比对通过（旧实现在此判 False）。"""
        root = tmp_path / "中文知识库"
        root.mkdir()
        fake = _FakeRun(str(root))
        monkeypatch.setattr(git_command.subprocess, "run", fake)
        assert git_command.is_git_root(root) is True

    def test_is_git_root_false_for_subdir(self, monkeypatch, tmp_path):
        root = tmp_path / "kb"
        (root / "sub").mkdir(parents=True)
        monkeypatch.setattr(git_command.subprocess, "run", _FakeRun(str(root)))
        assert git_command.is_git_root(root) is True
        assert git_command.is_git_root(root / "sub") is False

    def test_is_git_root_false_when_git_missing(self, monkeypatch):
        def boom(*_a, **_k):
            raise FileNotFoundError("git")

        monkeypatch.setattr(git_command.subprocess, "run", boom)
        assert git_command.is_git_root("whatever") is False

    def test_run_git_returns_none_on_timeout(self, monkeypatch):
        def boom(*_a, **_k):
            raise subprocess.TimeoutExpired(cmd="git", timeout=1)

        monkeypatch.setattr(git_command.subprocess, "run", boom)
        assert git_command.run_git("root", "push") is None


class TestSingleSource:
    """两份实现（GitSync._git / api._run_git）必须共用同一原语与同一判据。"""

    def test_gitsync_delegates(self, monkeypatch):
        from doclens.git_sync import GitSync

        calls = []

        def fake_run_git(root, *args, timeout=30):
            calls.append((root, args, timeout))
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        monkeypatch.setattr("doclens.git_sync.run_git", fake_run_git)
        sync = GitSync.__new__(GitSync)
        sync._path = "D:/kb"
        sync._git("status")
        assert calls == [("D:/kb", ("status",), 30)]

    def test_git_sync_is_git_root_delegates(self, monkeypatch):
        from doclens.git_sync import GitSync

        seen = []
        monkeypatch.setattr(
            "doclens.git_sync.is_git_root", lambda p: seen.append(p) or True
        )
        sync = GitSync.__new__(GitSync)
        sync._path = "D:/kb"
        assert sync._is_git_root() is True
        assert seen == ["D:/kb"]

    def test_api_is_git_root_delegates(self, monkeypatch):
        from doclens.web_v2.api import git as git_api

        seen = []
        monkeypatch.setattr(git_api, "is_git_root", lambda p: seen.append(p) or True)
        assert git_api._is_git_root(Path("D:/kb")) is True
        assert len(seen) == 1

    def test_api_run_git_pins_encoding(self, monkeypatch):
        from doclens.web_v2.api import git as git_api

        fake = _FakeRun("ok")
        monkeypatch.setattr(git_command.subprocess, "run", fake)
        git_api._run_git("D:/kb", "status")
        assert fake.calls[0]["encoding"] == "utf-8"

    def test_parse_porcelain_batches_head_sizes(self, monkeypatch):
        """回归枪口（2026-12-23）：HEAD 大小一次 ls-tree 批量取，不逐文件 cat-file。

        旧实现对每条 modified/deleted 改动起一个 `git cat-file -s` 子进程
        （~20ms），2233 条改动让 /api/git/changes 跑 37s，前端探测超时把
        「改动」入口当非 git 根隐藏。
        """
        from doclens.web_v2.api import git as git_api

        porcelain = (
            "M  a.md\0"          # staged modified
            " M b.md\0"          # unstaged modified
            "D  c.md\0"          # staged deleted
            "?? new.md\0"        # untracked
        )
        ls_tree = (
            "100644 blob 9a1e 10\ta.md\0"
            "100644 blob 2c63 20\tb.md\0"
            "100644 blob caf6 30\tc.md\0"
            "120000 commit abcdefgh -\tlink\0"   # symlink：size 为 "-"，须跳过
        )

        def fake_run_git(root, *args, timeout=None):
            cmd = " ".join(args)
            if cmd.startswith("status"):
                return subprocess.CompletedProcess(cmd, 0, stdout=porcelain, stderr="")
            if cmd.startswith("ls-tree"):
                return subprocess.CompletedProcess(cmd, 0, stdout=ls_tree, stderr="")
            raise AssertionError(f"unexpected git call: {cmd}")

        monkeypatch.setattr(git_command, "run_git", fake_run_git)
        monkeypatch.setattr(git_api, "run_git", fake_run_git)
        monkeypatch.setattr(git_api.os.path, "getsize", lambda p: 99)

        changes = {c.path: c for c in git_api._parse_porcelain("D:/kb")}

        assert changes["a.md"].old_size == 10 and changes["a.md"].size == 99
        assert changes["b.md"].old_size == 20 and changes["b.md"].size == 99
        assert changes["c.md"].old_size == 30 and changes["c.md"].size == 0
        assert changes["new.md"].old_size is None and changes["new.md"].size == 99
        assert "link" not in changes

    def test_parse_porcelain_skips_ls_tree_when_only_untracked(self, monkeypatch):
        """全是 untracked 时不需要 HEAD 大小——不得起 ls-tree 子进程。"""
        from doclens.web_v2.api import git as git_api

        calls: list[str] = []

        def fake_run_git(root, *args, timeout=None):
            calls.append(args[0])
            return subprocess.CompletedProcess(" ".join(args), 0, stdout="?? new.md\0", stderr="")

        monkeypatch.setattr(git_command, "run_git", fake_run_git)
        monkeypatch.setattr(git_api, "run_git", fake_run_git)
        monkeypatch.setattr(git_api.os.path, "getsize", lambda p: 1)
        git_api._parse_porcelain("D:/kb")
        assert calls == ["status"]

    def test_no_bare_git_subprocess_left(self):
        """结构枪口：doclens 内不得再有裸 `subprocess.run(["git"` 调用。"""
        import re

        root = Path(git_command.__file__).parent
        offenders = []
        pattern = re.compile(r"subprocess\.run\(\s*\n?\s*\[\s*\"git\"")
        for py in root.rglob("*.py"):
            if "vendor_pdf2zh" in py.parts:
                continue
            text = py.read_text(encoding="utf-8", errors="replace")
            for i, line in enumerate(text.splitlines(), 1):
                if pattern.search(line):
                    offenders.append(f"{py.relative_to(root)}:{i}")
                elif "\"git\", \"-C\"" in line and "git_command" not in str(py):
                    offenders.append(f"{py.relative_to(root)}:{i}")
        assert offenders == [], f"仍有裸 git 子进程调用: {offenders}"
