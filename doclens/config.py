"""
Cortex 配置模块 - 从 .env 文件或环境变量加载配置
"""

import logging
import os
import sys
from pathlib import Path
from typing import Optional

from pydantic import Field, computed_field, model_validator
from pydantic_settings import BaseSettings


def is_installed_mode() -> bool:
    """发行版（wheel 装进 site-packages）= True；开发（editable/源码）= False。

    判据（2026-10-08 加强）：``sys.prefix`` 目录名是否为 ``.venv``——进程级
    判定，不受 venv trampoline（Windows venv 的 python.exe 转发到 base 解释器
    后，``doclens.__file__`` 可能解析到 base site-packages 的发行版副本，
    导致开发实例被误判为发行版、日志落到 ``.doclens``）影响。
    非 venv 环境回退旧判据（``__file__`` 路径含 site-packages/dist-packages）。
    """
    import sys

    prefix_name = Path(sys.prefix).name.lower()
    if prefix_name.startswith(".venv") or prefix_name in ("venv", ".virtualenv"):
        return False  # 显式虚拟环境运行 = 开发模式

    import doclens

    parts = Path(doclens.__file__).resolve().parts
    return any(p in ("site-packages", "dist-packages") for p in parts)


def data_dirname() -> str:
    """数据目录名：开发模式 ``.cortex``，发行版模式 ``.doclens``。

    不缓存，便于测试 monkeypatch ``doclens.__file__``。
    显式外部覆盖（CORTEX_DATA_DIRNAME env）优先——高级用户强制口径，
    与模块底注入 planify 的值同源（见文件尾 `_dirname` 推导）。
    """
    override = os.environ.get("CORTEX_DATA_DIRNAME")
    if override:
        return override
    return ".doclens" if is_installed_mode() else ".cortex"


def get_global_cortex_dir() -> Path:
    """返回全局配置目录：开发 ``~/.cortex``，发行版 ``~/.doclens``。

    由 ``_init_first_run`` 保证存在。保留原函数名以最小化调用点改动。
    """
    return Path.home() / data_dirname()


# 工作目录覆盖配置键：优先级最高（覆盖 -C 参数与启动目录）。
# 读取顺序：process env > 启动目录 local .env > global .env。
WORKDIR_ENV_KEY = "CORTEX_WORKDIR"


def resolve_workdir_override() -> Optional[str]:
    """解析 CORTEX_WORKDIR 工作目录覆盖值（None = 未配置，走 -C/启动目录）。

    只做解析不跳转；跳转由 CLI 入口（cortex_cli.main）统一处理——必须
    在 setup_logging 与 CortexConfig.load 之前完成（两者都按 cwd 定位）。
    local = 当前 cwd（-C 已 chdir 后）下的 <数据目录>/.env：配在 global
    是机器级钉死（任何启动方式生效），配在某个目录则该目录成为「入口」。
    """
    val = os.environ.get(WORKDIR_ENV_KEY, "").strip()
    if val:
        return val
    from dotenv import dotenv_values

    cwd_env = Path.cwd() / data_dirname() / ".env"
    global_env = get_global_cortex_dir() / ".env"
    for env_path in (cwd_env, global_env):
        if env_path.exists():
            val = (dotenv_values(str(env_path)).get(WORKDIR_ENV_KEY) or "").strip()
            if val:
                return val
    return None


def bundled_env_example_path() -> Path:
    """包内 ``.env.example`` 模板路径（dev 源码树 / release site-packages 均可用）。

    首次运行引导与「恢复默认」均以此为规范默认配置来源。
    """
    return Path(__file__).parent / ".env.example"


