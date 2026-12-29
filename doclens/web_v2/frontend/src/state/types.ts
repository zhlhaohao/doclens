/** 前端全局状态类型定义。 */

export type ViewId = "search" | "chat" | "settings" | "files" | "diary" | "automation" | "login";
export type FocusState = "initial" | "focus";
export type SearchMode = "keyword" | "grep";

/** 文件列表列头排序键/方向（见 utils/file-sort.ts）。 */
import type { FileSortDir, FileSortKey } from "../utils/file-sort";
export type { FileSortDir, FileSortKey };

export interface MatchItem {
  /** 命中行号；无行号源（LIKE）为 null，行号区显示「—」 */
  line: number | null;
  /** 单行文本（超长已后端截断） */
  text: string;
  /** text 内命中区间 [start, end)，供 <mark> */
  spans: [number, number][];
}

export interface FileGroup {
  path: string;
  /** 组内最高综合分（排序依据，不展示） */
  best_score: number;
  /** 命中总数（徽标显示值，不受 cap 影响） */
  total_matches: number;
  matches: MatchItem[];
  /** "content" | "path"（路径命中组无命中行语义） */
  kind?: "content" | "path";
  /** matches 超后端 cap 截断 */
  truncated?: boolean;
}

/** 预览联动载荷：文件 + 定位行（由 match-row 点击产生） */
export interface SearchHit {
  path: string;
  line: number | null;
  /** 预览高亮词（点击命中行时 = spans 覆盖的字面匹配文本；grep 正则词项
   *  不能直接给 findController/md-viewer——它们做字面匹配，正则串零命中） */
  hl?: string;
}

export type ToolStepStatus = "running" | "done" | "error";

export interface ToolStep {
  tool_use_id: string;
  name: string;
  input: Record<string, unknown>;
  output?: string;
  is_error?: boolean;
  duration_ms?: number;
  status: ToolStepStatus;
}

export interface Reference {
  path: string;
}

/** 技能对话待发送请求（files 工具箱确认后写入，chat-view 消费一次）。 */
export interface PendingSkillChat {
  /** 完整拼好的用户消息（技能标记 + 文件清单 + 补充 prompt） */
  message: string;
  /** 新会话标题（技能名 + 首文件名） */
  title: string;
  /** 技能会话声明：创建 session 时写 mode="skill"（后端据此切换提取式引文策展） */
  isSkill: boolean;
}

export interface ChatMessage {
  role: "user" | "assistant";
  content: string;
  /** 思考文字（2026-10-05 流式累积；2026-12-29 起落库持久化）：
   *  流式期间实时累积（含正文开始后的后续轮次思考），回合结束由后端
   *  落库到 message_ai.thinking——供「思考内容」弹窗全文查看；双行尾部
   *  滑窗仍只在占位阶段（正文为空）展示，思考文字本身不进 LLM 回放。 */
  thinking?: string;
  /** 生成进度心跳（2026-12-07）：长思考/长生成期间的存活信号——ephemeral，
   *  仅占位阶段展示「{模型} · M 秒 · N tokens」，正文首 token 到达即撤；
   *  不落库，刷新后不存在。tokens 是估算值（增量字符数 ÷4）。
   *  round_*（2026-12-08）为整回合累计口径——tokens / elapsed_sec 是调用级
   *  （工具链每次调用归零），占位行优先显示 round_* 才不会在工具轮之间复位；
   *  旧 runner 不携带时回退调用级字段。model / model_label（2026-12-23）为本次
   *  调用实际 model id 及其可见名（预设名）——兜底切换后与激活预设名不同，
   *  占位行优先显示 model_label、再 model；旧 runner 不携带时回退 modelName
   *  属性（status.model_name）。 */
  progress?: {
    tokens: number; elapsed_sec: number; phase: "generating" | "thinking";
    round_tokens?: number; round_elapsed_sec?: number;
    model?: string; model_label?: string; thinking_depth?: string;
  };
  /** 对话图片（ADR-0034）：user 消息的 images 平级数组（后端 payload 原样），
   *  渲染为气泡内缩略图行；无图消息无此字段（旧数据零兼容负担）。 */
  images?: { data: string; media_type: string }[];
  tool_steps?: ToolStep[];
  /** 结构化引用：后端从检索工具结果提取，前端渲染为可点击的引用卡片 */
  references?: Reference[];
  /** 回退锚点（ADR-0027）：user 消息携带其 session_items seq，「回退到这里」
   *  以此定位；流式新建/本地构造的消息无此字段（排在时间线最尾）。 */
  seq?: number;
  /** 消息时刻（ISO8601，后端 created_at 权威；流式中本地打戳，刷新归正）。
   *  hover/点击浮现于操作行（今天 HH:MM，非今天 MM-DD HH:MM）。 */
  created_at?: string;
  /** 前缀缓存失效标记（仅当轮 SSE，不落库）：本轮首次 LLM 调用几乎零命中
   *  而上一轮末尾输入很大 → 推断缓存已冷（TTL 到期等）。刷新后消失。
   *  reason="no_cache_field" = 端点未上报缓存字段，无法断言失效。 */
  cacheMiss?: {
    hit_ratio: number;
    cache_read: number;
    total_input: number;
    baseline_input: number;
    reason: "expired" | "no_cache_field";
  };
}

