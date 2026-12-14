"""Pydantic models for /api/employees（ADR-0070/0063 数字员工）。

数字员工 = 用户自建的自驱工作单元：名字 + 专属提示词 + 工具授权 + 技能白名单
+ 工作/评审模型（预设引用）+ 产物路径/模板 + 评审标准与阈值。
员工库为机器级本地资产（``~/.doclens/digital_employees.json``），不含密钥
（模型只存预设引用），不参与知识库 Git 同步。
"""
import re
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator

ThinkingDepth = Literal["auto", "off", "low", "medium", "high"]
#: 工作模式（ADR-0071）：先做后评（缺省）| 先评后做（预检 → 修复 → 复审）
WorkMode = Literal["work_first", "review_first"]
DEFAULT_WORK_MODE = "work_first"

_NAME_PATTERN = r"^[^\s/\\]+$"


def _clean_name(v: Optional[str]) -> Optional[str]:
    """员工名：去首尾空白后再校验（唯一性键；大小写不敏感查重在 store 层）。"""
    if v is None:
        return v
    v = v.strip()
    if not re.match(_NAME_PATTERN, v):
        raise ValueError("员工名不能含空白或路径分隔符")
    return v

# 新建员工的工具白名单预填值（「安全默认」）：读写/搜索/知识库工具；
# shell 与 MCP 工具不在默认内，须用户显式勾选。
DEFAULT_TOOL_ALLOWLIST: tuple[str, ...] = (
    "read_file", "grep", "glob", "write_file", "edit_file",
    "search_kb", "read_document", "file_info", "kb_grep",
)

DEFAULT_SCORE_THRESHOLD = 90
DEFAULT_MAX_ITERATIONS = 5
#: 消耗预算：一次派活的 token 上限（只算 input + output 新消耗，缓存读取不计）；0 = 不限
DEFAULT_TOKEN_BUDGET = 2_000_000
#: 单回合工具调用上限（防一个回合内死循环）
DEFAULT_MAX_TOOL_ROUNDS = 40
#: 评审回合的工具调用上限——评审是抽查不是审计，比工作回合更紧
DEFAULT_REVIEW_TOOL_ROUNDS = 15


class EmployeeBase(BaseModel):
    """员工配置的公共字段（创建与更新共用）。"""

    description: str = Field(default="", max_length=200, description="一句话描述（选择对话框展示）")
    work_mode: WorkMode = Field(
        default=DEFAULT_WORK_MODE,
        description="工作模式：work_first=先做后评（工作→评审→返工）；review_first=先评后做（预检→修复→复审，ADR-0071）",
    )
    workdir_write: bool = Field(
        default=False,
        description="可写整个知识库：写入边界取知识库工作目录而非本次产物目录（ADR-0134）。"
                    "与工作模式解耦——流程仍由 work_mode 决定。先评后做本就可写全库，此项对它无额外影响",
    )
    unconditional_pass: bool = Field(
        default=False,
        description="免检通过：评审回合照常给分与列问题，但分数不决定派活去留——评审正常提交即达标，不返工"
                    "（ADR-0134）。评审未提交仍是评审失败。结局带 unconditional 标记，不蕴含「分数过阈值」",
    )
    review_scope: Optional[str] = Field(
        default=None,
        max_length=500,
        description="审查范围（review_first）：既有对象所在目录。**本期忽略**——审查范围固定为知识库工作目录（ADR-0071 修订），字段保留供以后三层解析用",
    )
    prompt: str = Field(
        ...,
        min_length=1,
        max_length=20000,
        description="专属提示词：员工是谁、怎么干活（追加在精简基础提示词之后）",
    )
    tools_allow: list[str] = Field(
        default_factory=list,
        description="工具白名单（空 = 全部，再减黑名单与禁用工具）",
    )
    tools_deny: list[str] = Field(
        default_factory=list,
        description="工具黑名单（永远不许；优先于白名单）",
    )
    skills_allow: list[str] = Field(
        default_factory=list,
        description="工作技能白名单（内部技能名；员工可按需加载；空 = 无工作技能）",
    )
    review_skill: str = Field(
        ...,
        min_length=1,
        max_length=100,
        description="评审技能（内部技能名，必填；评审回合由员工加载）；不存在则派活失败",
    )
    model_preset_id: str = Field(
        default="",
        description="工作模型预设 id（kind=llm）；**空 = 跟随主会话当前激活模型**",
    )
    review_model_presets: list[str] = Field(
        default_factory=list,
        description="评审模型有序清单（预设 id）；按序尝试，首个不可用顺延；空 = 用工作模型评审",
    )
    thinking_depth: ThinkingDepth = Field(
        default="auto",
        description="思考深度（工作回合与评审均按此执行）",
    )
    artifact_root: str = Field(
        ...,
        min_length=1,
        max_length=500,
        description="产物路径（相对知识库工作目录的目录前缀；每次派活在其下新建子目录）",
    )
    template_path: Optional[str] = Field(
        default=None,
        max_length=500,
        description="产物模板（相对工作目录的文件或目录；派活时整体拷入产物目录）",
    )
    review_criteria: str = Field(
        ...,
        min_length=1,
        max_length=20000,
        description="评审标准：什么是好产物（不含输出格式；骨架由系统提供）",
    )
    score_threshold: int = Field(default=DEFAULT_SCORE_THRESHOLD, ge=0, le=100)
    max_iterations: int = Field(default=DEFAULT_MAX_ITERATIONS, ge=1, le=50)
    token_budget: int = Field(
        default=DEFAULT_TOKEN_BUDGET, ge=0,
        description="消耗预算：一次派活的 token 上限（工作+评审回合全算）；超出即终止；0 = 不限",
    )
    max_tool_rounds: int = Field(
        default=DEFAULT_MAX_TOOL_ROUNDS, ge=0,
        description="工作回合工具调用上限；达到后强制终答；0 = 不限",
    )
    review_tool_rounds: int = Field(
        default=DEFAULT_REVIEW_TOOL_ROUNDS, ge=0,
        description="评审回合工具调用上限（抽查不是审计）；达到后强制终答；0 = 不限",
    )