# =============================================================================
# 宿主装配：把「数据目录名 + .env 加载器」注入 planify（ADR-0053）
# =============================================================================
# 2026-10-09 收敛（旧）：把模式决策经 register_data_dirname 同步给 planify。
# 旧通路是写 CORTEX_DATA_DIRNAME env + planify 读回——env 通路对子进程继承
# 不设防（AI 宿主 .doclens → 其启动的 dev 实例日志被劫持落错目录，而 DB 因
# 现场计算落对，同进程分裂；2026-10-08/09 两起事故同源）。注入走 Python
# 模块级全局，不经进程环境，免疫继承劫持。
#
# 2026-11-06（ADR-0053）：planify 侧曾用 importlib 按名探测宿主模块
# （importlib.import_module("doclens.config")）来反查数据目录名与 .env 位置
# ——用动态 import 规避静态依赖检查，实质是运行时反向依赖（框架知道宿主
# 模块名），违反 CLAUDE.md 红线 1「底层禁止 import 高层」。改为纯注入：
# 宿主在本模块（唯一真相源）主动注册，planify 只接收回调、不知宿主是谁。
#
# CORTEX_DATA_DIRNAME env 仍被尊重（高级用户强制口径），但仅本模块消费；
# 残留的外部值打 stderr 警告——此处 logging 尚未初始化，logger 会被吞。
if os.environ.get("CORTEX_DATA_DIRNAME"):
    print(
        f"[doclens] 警告：CORTEX_DATA_DIRNAME 已有外部值 "
        f"{os.environ['CORTEX_DATA_DIRNAME']!r}（继承自宿主进程或用户级环境变量？）"
        f"——数据/日志目录将用它而非本进程自行判定。"
        f"开发调试可先清除：Remove-Item env:CORTEX_DATA_DIRNAME",
        file=sys.stderr,
    )
    _dirname = os.environ["CORTEX_DATA_DIRNAME"]
else:
    _dirname = data_dirname()


def _load_host_env_files() -> None:
    """加载宿主的 .env 到 os.environ（全局 + 项目两级，后加载者覆盖前者）。

    这是宿主对 planify 注入的 .env 加载回调（register_env_loader）——宿主的
    .env 位置、口径、加载顺序全由宿主自己决定；planify 只负责调用本回调。

    加载顺序（与 CortexConfig.load / deps.reload_config 一致）：
      1. 全局 ``~/<数据目录>/.env``
      2. 项目 ``{cwd}/<数据目录>/.env``（覆盖全局）
    两者都 override=True：.env 是用户显式配置，优先于继承来的进程 env
    （start-app.ps1 的灭菌面已清 CORTEX_*/PLANIFY_*，此处是最后一道兜底）。

    历史（2026-10-09）：planify 侧自己读这两份 .env（路径靠反向 import 宿主
    猜出来）。收敛到宿主后，planify 不再知道 .env 在哪——框架的 .env 约定
    另走 ``.planify/.env``（见 planify.core.config.get_config）。

    命名空间映射（CLAUDE.md 规则 3：底层不碰 CORTEX_*）：日志级别/目录的
    **用户可见开关**仍是宿主键 CORTEX_LOG_LEVEL / CORTEX_LOG_DIR（见
    .env.example 与 docs/doclens-config-parameters.md），但框架只认自己的
    PLANIFY_LOG_LEVEL / PLANIFY_LOG_DIR——宿主在此做一次性映射，planify
    侧不再直接读 CORTEX_*（原先 planify 读 CORTEX_LOG_LEVEL 本身就是命名
    空间越界）。宿主键优先（用户配的 CORTEX_LOG_LEVEL 生效），未配时框架
    键兜底（planify 独立运行场景）。
    """
    try:
        from dotenv import load_dotenv
    except ImportError:  # dotenv 未安装——静默跳过，不阻断启动
        return

    # 全局配置: ~/<数据目录>/.env （开发 .cortex / 发行版 .doclens）
    global_env = Path.home() / _dirname / ".env"
    if global_env.exists():
        load_dotenv(global_env, override=True)
    # 项目配置: {cwd}/<数据目录>/.env
    local_env = Path.cwd() / _dirname / ".env"
    if local_env.exists():
        load_dotenv(local_env, override=True)

    # 宿主键 → 框架命名空间（宿主键优先；未配则保留框架键）
    for host_key, fw_key in (
        ("CORTEX_LOG_LEVEL", "PLANIFY_LOG_LEVEL"),
        ("CORTEX_LOG_DIR", "PLANIFY_LOG_DIR"),
    ):
        val = os.environ.get(host_key)
        if val:
            os.environ[fw_key] = val


