"""Sessions API 模型。"""
from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, Field

from doclens.web_v2.sessions_store import SESSION_TITLE_MAX, SessionSearchScope, SessionType


class SessionCreateRequest(BaseModel):
    type: SessionType
    title: str = Field(min_length=1, max_length=SESSION_TITLE_MAX)
    preview: str = Field(default="", max_length=200)
    mode: Optional[str] = None  # search: 'keyword' | 'grep'；chat: 'skill'（技能会话）


class SessionAppendRequest(BaseModel):
    """追加 items 到指定会话（**遗留端点**，见 append_session docstring）。

    payload 允许 JSON 字符串或任意对象——端点内归一为 JSON 字符串后再落库。
    """
    items: list[dict[str, Any]]  # [{kind, payload}]
    message_count: Optional[int] = None


class SessionRenameRequest(BaseModel):
    """人工改名。处理规则在端点内：strip 后为空 → 400；超 200 字符截断
    （与 chat-view 创建时的 slice(0, 200) 语义对齐，故此处不设 max_length）。"""
    title: str = Field(min_length=1)


class SessionStarRequest(BaseModel):
    """加星/取消加星（2026-09-17）：加星即置顶 + 删除保护；不刷新 updated_at。"""
    starred: bool


class SessionRewindRequest(BaseModel):
    """执行回退（ADR-0027）。point_seq = 锚点 message_user 的 seq；
    restore_files=False 时跳过文件恢复（仅对话回退）。"""
    point_seq: int
    restore_files: bool = True


class SessionCreatedResponse(BaseModel):
    id: str
    type: SessionType
    title: str
    preview: str
    mode: Optional[str] = None


class AssignmentStatus(BaseModel):
    """数字员工派活的结局摘要（列表项标记用，ADR-0070）。
    outcome=None 表示进行中（或已中断未补记）。"""
    outcome: Optional[str] = None
    score: Optional[int] = None
    iterations: int = 0


class AssignmentLink(AssignmentStatus):
    """主会话下的派活子行（ADR-0068）：历史列表折叠展示的摘要。"""
    id: str
    title: str


class OriginFields(BaseModel):
    """派活会话的归属投影（ADR-0068）。origin_scope 持久事件为真相源；
    非主会话来源（http/mcp）三个字段均缺省。"""
    origin_session_id: Optional[str] = None
    origin_request_id: Optional[str] = None
    # 来源会话标题；来源已删除 → None（前端显示「来源已删除」，禁用跳转）
    origin_title: Optional[str] = None


class SessionListItem(OriginFields):
    id: str
    type: SessionType
    title: str
    preview: str
    mode: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    message_count: int
    starred: bool = False
    # 派活会话（mode=employee）附带的结局摘要；非派活会话无此字段
    assignment: Optional[AssignmentStatus] = None
    # 主会话（本页内有派活）附带的子行摘要；无派活的主会话无此字段
    assignments: Optional[list[AssignmentLink]] = None
    # 编排类会话（ADR-0138 历史筛选）：派活会话 / 自动编排运行会话 /
    # 发起过派活或加载过编排技能的主会话
    orchestration: bool = False


class SessionListResponse(BaseModel):
    sessions: list[SessionListItem]
    returned: int
    # 搜索时的命中会话总数（ADR-0062 搜索态标题「搜索 "kw" · N 个会话」）；
    # 非搜索请求为 None——与前端类型里虚构的 total 不是一回事。
    matched: Optional[int] = None


class SessionDetailResponse(OriginFields):
    id: str
    type: SessionType
    title: str
    preview: str
    mode: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    message_count: int
    starred: bool = False
    items: list[dict[str, Any]]
    # 实时上下文窗口（runtime.config 现读，与压缩决策同源）。前端会话信息
    # 弹窗分母优先本值，而非 usage 落库行的历史快照——配置热更后旧会话
    # 显示不再停滞旧窗口。agent 未装配时为 0（前端回落历史快照）。
    context_window: int = 0
    # 该会话是否正在生成（断开续跑的恢复态，ADR-0028）：前端恢复会话时
    # 显示「思考中」占位 + 禁输入（可点停止），完成后刷新可见。
    generating: bool = False