/** ask_user_question 悬置问题（SSE ask 事件 → store → ask-card 组件） */
export interface PendingAsk {
  requestId: string;
  questions: import("../api/ask").AskQuestionPayload[];
}

export interface Session {
  id: string;
  type: "search" | "chat";
  title: string;
  preview: string;
  updated_at: string;
  message_count: number;
  /** search: "keyword" | "grep"；chat 技能会话: "skill"；数字员工派活会话: "employee"（ADR-0070） */
  mode?: "keyword" | "grep" | "skill" | "employee";
  /** 加星（2026-09-17）：置顶 + 删除保护；旧数据缺省视为 false */
  starred?: boolean;
  /** 数字员工派活的结局摘要（仅派活会话；ADR-0070）。outcome 为空 = 进行中 */
  assignment?: { outcome: AssignmentOutcome | null; score: number | null; iterations: number; unconditional?: boolean };
  /** 派活归属（ADR-0068）：来自哪个主会话 / 哪个逻辑步骤 */
  origin_session_id?: string | null;
  origin_request_id?: string | null;
  origin_title?: string | null;
  /** 主会话的派活子行（ADR-0068 历史列表折叠）；仅本页内有派活的主会话携带 */
  assignments?: { id: string; title: string; outcome: AssignmentOutcome | null; score: number | null; iterations: number }[];
  /** 编排类会话（ADR-0138 历史筛选）：派活会话 / 自动编排运行会话 /
   *  发起过派活或加载过编排技能的主会话 */
  orchestration?: boolean;
}

/** 会话历史列表的类别筛选（ADR-0138）：是否显示普通会话 / 编排类会话。 */
export interface SessionFilter {
  normal: boolean;
  orchestration: boolean;
}

export type AssignmentOutcome = "passed" | "exhausted" | "review_failed" | "stopped" | "interrupted" | "budget_exhausted";

export interface SearchViewState {
  state: FocusState;
  currentSession: Session | null;
  query: string;
  /** 后端分词结果，用于预览 pane 高亮（空数组时降级回 query 原文）。 */
  queryWords: string[];
  groups: FileGroup[];
  total: number;
  totalMatches: number;
  source: "fts" | "like" | "ripgrep" | "grep";
  offset: number;
  limit: number;
}

export interface ChatViewState {
  state: FocusState;
  currentSession: Session | null;
  messages: ChatMessage[];
  streaming: boolean;
  /** ask_user_question 悬置问题（null = 无）；悬置期间禁用发送 */
  pendingAsk: PendingAsk | null;
  /** 最近一轮流式失败（传输层异常，非后端 error 事件）：转录末尾渲染
   *  错误卡 + 重试；新回合开始 / 会话切换 / 重载成功时清除。null = 无。 */
  lastError: string | null;
  /** 错误卡的「技术详情」（上游原始报文，如网关码 + 业务码）：默认收起，
   *  仅在 lastError 非空时可能存在。上游原文不进主文案（用户看不懂）。 */
  lastErrorDetail: string | null;
}

