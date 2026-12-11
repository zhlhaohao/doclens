"""技能会话的提取式引文：从 AI 回答正文提取真实文件路径构建参考资料。

与声明式引文（refs_curator：AI 写 [N] + 「## 参考资料」后机器校验）相对。
技能会话（消息以「[调用技能: …]」标记开头的会话）里用户已显式指定文件，
AI 无需声明引用——直接从正文中提取路径模式串，校验存在后重建章节。

流程：
1. 剥掉 AI 自写的「## 参考资料」章节（若有，避免重复）
2. 正则提取正文中的路径模式串（非空白字符 + 已知扩展名）
3. 逐个校验 workdir 下真实存在，不存在的丢弃
4. 去重、保持首次出现顺序
5. 无有效路径 → 原样返回（剥除后）；有 → 重建标准章节追加
"""
from __future__ import annotations

import logging
import re
from typing import Optional
from pathlib import Path, PurePosixPath

from doclens.web_v2.refs_parser import split_references_section

logger = logging.getLogger(__name__)

# 技能会话标记（首条用户消息以此开头）。格式：[调用技能: <name>]
SKILL_MARK_RE = re.compile(r"^\s*\[调用技能[:：]\s*([^\]]+)\]")

# 行内代码候选：`...` 内的完整串。员工产物路径的目录名含中文标点（「」（）：，），
# 且是 Windows 绝对路径（含盘符冒号）——裸文本正则会在这里截断，导致产物链接打不开
# 或落到知识库根的同名文件上（2026-12-11 实测）。所以**优先从行内代码取候选**：
# 反引号是天然边界，内部允许中文标点与盘符。
_CODE_SPAN_RE = re.compile(r"`([^`\n]{1,400})`")

# 路径模式：一段含至少一个 / 或直接是文件名的非空白串，以已知扩展名结尾。
# 边界由前后空白/行首行尾/中文字符等自然界定；中文可出现在路径段内部。
# 必须以扩展名结尾，避免把普通词误判为路径。
_PATH_RE = re.compile(
    r"""(?<![\w./\\-])          # 左边界：前接字母数字/点/斜杠/横杠时不匹配（URL、标识符内不提取）
    (?:[A-Za-z]:[\\/])?         # 可选盘符前缀（C:/ 或 C:\）——绝对路径不在冒号处截断
    [^\s<>()[\]{}"'`|*?,:;！？，。；：、""''（）【】《》…—]+  # 路径主体：非空白非成对符号
    \.(?:md|markdown|txt|pdf|docx?|pptx?|xlsx?|csv|html?|epub|mobi|rtf)  # 已知文档扩展名
    (?![\w-])                   # 右边界：后接字母数字/横杠时不匹配（标识符内不提取）
    """,
    re.VERBOSE,
)
_EXT_RE = re.compile(r"\.(?:md|markdown|txt|pdf|docx?|pptx?|xlsx?|csv|html?|epub|mobi|rtf)$", re.I)


def is_skill_message(text: str) -> bool:
    """判断一条用户消息是否为技能调用消息（以「[调用技能: …]」开头）。"""
    return bool(SKILL_MARK_RE.match(text or ""))


def extract_skill_paths(text: str, workdir: Path) -> list[str]:
    """从正文提取有效路径：workdir 下存在、去重、保持首现顺序。

    候选来源分两路，都经过同一套安全校验：

    1. **行内代码**（`...`）：完整串以已知扩展名结尾即可为候选——目录名里的中文标点
       与 Windows 盘符不再把它切碎。这是产物路径的常规写法。
    2. 裸文本正则：老口径（无标点的相对路径），覆盖 AI 直接写文件名的场景。

    **绝对路径**（``C:/...`` 或 Unix 根）若落在 workdir **内**，转为相对路径输出
    （前端预览按相对路径寻址）；落在 workdir 外一律丢弃——安全边界不因支持绝对路径而放开。

    **同名裸文件名剔除**：已提取到带目录的路径时，正文中同名的裸文件名（如「竞品分析.md」）
    多半是同一文件的简称，保留它会让参考资料指向知识库根目录的无关同名文件
    （2026-12-11 实测：根目录有一份 12 月 3 日的旧竞品分析）。故此时丢弃裸文件名。
    """
    seen: set[str] = set()
    result: list[str] = []
    basenames: set[str] = set()
    bare_pending: set[str] = set()

    def _push(raw: str) -> None:
        rel = _resolve_to_workdir(workdir, raw)
        if not rel or rel in seen or not (workdir / rel).is_file():
            return
        if "/" not in rel:
            # 裸文件名：等所有带目录的路径收齐后再决定，见下方二次过滤
            bare_pending.add(rel)
            return
        seen.add(rel)
        result.append(rel)
        basenames.add(PurePosixPath(rel).name)

    for m in _CODE_SPAN_RE.finditer(text):
        span = m.group(1).strip()
        if _EXT_RE.search(span):
            _push(span)
    for m in _PATH_RE.finditer(text):
        _push(m.group(0))

    for name in sorted(bare_pending):
        if name not in basenames and (workdir / name).is_file():
            result.append(name)
    return result


def _resolve_to_workdir(workdir: Path, raw: str) -> Optional[str]:
    """把正文里的路径候选归一为 workdir 相对路径；不合法 / 越界 / 空则返回 None。"""
    rel = raw.replace("\\", "/").strip("`").strip()
    if not rel:
        return None
    # Windows 盘符 / Unix 根：绝对路径，必须落在 workdir 内
    if re.match(r"^[A-Za-z]:/", rel) or rel.startswith("/"):
        try:
            return Path(rel).resolve().relative_to(workdir.resolve()).as_posix()
        except (ValueError, OSError):
            return None
    if rel.startswith("../"):
        return None
    return rel


def curate_skill_references(text: str, workdir: Path) -> str:
    """技能会话引文策展：剥 AI 自写章节 → 提取正文路径 → 重建章节。

    无有效路径时返回剥除后的正文（可能是原文，也可能剥掉了 AI 多写的章节）。
    """
    body, _ = split_references_section(text)
    paths = extract_skill_paths(body, workdir)
    if not paths:
        return body
    section = "## 参考资料\n" + "".join(
        f"{i + 1}. {p}\n" for i, p in enumerate(paths)
    )
    logger.info("skill refs extracted: %d paths", len(paths))
    return body.rstrip() + "\n\n" + section
