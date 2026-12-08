# ADR-0078: 技能发现与惰性热重载——软链跟随、同名先者胜、签名 diff、路由层隔断

- 状态：已接受
- 日期：2026-12-08（**补记**——机制分批落地于 2026-09~11，本篇事后记录）
- 关联决议：ADR-0015（技能管理 sidecar——`disabled` 路由隔断的宿主侧）、ADR-0041（`_bookskill_` 前缀路由）、ADR-0081（前缀缓存保护——清单只放 description）

> **为什么补记**：`tests/` 下有 6 份技能专项测试（`test_skill_hot_reload` / `test_skill_base_dir` /
> `test_skill_body_cache_drift` / `test_skill_symlink_registration` / `test_skill_user_invocable` / `test_skill_vendor_dirs`），
> 覆盖的是「软链跟随 + 防环 + 签名 diff 热重载 + 同名先者胜 + 占位符替换 + fail-open」这一整套决策——
> 而 ADR-0015 只覆盖宿主侧 sidecar 与 `disabled`，ADR-0041 明确否决了给框架加宿主专属字段。

## 背景

技能（SKILL.md）是 **prompt 注入而非可调用工具**，两段式消费：

- 稳定部分：`SkillLoader.descriptions()` 清单包 `<system-reminder>` 注入（`streaming/runner.py:513-521`）；
- 按需部分：模型调 `load_skill(name)` 工具，返回 `<skill>` XML 注入对话尾部（`runner.py:588-619`）。

由此产生四个需求：

1. 用户在文件系统里改技能（编辑、新增、删除、软链挂载）后**无需重启应用**即可生效；
2. 技能目录常通过软链组织（多仓库共享、worktree 复用），`Path.rglob` 不跟随软链会漏扫；
3. 多个来源可能提供同名技能，必须有确定的胜出规则且可诊断；
4. 技能正文里要能引用「技能自己的目录」——宿主不做 chdir，bash cwd 仍是工作目录。

## 决策

### 1. 递归发现跟随目录软链 + realpath 集合防环

`iter_skill_files(root)`（`skills/skill_loader.py:71-101`，模块级公共函数，宿主统一走它）：

- `os.walk(root, followlinks=True)`（:93）——注释点明「Path.rglob 不跟随」（:68-70）；
- `dirnames.sort()` 保证同层确定序（:95）；
- **realpath 集合防环**：同一真实目录只访问一次（:84-101，`seen_real.add(_real(root))` :92）——
  软链成环时截断而非无限递归。

### 2. 同名冲突：先者胜 + 告警 + 败者不入签名

`if name in skills: warning; continue`（:206-213）。
docstring 写明理由：「sorted 路径序靠前者保留……静默覆盖不可诊断」（:171-172）。
**败者文件不记签名**——否则热重载会把败者的改动当成「新增技能」重新参与竞争。

### 3. 惰性热重载：(mtime, size) 签名 diff + 2s 节流 + 只在 descriptions() 触发

- `STALE_CHECK_MIN_INTERVAL = 2.0`（:46）；`_maybe_stale()` 节流 + 签名 diff 才 rescan（:244-257）；
- `_stat_signature()` 取 `(st_mtime, st_size)`（:259-280）；
- **触发时机仅 `descriptions()` 入口**——它是「每轮对话唯一读点」（:247、:313）；
- `load()` 是纯内存读，不触发检查（:359）；**轮内一致性 = 轮首快照**（:122-125）——
  一轮之内技能内容不变，避免同一轮里前半用旧 body 后半用新 body；
- 容错：读失败**沿用旧内容且不记签名**——下轮 diff 会把它当「新增」自愈（:187-195、:174-175）；无锁、幂等（:176-177）。

### 4. `${CLAUDE_SKILL_DIR}` 占位符 + Base directory 首行注入

- 常量 `SKILL_DIR_PLACEHOLDER`（:49）；
- frontmatter 值在**解析期**替换（正斜杠归一，:214-224）——`allowed-tools` 之类要指向技能目录的字段；
- 正文在 `load()` 时替换（:365）；
- `body = f"Base directory for this skill: {base_dir}\n\n{body}"` 再包 `<skill name=...>`（:364-367）；
- 理由：宿主不做 chdir，bash cwd 仍是工作目录（:346-349）。

### 5. `user-invocable` 宽松 fail-open

`_USER_INVOCABLE_FALSE = {false, 0, no, off}`（:52），`_parse_user_invocable`（:55-59）。
理由：「false 是强隐藏后果，错向可见更安全」（:30-31）——解析失败/未知值一律当作 true。
`is_user_invocable(name)` 是**展示层谓词**（:290-298），不影响模型感知面。

### 6. `disabled` 只做路由层隔断

「只做路由层隔断：`descriptions()` 剔除，`load()` 不受影响」（:117-120）。
`set_disabled` **原位更新**（:282-284）——注释：换新实例会让工具读到旧状态（:119-120）。
`disabled` **不是** frontmatter 字段，而是构造参数/宿主注入（:131、:143、:153）——
这正是 ADR-0041 否决「给 skill_loader 加宿主专属字段」后收敛的形态：框架只提供中性机制。