export interface HistoryEntry {
  session: Session;
}

export interface WatcherStatus {
  enabled?: boolean;            // 仅 /api/status 返回；/api/watch/status 顶层才有
  running: boolean;
  reindexing: boolean;
  paused?: boolean;             // 对话期监控暂停（有在途对话轮次时不自动 reindex）
  changed_count: number;
  last_reindex_at: number | null;
  last_doc_count: number | null;
  last_success: boolean | null;
}

/** 近期文件变化条目（来自 FileWatcher 的 on_change 回调，经 SSE status 快照下发）。 */
export interface WatchChange {
  path: string;   // 相对 workdir 的路径
  name: string;   // 文件名
  ts: number;     // unix 秒
}

export interface ReindexResult {
  success: boolean;
  doc_count: number;
  failed_count: number;
}

/** Git 同步状态快照（ADR-0006，后端 doclens/git_sync.py）。
 *  经 /api/status 与 SSE status 快照下发；message 非空 = 状态栏弱提醒。 */
export interface GitSyncStatus {
  running: boolean;
  /** 未启动原因："" | "not_git_root" | "no_remote" */
  reason: string;
  last_sync_at: number | null;
  last_success: boolean | null;
  /** 弱提醒文案（"" = 无提醒） */
  message: string;
  fail_count: number;
}

export interface ReindexState {
  dialog: "closed" | "confirm" | "running" | "done" | "error";
  current_file: string | null;
  indexed_count: number;
  sub_label: string | null;
  result: ReindexResult | null;
  error: string | null;
}

export interface SystemStatus {
  indexed_docs: number;
  /** ADR-0054：仅登记（ghost 行）文档数，与已索引分开报。可选（旧后端无此字段）。 */
  registered_docs?: number;
  index_path: string;
  /** 首次建库后台化（ADR-0043）：True = 目标库正在后台全量索引，UI 可提示「索引构建中」。 */
  index_building?: boolean;
  /** 工作目录（绝对路径），welcome-pane 用以展示当前检索范围 */
  workdir?: string;
  total_size_bytes: number;
  file_types: Record<string, number>;
  /** 当前 AI 模型展示名（后端优先取激活 LLM 预设名，回退 CortexConfig.planify_model_id）。空字符串表示未配置。 */
  model_name?: string;
  /** 全局思考深度档位（auto/off/low/medium/high）：占位行模型括号文案的兜底。 */
  thinking_depth?: string;
  /** 对话 LLM 视觉能力位（ADR-0034）：false 时前端拦截带图消息并引导切换模型。 */
  llm_vision?: boolean;
  watcher?: WatcherStatus | null;
  /** Git 同步快照；null/undefined = 同步循环未注册 */
  sync?: GitSyncStatus | null;
  /** 日记启用事实源（ADR-0030）：知识库根存在 diary/ 目录即 true（空目录也算）。
   *  启动判定一次；undefined = status 尚未返回（按启用放行，迟到由补偿逻辑纠正）。 */
  diary_enabled?: boolean;
  /** 工作目录热切换状态（ADR-0043）：swapping=true 时前端显示全屏遮罩。 */
  swap?: { swapping: boolean; target?: string | null };
}

/** Settings page */
export type SettingsScope = "local" | "global";
export type SettingsFieldValues = Record<string, string>;

export interface SettingsViewState {
  scope: SettingsScope;
  values: SettingsFieldValues;
  original: SettingsFieldValues;   // snapshot at load / last save
  dirty: boolean;                   // recomputed on every action for convenience
  exists: boolean;                  // does the target .env exist on disk?
  saving: boolean;
  error: string | null;
}

export interface FileEntry {
  name: string;
  path: string;
  is_dir: boolean;
  size: number;
  modified_at: string;
  indexed: boolean;
  writable: boolean;
  has_child_dirs: boolean;
}