def _register_with_planify() -> None:
    """把宿主口径注入 planify（数据目录名 + .env 加载器）。

    ADR-0053：宿主**主动**注册，框架被动接收——框架不需要（也不允许）
    反向 import 宿主模块来问「你的 .env 在哪」。

    幂等：重复调用安全（后调用覆盖先调用）。
    planify 未安装时静默跳过（极端裁剪环境）——doclens 自身路径不受影响。
    """
    try:
        from planify.core.logging_config import (
            register_data_dirname as _reg_dd,
            register_env_loader as _reg_loader,
        )
    except ImportError:  # planify 未安装——doclens 自身路径不受影响
        return
    _reg_dd(_dirname)
    _reg_loader(_load_host_env_files)
    # rm 禁区：宿主数据目录随运行形态改名（.cortex / .doclens），框架不硬编码，
    # 由这里注入——`rm -rf <数据目录>` 整体删除 = 清空会话库/索引/配置。
    try:
        from planify.tools.basic import register_protected_rm_paths as _reg_prm
    except ImportError:
        pass
    else:
        _reg_prm(_dirname)


_register_with_planify()


class CortexConfig(BaseSettings):
    """Cortex 配置模型"""

    # 搜索路径
    search_path: str = Field(default_factory=lambda: os.getcwd())

    # 索引路径（默认 None，会在代码中拼接为 {search_path}/.cortex/index.db）
    index_path: Optional[str] = None

    # 搜索参数
    max_results: int = Field(default=50)
    max_nodes_per_doc: int = Field(default=1000)
    top_k_docs: int = Field(default=100)
    min_score_threshold: float = Field(
        default=0.3, description="综合评分阈值，低于此值的结果将被过滤"
    )

    # 匹配参数
    # max_span：紧密度判定半径（当量词数：非 CJK 词 1，CJK 字 0.5——
    # 2026-10-23 由字符口径改当量词口径：旧 50 字符对英文 6 词 query
    # 平均本身超长，proximity 恒 0.5 无区分度；当量词口径中英文信息量对齐）
    max_span: int = Field(default=50)
    min_keywords_per_line: int = Field(default=2)

    # 终端显示参数
    title_width: int = Field(default=55)
    line_width: int = Field(default=78)
    max_context_lines: int = Field(default=5)
    max_anchor_lines: int = Field(default=3)
    context_expand_range: int = Field(default=5)

    # KB 工具字符限制（影响 LLM token 消耗）
    # max_context_chars_per_result 是词窗口的**字符兜底**（防超长无空白段
    # 炸穿预算），不是常规约束：默认值与词窗口同量级（(200+200)×8）——
    # 旧默认 800 在英文语料下比 800 词预算（≈4500 字符）紧 5-6 倍，
    # 词窗口从未真正生效（小文档也出 …（中部略/后文略）标记）
    max_context_chars_per_result: int = Field(
        default=(200 + 200) * 8, description="单条搜索结果的字符兜底（防超长无空白段；默认与词窗口同量级）"
    )
    # search_kb 结果总预算（当量词：非 CJK 词 1，CJK 字 0.5——与 a388de1d 的
    # 预算口径统一）。旧字符口径 10000 字符 ≈ 1750 英文词，单条窗口 800 词
    # 时只显示 1-3 条（Found 92 shown 1）；10000 当量词可显示 ~10 条。
    max_total_words: int = Field(default=10000)
    # 搜索结果片段统一窗口：锚点前/后**当量词**数（grep 与 search 同口径；
    # 当量词：非 CJK 词计 1，CJK 字计 0.5——1 英文词 ≈ 2 汉字，中英文
    # 同预算下信息量对齐；grep 正则自声明跨度时保留跨度语义，另加前后窗口。
    # 2026-10-24 由 200/600 改 200/200：总预算 10000 当量词下显示条数
    # 11 → ~22，提高金标可见率；命中点后文需要更多时靠 read_document 深读）
    search_context_before: int = Field(
        default=200, description="搜索结果片段：锚点前当量词数（非 CJK 词 1，CJK 字 0.5）"
    )
    search_context_after: int = Field(
        default=200, description="搜索结果片段：锚点后当量词数（非 CJK 词 1，CJK 字 0.5）"
    )
    # grep 匹配体硬上限：防贪婪正则（如 [\s\S]*）把整个文档灌进单条结果。
    # 高级项，仅 env 可调，不在设置页/预设中暴露。
    grep_match_max_chars: int = Field(default=2000)
    # grep 结果总预算（当量词，与 max_total_words 同口径）：旧字符口径
    # 8000 字符 ≈ 1400 英文词，单条窗口 800 当量词时只显示 1-3 条
    grep_max_total_words: int = Field(default=10000)
    # read_document 单次输出预算（当量词：非 CJK 词 1，CJK 字 0.5——
    # 1 英文词 ≈ 2 汉字，中英文同预算信息量对齐；离散词序号 API 不变）
    max_read_words: int = Field(default=4000)

    # read_document 输出选项
    read_doc_show_toc: bool = Field(
        default=False,
        description="read_document 是否输出目录结构（默认关闭以节省 token）",
    )

    # Ripgrep 降级片段窗口：已并入统一词窗口（search_context_before/after，
    # 当量词口径）——旧独立行窗口 rg_context_before/after 已删（2026-10-24）。

    # Grep 工具配置
    grep_score_threshold: float = Field(
        default=0.0,
        description="grep 评分阈值（0.0-1.0），低于此比例的词项命中率的结果将被过滤",
    )
    grep_max_results: int = Field(default=50, description="grep 工具最大返回结果数")

    # 文件监控
    watch_enabled: bool = Field(default=True)
    watch_debounce: float = Field(default=5.0)

    # 对话断开续跑（ADR-0028）：true = SSE 消费端断开（关页/断网/切走）时
    # 后台继续跑完本轮并落库（回来可见）；false = 旧行为（断开即停，省
    # token）。用户主动点停止按钮不受此开关影响，始终立刻停止。
    chat_disconnect_continue: bool = Field(default=True)

    # Git 同步（仅 GUI 进程运行；工作目录为 git 根且已配置 remote 时生效，
    # 否则整体停摆。auto-commit → pull → merge(偏向本地) → push，详见 ADR-0006。
    # 默认关闭——需显式 CORTEX_SYNC_ENABLED=true 开启：自动同步会向知识库
    # 仓库自动提交/推送并写 .gitignore/.gitattributes，属侵入性操作，opt-in）
    sync_enabled: bool = Field(default=False)
    sync_interval_minutes: float = Field(default=5.0, gt=0)

    # Web UI 监听（FastAPI + uvicorn）；改 host/port 需重启 gui 才生效
    web_host: str = Field(
        default="127.0.0.1",
        alias="CORTEX_WEB_HOST",
        description="Web UI 绑定地址；0.0.0.0 暴露局域网（非环回地址将启用密码登录闸门，请先在设置页设置访问密码）",
    )
    web_port: int = Field(
        default=7860,
        ge=1,
        le=65535,
        alias="CORTEX_WEB_PORT",
        description="Web UI 端口",
    )
    # 访问密码哈希（格式 iterations$salt_hex$hash_hex），由设置页 /api/auth/password
    # 或 `cortex auth reset` 写入全局 .env；不进设置页字段白名单，读 AuthCredentials。
    # 注册为字段是为了让 pydantic-settings（extra=forbid）容忍 .env 中该键。
    web_password_hash: str = Field(
        default="",
        alias="CORTEX_WEB_PASSWORD_HASH",
        description="Web UI 访问密码哈希（请勿手工编辑；由密码设置接口维护）",
    )

    # 失败文件自动跳过阈值
    max_index_fail_count: int = Field(default=3)

    # Shadow Markdown（为二进制文件生成 .md 副本用于 ripgrep 降级搜索）
    treesearch_enable_shadow_md: bool = Field(
        default=False,
        alias="TREESEARCH_ENABLE_SHADOW_MD",
    )

    # XLSX 解析限制（透传至 TreeSearchConfig）
    treesearch_xlsx_max_rows_per_sheet: int = Field(
        default=10000,
        alias="TREESEARCH_XLSX_MAX_ROWS_PER_SHEET",
    )
    treesearch_xlsx_max_consecutive_empty_rows: int = Field(
        default=100,
        alias="TREESEARCH_XLSX_MAX_CONSECUTIVE_EMPTY_ROWS",
    )

    # 单目录遍历文件数上限（0=不设限，默认）。防误扫巨型目录可设为正整数；
    # >10000 文件的企业级语料在设限时启动索引报 ValueError 退出。
    treesearch_max_dir_files: int = Field(
        default=0,
        alias="TREESEARCH_MAX_DIR_FILES",
    )

    # 分块索引的块大小（文件数，默认 500）。每块「解析→落库→释放」，
    # 百万级语料内存峰值 = 单块，不再 OOM（ADR-0018）。
    # ⚠️ 0 = 不分块（旧行为全量攒内存）——与上面 max_dir_files 的 0=不设限**有意相反**。
    treesearch_index_chunk_size: int = Field(
        default=500,
        alias="TREESEARCH_INDEX_CHUNK_SIZE",
    )

    # 允许解析的文件类型（逗号分隔；空=全部允许）
    # 可选值: markdown, code, text, json, jsonl, csv, html, xml, pdf, doc, docx, rtf,
    #         pptx, ppt, excel, image, pst, epub
    # 默认文档类 + 网页存档 + 图像 + 邮件存档 + 纯文本，排除 code/json/xml
    # html 涵盖 .html/.htm/.mhtml/.mht（MHTML 解包后复用 HTML 解析）
    # pst = Outlook 邮件数据文件（经 bin/pst-extract sidecar 解包，每封邮件一个文档）
    # ppt/rtf/epub = anydoc 解析的遗留格式（.ppt/.pps/.pot、.rtf、.epub，ADR-0013）
    # text = 纯文本（.txt/.log/.rst，规则切树无 heading 时单节点兜底）
    allowed_source_types_str: str = Field(
        default="markdown,text,csv,pdf,doc,docx,rtf,pptx,ppt,excel,html,image,pst,epub",
        alias="CORTEX_ALLOWED_SOURCE_TYPES",
    )

    @computed_field
    @property
    def allowed_source_types(self) -> list[str]:
        """解析逗号分隔的 allowed_source_types_str 为列表。"""
        if not self.allowed_source_types_str:
            return []
        return [
            t.strip() for t in self.allowed_source_types_str.split(",") if t.strip()
        ]

    @model_validator(mode="before")
    @classmethod
    def _empty_means_default(cls, values):
        """preset 风格 .env：空值 = 未配置 → 回退字段默认。

        pydantic-settings 会把 .env 里的空字符串原样传入；对 int/float/bool 等
        强类型字段（如 ``PLANIFY_CONTEXT_WINDOW=``）会解析失败、阻断首次运行。
        这里对**非 ``str`` 字段**剔除空值，使其回退默认（与设置页"留空用默认"
        的约定一致）。

        纯 ``str`` 字段保留空串——空串本身有语义，例如
        ``CORTEX_ALLOWED_SOURCE_TYPES=`` 表示「全部允许」、
        ``CORTEX_WEB_PASSWORD_HASH=`` 表示「未设密码」。
        ``Optional[str]`` 的空值会被剔除（回退 ``None``，与空串同为 falsy，行为一致）。
        """
        if not isinstance(values, dict):
            return values

        fields = cls.model_fields
        alias_to_field = {f.alias: f for f in fields.values() if f.alias}

        cleaned: dict = {}
        for key, value in values.items():
            field = fields.get(key, alias_to_field.get(key))
            is_plain_str = field is not None and field.annotation is str
            if value == "" and not is_plain_str:
                continue  # 视为未设置 → 字段默认生效
            cleaned[key] = value
        return cleaned

    # 分词器
    cjk_tokenizer: str = Field(default="jieba")

    # 评分权重（0=禁用，值越大越重要；加权平均，只有相对比例起作用）
    weight_keyword_match: float = Field(default=4.0)
    weight_file_name_match: float = Field(default=2.0)
    # fts 权重 1.0→2.0（2026-10-23）：fts 因子是五因子里唯一带 IDF 感知的
    # （BM25 编码查询词稀有度）；sigmoid 卸除后直传引擎分（全局 max 归一
    # [0,1]），恢复的区分度配得上更高权重
    weight_fts_score: float = Field(default=2.0)
    weight_title_match: float = Field(default=2.0)
    weight_proximity_match: float = Field(default=1.0)

    # Planify / Agent 配置
    planify_api_key: Optional[str] = Field(default=None, alias="PLANIFY_API_KEY")
    planify_model_id: str = Field(default="", alias="PLANIFY_MODEL_ID")
    # 激活 LLM 预设的名称（由预设 activate 物化写入，见 web_v2/api/presets.py
    # materialize_preset）。展示层（/api/status.model_name → 前端「{model} 思考中」）
    # 优先取它——预设名可读性优于裸 model id；未激活预设时为空串，回退 model id。
    active_llm_preset: str = Field(default="", alias="CORTEX_ACTIVE_LLM_PRESET")
    planify_base_url: Optional[str] = Field(default=None, alias="PLANIFY_BASE_URL")
    planify_context_window: int = Field(
        default=200000,
        alias="PLANIFY_CONTEXT_WINDOW",
        description="LLM 上下文窗口大小（tokens）。compact 阈值 = context_window × 0.8。",
    )
    planify_max_tokens: int = Field(
        default=8000,
        alias="PLANIFY_MAX_TOKENS",
        description="LLM 单次响应最大输出 tokens。主代理与子代理共用；"
        "子代理并发拆分读取时，每组读取量建议 ≤ max_tokens × 0.8 词（留 20% 余量）。",
    )
    planify_protocol: Optional[str] = Field(default=None, alias="PLANIFY_PROTOCOL")
    llm_vision: bool = Field(
        default=False,
        alias="CORTEX_LLM_VISION",
        description="当前对话 LLM 是否支持视觉（ADR-0034 视觉路由能力位；"
        "由 LLM 预设 activate 物化，默认 False=不支持 → 带图消息前端拦截引导切换）",
    )
    planify_max_tool_rounds: int = Field(
        default=0,
        alias="PLANIFY_MAX_TOOL_ROUNDS",
        description="单轮问答工具调用轮数硬上限：达到后强制终答；"
        "软阈值 = 本值 70%（向下取整），超过后每轮注入停止提醒；"
        "0=不限（默认）。",
    )
    planify_max_subagent_rounds: int = Field(
        default=30,
        alias="PLANIFY_MAX_SUBAGENT_ROUNDS",
        description="task 子代理轮次预算上限：预算将尽注入收尾提醒，跑满仍未"
        "收尾则摘要带 [round-limit-reached] 截断标记；连续 3 轮同参调用"
        "注入死循环提醒（与主代理熔断同哲学：先劝后断、断了留话）。",
    )
    planify_thinking_depth: str = Field(
        default="auto",
        alias="PLANIFY_THINKING_DEPTH",
        description="LLM 思考深度档位：auto（默认，不发思考参数，兼容一切端点）/"
        "off（显式不思考）/low/medium/high。openai_compat 端映射 reasoning_effort；"
        "anthropic 端映射 thinking{budget_tokens} + output_config{effort}。"
        "主对话与子代理生效；压缩摘要/视觉/翻译不受影响。保存即热生效。",
    )
    # 兜底模型切换预检阈值（ADR-0061）：宿主侧策略，每回合开始时读一次
    fallback_window_used_pct: int = Field(
        default=80,
        ge=1, le=100,
        alias="CORTEX_FALLBACK_WINDOW_USED_PCT",
        description="兜底候选预检：套餐窗口（5h/周）已用百分比 ≥ 此值即视为不可用。"
        "1–100，默认 80。",
    )
    fallback_balance_min: float = Field(
        default=10.0,
        ge=0,
        alias="CORTEX_FALLBACK_BALANCE_MIN",
        description="兜底候选预检：账户余额（元）< 此值即视为不可用。默认 10。",
    )

    # 视觉模型配置（图像文件解析，OpenAI-compat，独立于 AI 对话的 PLANIFY_* 配置）
    vision_api_key: Optional[str] = Field(
        default=None,
        alias="VISION_API_KEY",
        description="视觉模型 API Key；为空时图像只进占位节点（文件名可搜索）",
    )
    vision_base_url: str = Field(
        default="https://dashscope.aliyuncs.com/compatible-mode/v1",
        alias="VISION_BASE_URL",
        description="视觉模型 OpenAI-compat 端点（默认阿里百炼）",
    )
    vision_model: str = Field(
        default="qwen-vl-max",
        alias="VISION_MODEL",
        description="视觉模型 ID（默认 qwen-vl-max）",
    )
    vision_protocol: Optional[str] = Field(
        default=None,
        alias="VISION_PROTOCOL",
        description=(
            "视觉模型协议：留空=OpenAI-compat（默认，/chat/completions + image_url）；"
            "anthropic=Anthropic 格式（/v1/messages + image source，如 minimax /anthropic + M3）"
        ),
    )
    vision_auto_rotate: bool = Field(
        default=False,
        alias="VISION_AUTO_ROTATE",
        description="上传图片（文件管理/日记）后台视觉判向自动转正（ADR-0017）；"
        "默认关闭——每张上传图片消耗一次视觉 API 调用，需 VISION_AUTO_ROTATE=true "
        "显式开启；还需已配置视觉 API（VISION_API_KEY），开启后原样/歪图均照转判",
    )

    # 即梦文生图（2026-10-28 决议：MCP server 内置注册，配 key 即有工具；
    # 不进设置页字段白名单——内置能力对齐 VISION_* 先例，无 UI 开关）
    jimeng_api_key: Optional[str] = Field(
        default=None,
        alias="JIMENG_API_KEY",
        description="即梦文生图（火山方舟 Seedream）API Key；为空时 jimeng "
        "MCP 工具缺席（agent 感知不到）。火山方舟控制台获取",
    )
    jimeng_model: str = Field(
        default="doubao-seedream-4-0",
        alias="JIMENG_MODEL",
        description="即梦文生图默认模型 ID（工具/CLI 的 model 参数可临时覆盖）",
    )
    # 余额显示（2026-10-28）：费用中心 QueryBalanceAcct 走火山引擎 V4 签名
    # （AK/SK），与推理 Bearer Key 是两套凭证；仅设置页余额展示用，
    # 不影响 jimeng 工具挂载
    jimeng_access_key: Optional[str] = Field(
        default=None,
        alias="JIMENG_ACCESS_KEY",
        description="火山引擎 Access Key（费用中心余额查询用，V4 签名）；"
        "IAM 控制台获取，建议只授 BillingReadOnly 权限",
    )
    jimeng_secret_key: Optional[str] = Field(
        default=None,
        alias="JIMENG_SECRET_KEY",
        description="火山引擎 Secret Key（与 JIMENG_ACCESS_KEY 配对）",
    )

    # SMTP 发信（2026-12-03 决议：MCP server 内置注册，配了 SMTP_HOST 即有工具
    # mcp__mailer__send；不进设置页字段白名单——内置能力对齐 jimeng 先例）。
    # 单账户；密码与 .env 同等保护。通讯录 contacts.json / 签名 signature.*
    # 为数据目录约定文件，不走 env 键。
    smtp_host: Optional[str] = Field(
        default=None,
        alias="SMTP_HOST",
        description="SMTP 服务器地址；为空时 mailer MCP 工具缺席（agent 感知不到）",
    )
    smtp_port: int = Field(
        default=465,
        alias="SMTP_PORT",
        description="SMTP 端口（默认 465 = SSL；STARTTLS 常用 587，明文常用 25）",
    )
    smtp_security: str = Field(
        default="ssl",
        alias="SMTP_SECURITY",
        description="加密方式：ssl（SMTPS，连接即加密）| starttls（明文连接后升级）| none",
    )
    smtp_user: Optional[str] = Field(
        default=None,
        alias="SMTP_USER",
        description="SMTP 登录用户名（多数服务商 = 邮箱地址；为空则不认证）",
    )
    smtp_password: Optional[str] = Field(
        default=None,
        alias="SMTP_PASSWORD",
        description="SMTP 登录密码 / 授权码（服务商多为授权码而非登录密码）",
    )
    smtp_from: Optional[str] = Field(
        default=None,
        alias="SMTP_FROM",
        description="发件人地址（From 头）；为空时回退 SMTP_USER",
    )
    smtp_from_name: Optional[str] = Field(
        default=None,
        alias="SMTP_FROM_NAME",
        description="发件人显示名（From 头的友好名，可选）",
    )
    smtp_timeout: float = Field(
        default=30.0,
        alias="SMTP_TIMEOUT",
        description="单次 SMTP 连接/读写超时秒数（MCP 条目超时 = 2×此值 + 余量）",
    )

    # IMAP 收信（ADR-0138 邮件轮询）：与 SMTP_* 并列的机器级凭据。
    # 轮询开关/间隔/关键词/天数在项目本地 .env（同机多实例各开各的）。
    imap_host: Optional[str] = Field(
        default=None,
        alias="IMAP_HOST",
        description="IMAP 服务器地址；为空时邮件轮询不可启用",
    )
    imap_port: int = Field(
        default=993,
        alias="IMAP_PORT",
        description="IMAP 端口（默认 993 = SSL；STARTTLS 常用 143）",
    )
    imap_security: str = Field(
        default="ssl",
        alias="IMAP_SECURITY",
        description="加密方式：ssl（IMAPS，连接即加密）| starttls（明文连接后升级）| none",
    )
    imap_user: Optional[str] = Field(
        default=None,
        alias="IMAP_USER",
        description="IMAP 登录用户名（多为邮箱地址）",
    )
    imap_password: Optional[str] = Field(
        default=None,
        alias="IMAP_PASSWORD",
        description="IMAP 登录密码 / 授权码（服务商多为授权码）",
    )
    imap_timeout: float = Field(
        default=30.0,
        alias="IMAP_TIMEOUT",
        description="单次 IMAP 连接/读写超时秒数",
    )

    # 内置 MCP server 开关（2026-12-04）：默认全开，只记**关闭项**。
    # 黑名单语义——升级新增内置项自动启用，无需迁移配置。
    # 与 key 门槛独立：jimeng/mailer 未配 key 仍不挂载，开关只表达用户意愿。
    disabled_builtin_mcp_str: str = Field(
        default="",
        alias="CORTEX_DISABLED_BUILTIN_MCP",
        description="停用的内置 MCP 名称，逗号分隔（arxiv,jimeng,mailer）；空 = 全部启用",
    )

    @computed_field
    @property
    def disabled_builtin_mcp(self) -> list[str]:
        """解析逗号分隔的停用内置 MCP 列表（小写、去空白）。"""
        if not self.disabled_builtin_mcp_str:
            return []
        return [t.strip().lower() for t in self.disabled_builtin_mcp_str.split(",") if t.strip()]

    @classmethod
    def _init_first_run(cls):
        """首次运行引导：把包内打包的 .env.example 和 skills/ 拷贝到数据目录。

        离线可用 —— 这些资源随包分发（dev 源码树、release wheel 的 package-data
        均包含 .env.example 与 skills/**），无需联网下载。
        """
        import shutil

        global_dir = get_global_cortex_dir()
        env_dest = global_dir / ".env"

        if env_dest.exists():
            return  # 已有 .env，跳过

        global_dir.mkdir(parents=True, exist_ok=True)
        print(f"首次运行，正在初始化配置目录: {global_dir}")

        pkg_dir = Path(
            __file__
        ).parent  # doclens/ 包目录（dev 源码树 / release site-packages）

        # 1. 拷贝 .env.example -> {数据目录}/.env
        env_example = pkg_dir / ".env.example"
        if env_example.exists():
            shutil.copy2(env_example, env_dest)
            print(f"已创建配置文件: {env_dest}")
        else:
            # 包内模板缺失（异常情况），退化为占位符，避免阻断首次运行
            env_dest.write_text(
                "# 请手动创建此文件并设置 PLANIFY_API_KEY\n", encoding="utf-8"
            )
            print(f"[警告] 未找到包内配置模板 .env.example，已创建空占位: {env_dest}")

        # 2. 拷贝 skills/ -> {数据目录}/skills/（仅当不存在；Agent 启动时也会从本地部署）
        skills_src = pkg_dir / "skills"
        skills_dest = global_dir / "skills"
        if skills_src.exists() and skills_src.is_dir() and not skills_dest.exists():
            shutil.copytree(skills_src, skills_dest)
            print(f"已创建技能目录: {skills_dest}")

        # 首次运行提示（不阻断启动 —— key 可稍后在应用内「设置」页配置）
        print(f"\n首次运行已创建配置文件: {env_dest}")
        print("如需 AI 问答，请设置 PLANIFY_API_KEY，或启动后在「设置」页配置。")

    @classmethod
    def load(cls) -> "CortexConfig":
        """从 ~/.cortex/.env 和 {cwd}/.cortex/.env 加载配置，项目级覆盖全局"""
        # 首次运行引导
        cls._init_first_run()

        global_env = get_global_cortex_dir() / ".env"
        local_env = Path(os.getcwd()) / data_dirname() / ".env"

        env_files = []
        if global_env.exists():
            env_files.append(str(global_env))
        if local_env.exists():
            env_files.append(str(local_env))

        if env_files:
            import logging

            logger = logging.getLogger(__name__)
            logger.debug("CortexConfig.load env_files: %s", env_files)
            result = cls(_env_file=env_files, _env_file_encoding="utf-8")
            logger.debug(
                "CortexConfig.load max_nodes_per_doc=%d", result.max_nodes_per_doc
            )
            return result

        # 降级到环境变量
        return cls(_env_file=None)

    class Config:
        env_prefix = "CORTEX_"
        env_file = None  # 初始为 None，运行时动态设置
        populate_by_name = True  # 允许使用 alias 填充字段
        extra = "ignore"  # 忽略 .env 中非 doclens 字段（如 BAIDU_WEATHER_* 等 planify 配置）
