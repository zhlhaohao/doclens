# ADR-0123: 前端架构骨架——hash 路由唯一真相源、keep-alive 惰性挂载、极简 store

- 状态：已接受
- 日期：2026-12-08（**补记**——架构分批落地，本篇事后记录）
- 关联决议：ADR-0109/0110/0111（样式与层叠）、ADR-0124（登录态与守卫）、ADR-0030（diary 显隐）、ADR-0043（热切换遮罩）

> **为什么补记**：这是**所有前端决策的地基**——Lit 无路由库、无状态库，自写 hash 路由 + 极简 store +
> ReactiveController capability-check。它只存在于 CLAUDE.md:132-140。
> 其中三条是**踩过坑的结论**：`[hidden]` 须 `!important`、`subscribeSelector` 严格 `!==`、
> 首次访问才挂载。

## 决策

### 1. 不引路由库/状态库：hash 路由 + 自写 store

**路由**（`src/router/router.ts:1-12`）：

- **URL（hash）是 view 的唯一真相源**——`actions.setView` **只许 router 调用**；
- `init()` 用 `replaceState` 规范化；`navigate()` 写 hash，由 `hashchange` 回写 store；
- 新视图必须在 `route-map.ts` 注册（:1-4,22,29-33），默认视图 `search`；
  `parseHash` 只取 `?` 前首段，为将来的 query 留余地；
- **navigate 兜底**（:98-103）：hash 未变但 `store.view` 漂移时直接同步——
  防「点当前 tab 无响应」；
- `settings` / `login` **不算主视图**，`lastMainView` 是设置页「关闭」的返回目标（:19-24）。

**状态**（`src/state/store.ts:1-5`）：基于 `EventTarget` + 订阅模式，
「不引入 Redux/Zustand」。`setState` 浅合并后通知全部监听者（:135-143）。
**17 个 slice**（:41-122）：view / auth / search / chat / detailStack / pendingSession /
pendingSkillChat / pendingSettingsTab / status / watcher / syncStatus / watchRecentChanges /
reindex / error / settings / files / diary。

### 2. `subscribeSelector` 是严格 `!==`（最易误用的契约）

`store.ts:146-155`：

```ts
subscribeSelector<T>(selector: Selector<T>, cb: (slice: T) => void): () => void {
  let last = selector(this.state);
  return this.subscribe((state) => {
    const next = selector(state);
    if (next !== last) { last = next; cb(next); }
  });
}
```

**陷阱**：selector 返回**新对象或新数组**时，每次通知都会触发回调（引用每次都不同）。
组合字段必须**派生成原始字符串 key**（`session-persistence.ts:21-23` 有对应注释）。

### 3. keep-alive：首次访问才挂载 + `[hidden] !important`

`src/app.ts:66-69,107-109,119-125,272-283`：

- **惰性挂载**：`willUpdate` 里首次访问某 view 才加入 `_mountedViews` 集合
  ——注释：「未访问的 view 不触发其 `connectedCallback` 副作用」；
- 之后**常驻 DOM**，用 `[hidden]` 切换显隐，**view 实例不销毁** →
  本地状态（预览内容 / 滚动位置 / 草稿）保留；
- **`[hidden]` 必须 `!important`**（:66-69 注释）：
  「各 view 自身 `:host { display:flex }` 与 UA `[hidden]{display:none}` **特异度相同**会覆盖掉 hidden，
  这里用 `!important` 压住」。

### 4. 视图装配与显隐

`src/app.ts:112-117,285-305`：

- `activity-bar` / `tab-bar` 共用 `NAV_ITEMS`（`utils/nav.ts:1-27`），显隐靠 CSS 变量 `--cortex-show-*`；
- **登录页全屏独占**：不渲染 app-bar / activity-bar / tab-bar / reindex-dialog，
  `login` 也不进挂载集合；
- `settings` 时隐藏底部 tab-bar（移动端）；
- 下拉刷新是**全局手势控制器**挂在 `cortex-app` 上（ADR-0130）。

### 5. `settings scope` 不进 URL

`app.ts:264-267`：注释「用户已确认『仅 tab 子路径』」。
且 `setSettingsScope` **已是空实现**（`store.ts:257-259`：「local config disabled, scope is always global」）。
待聚焦 tab 走 `pendingSettingsTab`，设置页首渲染消费后自清（`store.ts:68`）。

### 6. 会话记忆：「选择而非内容」

`src/utils/session-memory.ts:1-11`：

- 只存**目录 / 选中 / 会话 id / 关键词 / 子 tab / 日期**——内容由用户再点；
- 存储形态：单 JSON 读改写浅合并 + **逐字段类型校验**，损坏或非法返回空，写失败静默；
- 上限：选中路径 100 条、字符串 4096（:15-17,36-45,47-112）；
- `reviewDate` 须真实日历日且不晚于今天。

### 7. 恢复只跑一次 + 恢复的不对称

`src/state/session-persistence.ts:67-76,98` + `app.ts:132-136`：

- **模块级 `restored` 标志**防 login 重挂载 / HMR 重放；
- 恢复**先于** `router.init`；上次 view 作 hash 为空时的 fallback（**URL 显式 hash 优先**）；
- **不对称**（:69-72,88-97）：search 只恢复 query（state 保持 initial，提交才搜）；
  diary 的 record **不恢复日期**，由 `_init` 现算昨天——防陈旧日期；
- `settings` / `login` 不写不清 view 记忆（:26-32）；
- **外部浏览态不持久化，但用根目录覆盖旧记忆**（:37-46,78-86）——防旧绝对路径残留（ADR-0049 前端侧）。

### 8. 最近技能：只记显式点选

`src/state/recent-skills.ts:1-14,53-58`（ADR-0016 §2 部分覆盖）：

- **只记用户显式点选**，AI 自主 `load_skill` **不记**；
- 缓存上限 10、菜单展示 3——多出的 7 条给失效条目留恢复空间；**失效条目不清缓存**；
- `localStorage` 不可用回落内存态；**内容损坏则返回空、不回落**（内存态只兜「存储不可用」）。

## 后果

- **URL 唯一真相源**：view 状态可分享/可后退；代价是 `setView` 必须只由 router 调用（易被组件误用）。
- **keep-alive 保留本地状态**：切 view 不丢草稿/滚动位置；代价是 DOM 常驻（内存）+
  `[hidden]` 必须 `!important`（易被当冗余删掉）。
- **`subscribeSelector` 严格 `!==`** 是最易误用的契约：返回新对象会每次触发——
  新增 selector 时必须返回原始值或稳定引用。
- **17 个 slice 在单 store**：无 reducer 分层，slice 增多后 `setState` 浅合并是唯一约束。
- **验证**：`tests/router.spec.ts`、`tests/store-*.spec.ts`（6 个）、`tests/session-persistence.spec.ts`、
  `tests/session-memory.spec.ts`、`tests/recent-skills.spec.ts`。
  **keep-alive 的 `[hidden] !important` 与 `subscribeSelector` 误用无守卫测试**。
