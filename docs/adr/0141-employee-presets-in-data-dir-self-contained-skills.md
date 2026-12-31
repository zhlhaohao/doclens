# 员工预置移至全局数据目录作为唯一来源；技能随预置自包含直接加载，取消拷贝同步

---
status: accepted
date: 2026-12-31
---

ADR-0135 把预置放进包内 `doclens/employee_presets/` 并在「新增员工」时把预置技能覆盖复制到 `employee_skills/`。
实践暴露两个维护问题：
1. 技能被拆成「预置模板 `skills/`」与「运行时 `employee_skills/`」两份拷贝，改预置技能与运行时技能容易漂移；
   扁平共享池里技能归属不明，且用户手改公共池会被下次重加无提示覆盖。
2. 预置随包走就必须进 `site-packages`，用户想自定义预置模板得改包目录；pip 自更新也会重置包内改动。

核对现有预置技能引用发现：**跨预置共享技能只有 `matplotlib-charts`（researcher 与 paperbanana 各存一份完全相同的副本）**；
多实例共享（6 只工蜂共用 `general-work` / `review-general`）本就来自**同一个预置目录**。因此不需要公共池承担多实例共享。

## 决策

1. **运行时预置唯一来源 = 全局数据目录**：`presets_dir()` 固定返回 `get_global_cortex_dir() / "employee_presets"`
   （发行版 `~/.doclens/employee_presets/`，开发 `~/.cortex/employee_presets/`），不再读取包内目录、不回退 `site-packages`。
2. **取消随包分发**：`doclens/employee_presets/` 移至仓库根 `employee_presets/`（母本），`pyproject.toml` 的
   `package-data` 移除 `employee_presets/**/*`。母本通过人工/脚本拷贝初始化到数据目录；仓库代码**不自动覆盖**数据目录的预置（保护用户修改）。
3. **技能随预置自包含、不复制**：`create_from_preset` 不再写 `employee_skills/`，只展开 `@prompt.md`/`@review.md`
   并写入员工库。技能唯一实体在 `<数据目录>/employee_presets/<预置>/skills/` 内；改这里的 `SKILL.md` 即时影响引用它的在册员工。
4. **运行时聚合加载（`_PresetSkillsLoader`）**：只加载 `employee_presets/*/skills`（即 `presets_dir()` 作为根扫描），同名**先者胜**。
   **存量迁移（2026-12-31 完成）**：曾短暂保留 `employee_skills/` 只读回退；随后把两份员工库的全部在册员工先删再从预置重建（原配置逐字段回填、JSON 零差异），
   并把历史自定义 `test-plan` / `review-test-plan` 归入新增的 `test-planner` 预置。现已彻底删除 `employee_skills/` 回退代码，技能唯一来源 = 预置目录。
5. **前端文案同步**：设置页新增员工对话框不再提示「覆盖技能」，改为「技能直接使用预置目录内的文件，不复制」。

## 后果与取舍

- **新增员工与预置目录解耦程度降低**：在册员工依赖数据目录里预置的 `skills/` 目录持续存在；删掉某预置目录里的技能会让引用它的员工 `skills_missing`（删除整个预置目录亦同）。这比「删员工连带删公共池技能」可控，但运维上需知「技能在预置目录里维护」。
- **同名冲突**：不同预置若放同名但内容不同的技能，目录名靠前者胜（SkillLoader 打 warning）；当前 28 个预置仅 `matplotlib-charts` 重名且内容一致，无实际冲突。
- **多实例升级不再自动到发行版**：pip 升级不再把新预置送到 `site-packages`（本来也不再读）。预置迭代通过更新仓库根 `employee_presets/` 母本并同步到数据目录完成。
- 修改 ADR-0135 §1、§2 及后果中的相关条目；`employee_skills/` 目录彻底废弃。

## 关联

- 修订 ADR-0135（§1 随包分发、§2 新增覆盖技能作废）
- 关联 ADR-0134（工蜂多实例共享同一预置技能）