### 7. `descriptions()` 恒输出技能根目录事实

除每技能 `- {name}: {desc} → 调用 load_skill("{n}")`（:315-319）外，
**技能根目录事实恒输出（含空清单）**（:307-308、:320-325），可选 data_dir / logs_dir 事实（:326-339）——
让模型知道技能装在哪、临时文件该往哪写。

### 8. 技能访问状态：`SkillAccessState` 按 session 记录已加载技能

`skills/access_state.py`：`_current_session_id` ContextVar（:15-17）+ `SkillAccessState`
（`dict[session_id, set[skill_name]]` + 锁，:35-40）；`mark_loaded_if_known` 只在 body 非空且不以 `Error:` 开头时标记（:71-85）。

**消费者已迁移**：docstring 仍写「供工具门禁使用」，但 KB/grep 门禁已删除——
`doclens/kb_tools.py:166` 与 `doclens/grep_tools.py:74` 均注明「历史参数，KB 门禁删除后仅占位」。
实际消费是：
- 写：`tools/registry.py:104-107`（load_skill handler）、`doclens/web_v2/employee_runner.py:1597-1606`（内部技能）；
- 读：`streaming/runner.py:597-606`（每轮按 `<loaded-skill name>` marker 去重重注入 skill body）、
  `doclens/web_v2/api/chat.py:257-260`（TurnContext 的 `_loaded_skills`）；
- 清：`doclens/agent_integration.py:864-866`（`/clear` 同步清空）。

## 技能目录的来源与口径（现状）

| 用途 | 路径 | 位置 |
|---|---|---|
| 运行时技能根（GUI/TUI） | `<全局数据目录>/skills` | `agent_integration.py:330`、`web_v2/api/skills.py:49-50` |
| 发行包内置源 | `Path(__file__).parent / "skills"` | `skills_deploy.py:20`、`skills_config.py:69` |
| 外部安装落点 | `skills_dir/<repo名>/<技能名>/` | `skills_installer.py:201-223` |
| 内部技能库（数字员工） | `<全局数据目录>/employee_skills`（`auto_refresh=False`） | `employees_store.py:92-97`、`employee_runner.py:980-985` |
| planify 自身默认 | `workdir / "skills"` | `core/config.py:212`、`core/runtime.py:81-83` |
| planify CLI | `workdir / ".planify/skills"`（**与 config 口径不一致**） | `cli.py:265` |

loader 构造在部署之后（`agent_integration.py:372-386`）；首启从包内拷贝（仅当不存在，`doclens/config.py:631-635`）；
sidecar 可变状态在 `skills_config.py`（`_SCHEMA_VERSION=1` :25、`is_book_skill` :37、`disabled_names` :199、
`deleted_names` :218、`book_skill_names` :225）；热生效契约见 `web_v2/api/skills.py:15-17`、`_hot_apply` :60-74。

## 后果

- **改技能文件下一轮自动生效**，无需重启——CLAUDE.md「Skill 维护」一节的 `cp -r` 同步纪律即建立在此机制上。
- **软链组织的技能库可用**（worktree 复用、多仓库共享），代价是需要 realpath 防环。
- **同名冲突可诊断**：告警 + 确定序，不会静默覆盖；败者不入签名避免热重载抖动。
- **轮内一致**：一轮对话内技能内容固定，避免同一轮前后半不一致。
- **待修不一致**：`planify/cli.py:265` 用 `workdir/.planify/skills` 而 `core/config.py:212` / `runtime.py:81` 用 `workdir/skills`。
- **验证**：
  - `tests/test_skill_hot_reload.py`：修改生效 / 新增出现 / 删除消失 / 损坏文件保留旧内容 / 损坏自愈 /
    `load()` 纯内存不检查 / 节流跳过 / `auto_refresh=False` / disabled 跨 rescan 存活;
  - `tests/test_skill_symlink_registration.py`：顶层/嵌套软链目录、软链 SKILL.md、**软链环截断不无限**、
    同一真实目录跨链接只访问一次、热重载看见软链改动、遍历确定序;
  - `tests/test_skill_vendor_dirs.py`：嵌套技能身份取 meta name、缺省回退叶子目录、扁平与嵌套共存、
    **冲突先者胜并告警、败者不入签名**、热重载覆盖嵌套;
  - `tests/test_skill_base_dir.py`：首行 header 在 `<skill>` 内、相对引用不动、占位符正斜杠替换、
    无占位符不动、未知技能报错不变、frontmatter 解析期替换;
  - `tests/test_skill_user_invocable.py`：false 家族 / fail-open 值 / 默认 true / 模型面不受影响 /
    工具箱排除 model-only / 管理页排序 / Patch-Restore-Delete 守卫 / TUI 不注册为斜杠;
  - `tests/test_skills_config.py`：`TestSkillLoaderDisabled`（descriptions 过滤而 load 不受影响 /
    rescan 与 set_disabled 原位 / 全禁用显示无技能）、`TestDirFacts`。