/** GET /files/attrs 响应；路径不存在时 exists=false、其余字段为默认值（不 404，2026-12-25）。 */
export interface FileAttrs extends FileEntry {
  exists: boolean;
  created_at: string | null;
  extension: string | null;
  is_protected: boolean;
}

export interface IndexedDocument {
  path: string;
  name: string;
  size: number;
  modifiedAt: string;  // ISO8601
  /** ADR-0054：仅登记行（文件名可搜、内容不可搜）。可选（测试夹具省略）。 */
  ghost?: boolean;
}

export interface FilenameSearchState {
  query: string;
  results: IndexedDocument[];
  selectedPath: string | null;
  isActive: boolean;
  totalMatches: number;
}

export interface FileExplorerViewState {
  treeCache: Record<string, FileEntry[]>;
  /** 列头排序：键（名称/大小/修改）+ 方向（升/降）。 */
  sortKey: FileSortKey;
  sortDir: FileSortDir;
  expandedPaths: string[];
  currentDir: string;
  selectedPaths: string[];
  lastSelectedAnchor: string | null;
  detail: FileAttrs | null;
  detailLoading: boolean;
  listing: boolean;
  mobilePane: "list" | "detail";
  pendingAction: "mkdir" | "delete" | "move" | "rename" | "upload" | null;
  error: string | null;
  filenameSearch: FilenameSearchState;
}

/** 登录态：required=null 表示尚未向后端探测（启动瞬间）。 */
export interface AuthState {
  required: boolean | null;
  authenticated: boolean;
  hasPassword: boolean;
}

/** Diary page（日记：记录 / 回顾 两个子页，ADR-0007） */
export interface DiaryFragment {
  fid: string;
  time: string;                 // HH:MM
  kind: "text" | "photo";
  text: string;                 // 文字内容，或图片备注
  image_url: string | null;     // 可直接用于 <img src>（仅 photo）
}

export interface DiaryEntry {
  date: string;                 // YYYY-MM-DD
  state: "raw" | "summarized" | "empty";
  fragments: DiaryFragment[];
  /** 成品 md（图片引用已被后端重写为 /api/preview/raw URL） */
  content: string;
  /** 当日城市（md 标题 📍city） */
  city: string;
}

export interface DiaryViewState {
  tab: "record" | "review";
  /** 服务器本地今天（记录页的录入归属日） */
  today: string;
  todayEntry: DiaryEntry | null;
  recordLoading: boolean;
  submitting: boolean;
  reviewDate: string;
  reviewEntry: DiaryEntry | null;
  reviewLoading: boolean;
  /** 日历打点面板：当前展示月份 + 该月有内容的日期 */
  calendarMonth: string;        // YYYY-MM
  calendarDates: string[];
  calendarOpen: boolean;
  /** 城市选择对话框（录入时当天无城市则弹） */
  cityDialogOpen: boolean;
  error: string | null;
}

export interface AppState {
  view: ViewId;
  auth: AuthState;
  search: SearchViewState;
  chat: ChatViewState;
  /** 详情推入栈（移动端整页推入） */
  detailStack: SearchHit[];
  /** 跨视图会话加载请求（search-view ↔ chat-view） */
  pendingSession: Session | null;
  /** 跨视图技能对话发送请求（files 工具箱 → chat-view 自动新建会话并发送） */
  pendingSkillChat: PendingSkillChat | null;
  /** 设置页待聚焦 tab（ADR-0034 视觉路由）：chat 页「前往设置」写入 */
  pendingSettingsTab: "ai" | "search" | "network" | "mcp" | "skills" | "employees" | null;
  status: SystemStatus | null;
  watcher: WatcherStatus | null;   // 来自 SSE /api/watch/events 的 status 快照
  /** Git 同步状态（SSE status 快照 / /api/status 携带；null = 未注册） */
  syncStatus: GitSyncStatus | null;
  /** 近期文件变化（SSE status 快照携带，watch-changes-dialog 展示） */
  watchRecentChanges: WatchChange[];
  reindex: ReindexState;
  error: string | null;
  settings: SettingsViewState;
  files: FileExplorerViewState;
  diary: DiaryViewState;
}
