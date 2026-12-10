"""画图指引头部注入（planify/streaming/runner.py DIAGRAM_GUIDANCE）。

行为：默认变体注入（交互式对话）；minimal 变体不注（无人值守工作代理有
自己的出图规则）。指引本身：mermaid 图型白名单 + label 加引号约束 +
脚本出图走临时目录 + 相对路径引用。
"""

import asyncio
from pathlib import Path

from planify.streaming.runner import CONTEXT_MARKER, DIAGRAM_GUIDANCE


def _ctx(history: list) -> str:
    return next(
        str(m.get("content", "")) for m in history if CONTEXT_MARKER in str(m.get("content", ""))
    )


def test_default_variant_injects_diagram_guidance(tmp_path: Path):
    """借 test_minimal_base_prompt 的最小装配：无技能/无 AGENTS.md 也能跑通。"""
    import sys
    sys.path.insert(0, str(Path(__file__).parent))
    from test_minimal_base_prompt import _TextProvider, _agent  # noqa: F401

    sa = _agent(_TextProvider(), tmp_path)
    history: list = []
    asyncio.run(sa.run_stream(history, "hi", "sess-d1"))
    ctx = _ctx(history)
    assert "# Diagrams" in ctx
    assert "mermaid" in ctx and "matplotlib" in ctx


def test_minimal_variant_skips_diagram_guidance(tmp_path: Path):
    from test_minimal_base_prompt import _TextProvider, _agent  # noqa: F401

    sa = _agent(_TextProvider(), tmp_path, base_prompt="minimal")
    history: list = []
    asyncio.run(sa.run_stream(history, "hi", "sess-d2"))
    ctx = _ctx(history)
    assert "# Diagrams" not in ctx
    assert "# Temporary Files" in ctx  # 临时文件指引不受影响


def test_guidance_is_host_neutral():
    """框架代码中性化红线（CLAUDE.md 模块边界 5）：不得出现宿主名。"""
    low = DIAGRAM_GUIDANCE.lower()
    assert "doclens" not in low and "cortex" not in low


def test_guidance_pins_whitelist_and_quoting():
    """这些约束是前端 autoFix 的「防」层，改措辞不能把它们改丢。"""
    assert "flowchart" in DIAGRAM_GUIDANCE
    assert "sequenceDiagram" in DIAGRAM_GUIDANCE
    assert "mindmap" in DIAGRAM_GUIDANCE
    assert 'A["检索 (FTS5)"]' in DIAGRAM_GUIDANCE  # label 加引号示例（源串无反斜杠）
    assert "不要写 `graph TD`" in DIAGRAM_GUIDANCE
    assert "相对工作目录" in DIAGRAM_GUIDANCE and "不要用绝对路径" in DIAGRAM_GUIDANCE
    assert "Microsoft YaHei" in DIAGRAM_GUIDANCE  # 中文字体防方块
    # 主动配图触发条件（原全局 AGENTS.md「回答配图准则」，已整体并入此处）
    assert "主动" in DIAGRAM_GUIDANCE and "不必等用户要求" in DIAGRAM_GUIDANCE
    for trigger in ("对比表或分组柱状图", "有分支 / 并行 / 回路", "2 个以上角色", "占比、分布", "概念体系"):
        assert trigger in DIAGRAM_GUIDANCE, trigger
    # 不画的情形 + 一图一解释
    assert "少于 3 个节点" in DIAGRAM_GUIDANCE
    assert "单纯列举" in DIAGRAM_GUIDANCE and "简单事实" in DIAGRAM_GUIDANCE
    assert "不要只丢图不解释" in DIAGRAM_GUIDANCE