class EmployeeCreate(EmployeeBase):
    name: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description="员工名（唯一键；用于会话标题与目录命名，不含空白与路径分隔符）",
    )

    _v_name = field_validator("name")(_clean_name)


class EmployeeUpdate(BaseModel):
    """更新员工：所有字段可选，仅提供要改的字段。"""

    name: Optional[str] = Field(default=None, min_length=1, max_length=64)
    description: Optional[str] = Field(default=None, max_length=200)
    work_mode: Optional[WorkMode] = None
    workdir_write: Optional[bool] = None
    unconditional_pass: Optional[bool] = None
    review_scope: Optional[str] = Field(default=None, max_length=500)

    _v_name = field_validator("name")(_clean_name)
    prompt: Optional[str] = Field(default=None, min_length=1, max_length=20000)
    tools_allow: Optional[list[str]] = None
    tools_deny: Optional[list[str]] = None
    skills_allow: Optional[list[str]] = None
    review_skill: Optional[str] = Field(default=None, min_length=1, max_length=100)
    model_preset_id: Optional[str] = Field(
        default=None, description="工作模型预设 id；传空串 = 改为跟随主会话模型",
    )
    review_model_presets: Optional[list[str]] = None
    thinking_depth: Optional[ThinkingDepth] = None
    artifact_root: Optional[str] = Field(default=None, min_length=1, max_length=500)
    template_path: Optional[str] = Field(default=None, max_length=500)
    review_criteria: Optional[str] = Field(default=None, min_length=1, max_length=20000)
    score_threshold: Optional[int] = Field(default=None, ge=0, le=100)
    max_iterations: Optional[int] = Field(default=None, ge=1, le=50)
    token_budget: Optional[int] = Field(default=None, ge=0)
    max_tool_rounds: Optional[int] = Field(default=None, ge=0)
    review_tool_rounds: Optional[int] = Field(default=None, ge=0)


class EmployeePresetItem(BaseModel):
    """员工预置（随包分发的模板）的一项——「新增员工」对话框的一行。"""

    preset: str                       # 目录名（接口标识）
    name: str                         # 预置的员工基名（工蜂的基名是「工蜂」）
    description: str = ""
    work_mode: WorkMode = DEFAULT_WORK_MODE
    multi_instance: bool = False      # 多实例预置（工蜂）：可反复新增，名字自动 -N
    installed: bool = False           # 单实例预置：已入库不可再新增
    installed_as: list[str] = Field(default_factory=list)   # 该预置已入库的员工名（单实例 = 0/1 个，工蜂 = N 个）
    next_name: Optional[str] = None   # 点「新增」会得到的名字（单实例 = 基名；工蜂 = 工蜂-N）
    skills: list[str] = Field(default_factory=list)         # 预置自带的技能（新增时会覆盖内部库同名技能）


class EmployeePresetListResponse(BaseModel):
    presets: list[EmployeePresetItem]


class Employee(EmployeeBase):
    """完整员工（含 id 与派生状态）。"""

    id: str
    name: str
    created_at: str
    updated_at: str
    # 派生状态（非存储字段，由 store 根据 LLM 预设存在性计算）
    model_missing: bool = Field(default=False, description="工作模型预设已不存在")
    review_model_missing: bool = Field(default=False, description="评审模型清单里有预设已不存在")
    skills_missing: list[str] = Field(default_factory=list, description="引用了内部技能库里不存在的技能（工作技能或评审技能）")
    running: Optional["RunInfoOut"] = Field(default=None, description="进行中的派活（同员工串行提示）")


class EmployeeListResponse(BaseModel):
    employees: list[Employee]


class EmployeeRunInfo(BaseModel):
    """某员工当前进行中的派活（用于「同员工串行」提示与前端跳转）。"""

    session_id: str
    started_at: str
    iteration: int


class RunInfoOut(BaseModel):
    session_id: str
    started_at: str
    iteration: int


class EmployeeStopResponse(BaseModel):
    stopped: bool
    session_id: Optional[str] = None


class ToolCatalogItem(BaseModel):
    """工具目录项（设置页表单勾选用）。"""

    name: str
    group: str  # builtin | kb | mcp
    server: Optional[str] = None  # mcp：所属 server 名
    writable: bool = False  # 有写入能力（shell / 写文件 / MCP 写入）
    forbidden: bool = False  # 禁用工具（对员工不可用）


class ToolCatalogResponse(BaseModel):
    tools: list[ToolCatalogItem]


class SkillCatalogItem(BaseModel):
    name: str
    description: str = ""


class SkillCatalogResponse(BaseModel):
    skills: list[SkillCatalogItem]


class DeletionBlockedResponse(BaseModel):
    """删除被拒：员工有进行中的派活。"""

    detail: str
    run: Optional[EmployeeRunInfo] = None
