# 派活会话归属呈现

---
status: accepted
---

主会话经 `employee-orchestrator` 技能派发工作后，每个派活是独立会话（ADR-0067）。归属关系此前已持久化在派活 `start` 事件的 `origin_scope="session:<主会话id>"` 与 `request_id` 中，但 UI 只把它表现为一条普通 `dispatch_employee` 工具调用与历史列表里一条孤立会话，用户无法在两端之间建立关联。

采用**事件派生的双向轻量锚点**，不引入 `parent_id` 列：会话仍是平级一等实体，派活会话可独立加星、复制、导出；归属只作为投影附加在会话列表与详情响应上。

- **主会话内派活卡**：`dispatch_employee / get_assignment / wait_assignment / stop_assignment` 四个编排工具步骤不再进入通用思考过程，而是按 `assignment_id` 聚合为一张卡片（员工名、任务摘要、`request_id`、实时结局）。卡片数据完全来自既有 tool_result，历史回放零额外请求；进行中卡片由前端每 5 秒轮询新端点 `GET /api/assignments/{id}` 刷新，「停止」走 `POST /api/assignments/{id}/stop`。点击卡片跳转派活会话。
- **派活会话内来源面包屑**：员工条左侧显示「来源主会话标题 › request_id」，点击跳回主会话；来源已删除时灰化禁用。非主会话来源（`http:` / `mcp:` 作用域）不显示面包屑。
- **历史列表折叠子行**：有归属且未加星的派活会话不再平铺，折叠为主会话条目下可展开的子行组。加星派活会话维持平铺（独立入口逃生门）；父会话不在本页时同样维持平铺，不丢记录。投影只按本页 items 取事件（`open_event_payloads_for` 批量单查询），无 N+1。
- **导出不连带**：导出主会话只含主会话自身条目，不打包派活会话。派活卡上的 `assignment_id` 在导入实例中可能无对应会话，跳转时提示「派活会话不存在或已删除」。派活会话需要转移时单独导出。
- **删除主会话**：级联停止其进行中的派活（避免无编排者的派活继续消耗 token），但保留派活会话本身（产物可能已被引用）；其面包屑显示「来源已删除」。清空历史同理先停止全部进行中派活再批量删除，加星会话保护语义不变。

## Considered Options

- **真子会话 / 树形 `parent_id` 列**：语义最强，但 fork、星标、导出、回退全部要处理父子关系，而收益主要在列表呈现；派活会话本身已是完整会话（含评审回合），不值得动模型。
- **只在派活会话上标记员工身份**：不解决「属于谁」，主会话里仍是不可点击的 JSON，用户核心困惑未解。
- **导出连带派活会话**：用户裁决不连带——主会话导出保持单会话语义（ADR-0038），跨实例链接失效以显式提示处理，优于隐式打包多个会话改变导出文件结构。
- **删除主会话时保留进行中派活继续跑**：派活失去编排者与等待者，结局无人消费且持续消耗预算，故级联停止；会话与产物保留可审计。

## Consequences

### 查询代价与索引（2026-12-07）

不设 `parent_id` 对当前场景是对的：来源有三种形态（`session:` / `http:` / `mcp:`），单列 `parent_id` 表达不了后两种；关系在创建时定下且永不变，无重挂、无级联删；写入点与幂等键是同一个事件。代价落在**查询**而不是模型：`find_event_by_payload` / `sessions_with_open_event` 都是 `json_extract` 全表扫描，且 `running_for_origin` 每个主会话回合结束都会调。

修法是表达式索引：`idx_items_origin (json_extract(payload,'$.origin_scope'), kind)` + `idx_items_kind (kind)`。20 万行实测，归属反查 60–104 ms → 0.009 ms，进行中派活查询 70–113 ms → 2.5 ms。

**踩坑**：只加 `origin_scope` 索引时 `sessions_with_open_event` 反而更慢（70 → 114 ms）——该查询的驱动条件是 `kind`，而表达式索引首列是 `origin_scope`，没有首列等值条件就用不上第二列，所以 `kind` 必须单独建索引。守卫 `test_origin_lookup_queries_use_indexes_not_full_scan`（`tests/test_turn_extensions.py`）断言 `EXPLAIN QUERY PLAN`，而不是断言索引存在。

**否决**：给查询加 `origin_scope IS NOT NULL` 强行走索引——会往中性存储层塞领域假设并改变语义，SQL 保持原样。

**尚未做**：列表投影跨页时 `origin_title` 缺失（只在父会话同页时补）、`running_for_origin` 的 N+1、跨页折叠失效。

**真正需要 `parent_id` 的信号**：按主会话分页反查全部派活、子会话权限继承、来源类型收敛为一种、折叠与面包屑要跨页工作。出现其中之一时重新评估。
