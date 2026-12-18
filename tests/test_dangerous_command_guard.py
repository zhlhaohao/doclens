"""shell 危险命令过滤契约（2026-12-18 会话库审计后补强）。

背景：旧规则只有 ``"rm -rf /"`` 子串 + 五个整词，``rm -rf ~`` / ``$HOME`` /
``.git`` / 盘符根全部放行；``"> /dev/"`` 子串又把 ``2>/dev/null`` 误拦
（会话库里 11 条 ``rm -rf … 2>/dev/null`` 被拦后 agent 去掉重定向重发）。

契约：
- 三类规则：整词破坏性命令 / 写设备节点（``2>/dev/null`` 不算）/ rm 目标禁区；
- rm 禁区 = 根 / 盘符根 / 家目录 / 用户目录 / 系统顶层目录 / ``.git`` /
  ``.doclens`` / ``.cortex`` / 家目录下一级隐藏目录；
- 引号内含空白的字面量不算在执行 rm；引号内无空白的只去引号（目标带引号要能看到）；
- 不做变量展开：``rm -rf "$T/x"`` 放行，由写门禁按真实路径把关；
- ``git rm`` / ``npm rm`` / ``docker rm`` 不在内。
- 与 ``run_bash`` / ``BackgroundManager.run`` 的联动：拦截返回统一文案。
"""
import pytest

from planify.tools.basic import is_dangerous_command, register_protected_rm_paths, run_bash


@pytest.mark.parametrize(
    "command",
    [
        # 根 / 盘符根
        "rm -rf /",
        "rm -rf //",
        "rm -rf C:/",
        "rm -rf 'C:\\'",
        "rm -f /",
        # 家目录
        "rm -rf ~",
        "rm -rf ~/",
        "rm -rf $HOME",
        "rm -rf ${HOME}/",
        "rm -rf %USERPROFILE%",
        # 家目录下一级隐藏目录 / 宿主数据目录 / .git
        "rm -rf ~/.cortex",
        "rm -rf ~/.doclens/",
        "rm -rf ~/.ssh",
        "rm -rf .git",
        "rm -rf ./.git/",
        # 用户目录 / 系统顶层
        "rm -rf /c/Users/lianghao",
        "rm -rf /c",
        "rm -rf /Users",
        "rm -rf /etc",
        # 相对路径一路向上
        "rm -rf ../..",
        "rm -rf ../../",
        # 混在复合命令里
        "cd x && rm -rf ~",
        "for f in a; do rm -rf $HOME; done",
        "rm -f /c/Users/lianghao/x.txt && rm -rf /c/Users",
        "ls; rm -rf /",
        # 写设备节点
        "echo x > /dev/sda",
        "dd if=/dev/zero of=/dev/sda",
        # 整词破坏性命令
        "sudo ls",
        "shutdown now",
        "reboot",
    ],
)
def test_blocked(command):
    assert is_dangerous_command(command)


@pytest.mark.parametrize(
    "command",
    [
        # 正常清理
        "rm -rf build",
        "rm -rf ./node_modules",
        "rm -rf downloads",
        "rm -f a.txt",
        "rm -rf test_work_dir/x 2>/dev/null",
        "rm -f a.txt 2>/dev/null",
        "rm -rf \"$T/shots/$label\"",
        "rm -rf \"$B/$emp\"/20261208-* 2>/dev/null",
        # 全局技能子路径（整体删 ~/.cortex 才拦）
        "rm -rf ~/.cortex/skills/employee-orchestrator",
        "rm -rf ~/.cortex/skills/x && cp -r a ~/.cortex/skills/x",
        # workdir 内深路径
        "rm -rf /c/Users/lianghao/github/1125-1/.doclens/tmp/abc",
        "rm -f .doclens/tmp/x/patch.py && git status",
        # 其他工具的 rm
        "git rm -r -q doclens/employees",
        "npm rm pkg",
        "docker rm c",
        # 字符串里的 rm 不是执行
        'echo "rm -rf /"',
        "grep 'rm -rf' file",
        'python -c "import shutil; shutil.rmtree(p)"',
        "cat f | grep -c rm",
        "echo rm",
        # heredoc 正文是数据不是命令
        "git commit -F - <<'EOF'\nfix: 守卫拦 rm -rf ~ 和 $HOME\nEOF",
        "python - <<'PY'\nimport re\nprint('rm -rf /')\nPY",
        "cat <<EOF > note.txt\nrm -rf /\nEOF",
        # 常见误伤源
        "cmd 2>/dev/null",
        "cmd > /dev/null",
        "date +%Y-%m-%dd",
    ],
)
def test_allowed(command):
    assert not is_dangerous_command(command)


def test_heredoc_followed_by_real_rm_still_blocked():
    assert is_dangerous_command("cat <<'EOF' > n\nhello\nEOF\nrm -rf /")
    assert is_dangerous_command("python - <<'PY'\nprint(1)\nPY\ncd x && rm -rf $HOME")


def test_run_bash_blocked_message(tmp_path):
    assert run_bash("rm -rf ~", tmp_path) == "Error: Dangerous command blocked"


def test_run_bash_allowed_executes(tmp_path):
    (tmp_path / "junk.txt").write_text("x")
    out = run_bash("rm -f junk.txt && ls", tmp_path)
    assert "Dangerous" not in out and "junk.txt" not in out


class TestProtectedPathsInjection:
    """宿主数据目录由宿主注册，框架不硬编码（模块边界规则 5）。"""

    def test_unregistered_host_dir_not_protected(self):
        # 未注册时框架只认 .git 等中性禁区——宿主目录名不在内
        assert not is_dangerous_command("rm -rf .some-host-data")

    def test_registered_host_dir_blocked(self):
        register_protected_rm_paths(".some-host-data")
        try:
            assert is_dangerous_command("rm -rf .some-host-data")
            assert is_dangerous_command("rm -rf ./.some-host-data/")
            assert is_dangerous_command("rm -rf ~/.some-host-data")
            assert is_dangerous_command("rm -rf $HOME/.some-host-data")
            # 子路径放行
            assert not is_dangerous_command("rm -rf .some-host-data/tmp/x")
            assert not is_dangerous_command("rm -rf ~/.some-host-data/skills/y")
        finally:
            import planify.tools.basic as b
            b._protected_rm_paths = (".git",)
