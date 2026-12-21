"""视觉审图工具定义和处理器

为 AI Agent 提供「看图」能力：把图片交给宿主已配置的视觉模型，换回文字评价。

**为什么不让对话模型自己看图**：planify 的 tool_result 通道只走字符串
（``streaming/runner.py`` 的 ``"content": output_str``），图像内容块进不了
Agent 上下文——用户上传的图片走 image block 能直接看，但模型**主动读磁盘上
的图片文件**没有通道。本工具在宿主侧完成「图 → 文字」转换，Agent 读到的是
评价文本。见 ADR-0073（2026-12-21 起全局注册，普通对话与数字员工均可用）。

与 kb_tools / grep_tools 同构：``build_vision_tools`` 返回 ``(tools, handlers)``，
由 agent_integration 注册。不查索引、不写文件——纯只读工具。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Optional

if TYPE_CHECKING:
    from doclens.config import CortexConfig

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

#: 支持的图片扩展名（vision_client.encode_image 按扩展名推断 media type）
IMAGE_SUFFIXES: frozenset[str] = frozenset({
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp",
})

#: 单次回答的 token 上限（够列清文字标签 + 若干判断项，又不至于长篇大论）
DEFAULT_MAX_TOKENS = 2000

#: 路径长度上限（防超长路径打日志/报错）
_MAX_PATH_LEN = 4096


# ---------------------------------------------------------------------------
# Anthropic tool use schema
# ---------------------------------------------------------------------------

INSPECT_IMAGE_TOOL = {
    "name": "inspect_image",
    "description": (
        "把一张图片交给视觉模型审阅，返回文字评价。"
        "用途：你自己无法直接看图（对话上下文只接收文本），需要「看」产物里的图片时用本工具——"
        "例如核对图中的文字标签是否正确、有无乱码/裁切/渲染瑕疵、布局与配色是否合理。\n"
        "question 决定视觉模型看什么：把你要核实的点逐条写清（如「逐个列出图中所有文字标签，"
        "有没有拼写错误」），问得越具体回答越可用。\n"
        "**这是抽查不是审计**：一次问清 3–6 个要点即可，不要拆成多次调用。\n"
        "path 可以是相对工作目录或产物目录的路径，也可以是工作目录内的绝对路径。"
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "图片路径（.png / .jpg / .jpeg / .webp / .gif / .bmp）",
            },
            "question": {
                "type": "string",
                "description": (
                    "要视觉模型核实的问题，逐条写清。"
                    "要求它「严格依据图中实际可见内容回答，看不清就说看不清，不要猜测」。"
                ),
            },
            "max_tokens": {
                "type": "integer",
                "description": f"回答长度上限（默认 {DEFAULT_MAX_TOKENS}）",
            },
        },
        "required": ["path", "question"],
    },
}


# ---------------------------------------------------------------------------
# 公共入口
# ---------------------------------------------------------------------------

def build_vision_tools(
    workdir: Path,
    config: Optional["CortexConfig"] = None,
    artifact_dir: Optional[Path] = None,
) -> tuple[list[dict], dict[str, Callable]]:
    """构建视觉工具定义和处理器。

    Args:
        workdir: 工作目录（路径边界的根）。
        config: CortexConfig 实例；None 时用 ``CortexConfig.load()``。
        artifact_dir: 可选产物目录——数字员工在产物目录里工作，
            相对路径先按 workdir 解析、失败再按 artifact_dir（与
            ``validate_delivery_declaration`` 同口径）。

    Returns:
        (tools, handlers) 元组
    """
    if config is None:
        from doclens.config import CortexConfig

        config = CortexConfig.load()

    def _handler(**kw):
        return handle_inspect_image(workdir, config, artifact_dir=artifact_dir, **kw)

    return [INSPECT_IMAGE_TOOL], {"inspect_image": _handler}


# ---------------------------------------------------------------------------
# 路径解析
# ---------------------------------------------------------------------------

def _resolve_image_path(
    raw: str,
    workdir: Path,
    artifact_dir: Optional[Path],
) -> tuple[Optional[Path], str]:
    """解析图片路径；返回 (绝对路径 | None, 错误说明)。

    相对路径先按 workdir、再按 artifact_dir 解析（数字员工在产物目录里工作，
    脚本与技能都以产物目录为根描述路径）。解析后必须在 workdir 之内——
    越界一律拒绝，不做任何自动创建或跟随。
    """
    raw = (raw or "").strip()
    if not raw:
        return None, "path 不能为空。"
    if len(raw) > _MAX_PATH_LEN:
        return None, f"path 过长（上限 {_MAX_PATH_LEN} 字符）。"

    root = workdir.resolve()
    p = Path(raw)
    candidates: list[Path] = []
    if p.is_absolute():
        candidates.append(p)
    else:
        candidates.append(root / p)
        if artifact_dir is not None:
            candidates.append(artifact_dir.resolve() / p)

    for cand in candidates:
        try:
            resolved = cand.resolve()
        except (OSError, ValueError):
            continue
        if not _inside(resolved, root):
            continue
        if resolved.is_file():
            return resolved, ""

    # 区分「越界」与「不存在」，让报错可操作
    for cand in candidates:
        try:
            if not _inside(cand.resolve(), root):
                return None, (
                    f"path 越出工作目录：{raw}\n"
                    f"只能审阅工作目录内的图片（{root.as_posix()}）。"
                )
        except (OSError, ValueError):
            continue
    return None, f"找不到图片文件：{raw}"


def _inside(path: Path, root: Path) -> bool:
    """path 是否在 root 之内（含 root 本身）。"""
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


# ---------------------------------------------------------------------------
# 处理函数
# ---------------------------------------------------------------------------

def handle_inspect_image(
    workdir: Path,
    config: "CortexConfig",
    *,
    path: str,
    question: str,
    max_tokens: Optional[int] = None,
    artifact_dir: Optional[Path] = None,
) -> str:
    """把图片交给视觉模型审阅，返回文字评价。

    path: 图片路径（相对 workdir / artifact_dir，或 workdir 内绝对路径）。
    question: 要视觉模型核实的问题。
    max_tokens: 可选回答长度上限。
    """
    question = (question or "").strip()
    if not question:
        return "question 不能为空——请写清要让视觉模型核实哪些点。"

    resolved, err = _resolve_image_path(path, workdir, artifact_dir)
    if resolved is None:
        return err

    if resolved.suffix.lower() not in IMAGE_SUFFIXES:
        return (
            f"不是支持的图片格式：{resolved.suffix or '(无扩展名)'}\n"
            f"支持：{', '.join(sorted(IMAGE_SUFFIXES))}"
        )

    if not getattr(config, "vision_api_key", ""):
        return (
            "视觉模型未配置（vision_api_key 为空）。\n"
            "请在全局 .env 设置 VISION_API_KEY / VISION_MODEL / VISION_BASE_URL "
            "（或激活一个 kind=vision 的模型预设）后重试。"
        )

    from doclens.vision_client import call_vision, encode_image

    try:
        b64, media = encode_image(resolved)
    except Exception as e:  # noqa: BLE001 —— 编码失败原因多样，统一转可读文本
        logger.warning("inspect_image encode failed: %s", e)
        return f"图片编码失败：{type(e).__name__}: {e}"

    cap = DEFAULT_MAX_TOKENS
    if max_tokens is not None:
        try:
            cap = max(64, min(int(max_tokens), 8000))
        except (TypeError, ValueError):
            cap = DEFAULT_MAX_TOKENS

    try:
        answer = call_vision(b64, media, question, config, max_tokens=cap)
    except Exception as e:  # noqa: BLE001 —— 视觉端点失败必须如实报告，不静默
        logger.warning("inspect_image vision call failed: %s", e)
        return (
            f"视觉模型调用失败：{type(e).__name__}: {e}\n"
            "**不要据此判断图片质量**——本次没有拿到任何评价。"
        )

    rel = _display_path(resolved, workdir)
    return (
        f"【视觉模型对 {rel} 的评价】\n"
        f"（问：{question.strip()[:200]}{'…' if len(question.strip()) > 200 else ''}）\n\n"
        f"{answer}\n\n"
        "以上是视觉模型的转述，不是你自己看到的画面——"
        "涉及取舍时把它当参考，必要时换问法再核一次。"
    )


def _display_path(path: Path, workdir: Path) -> str:
    """展示用路径：workdir 内则用相对路径，否则原样。"""
    try:
        return path.relative_to(workdir.resolve()).as_posix()
    except ValueError:
        return path.as_posix()
