# ADR-0120: 技能部署与安装——zip bomb 双上限、换名原子性、删除顺序（AP-38）

- 状态：已接受
- 日期：2026-12-08（**补记**——机制分批落地，本篇事后记录）
- 关联决议：ADR-0015（技能管理 sidecar）、ADR-0041（深读前缀路由）、ADR-0078（技能发现与热重载）

> **为什么补记**：ADR-0015 覆盖了 sidecar 可变状态与「两段式确认」，
> 但**安装的三个安全/可靠性机制**——zip bomb 双上限（AP-38）、暂存+换名原子性、
> 删除时「先删盘再改 sidecar」——零 ADR。它们各带事故背景。

## 决策

### 1. 安装上限：压缩包 + 解压后 + 条目数三重（AP-38）

`doclens/skills_installer.py:28-33`：

| 上限 | 值 | 防什么 |
|---|---|---|
| `_MAX_ZIP_BYTES` | 50 MB | 恶意/误传大 repo |
| `_MAX_UNCOMPRESSED_BYTES` | **200 MB** | **zip bomb** |
| `_MAX_ARCHIVE_ENTRIES` | **5000** | `namelist` 内存膨胀 |

注释（:29-31）写明为什么需要解压侧上限：

> 解压侧上限（AP-38）：**只限压缩包大小挡不住 zip bomb——50MB 可解出数十 GB**，
> 且 preview 与 install 共用本模块，**一次「预览」就能打爆内存**。

即：预览端点也会解压，所以上限必须在共享模块里，不能只保护安装路径。

`_HTTP_TIMEOUT = 30`、UA `doclens-skill-installer`。

### 2. 安装原子性：暂存目录 + 换名上线 + 失败回滚（AP-38）

`skills_installer.py:225-255`：

> 暂存 + 换名（AP-38）：旧实现先 `rmtree(target)` 再逐文件 `write_bytes`——
> 现在：全部写进暂存目录 → 逐个换名上线；**任一步失败回滚已换名的目录**。

流程：

1. 冲突校验（同名 / 同源）；
2. 全部文件写进暂存目录 `group_dir / f"{name}{swap_token}"`（:244-245）；
3. `staging.rename(target)` 换名上线（:255）；
4. 任一步失败 → 逆序回滚；
5. **磁盘就位后才写 sidecar**（:202 docstring：「下载 → 冲突校验 → 落盘 → sidecar 记来源」）。

**为什么磁盘先于 sidecar**：sidecar 记录「已安装」状态——
若先写 sidecar 再落盘失败，会留下「sidecar 说有、磁盘没有」的悬挂状态。

### 3. 落点结构与同名规则

`skills_installer.py:201-241`：

- 落点 `skills_dir/<repo名>/<技能名>/`（按 repo 分组）；
- **外部技能同名 = 覆盖更新**（sidecar 中该名的用户设置**保留不冲**，:8）；
- **同源重装**（sidecar `source_url` 相同）会撤除旧平铺目录；
- **跨 repo 同名不覆盖**（不同来源的同名技能共存，靠 `name` 冲突先者胜，ADR-0078 §2）。

### 4. 删除顺序：先删盘再改 sidecar（AP-38）

`doclens/web_v2/api/skills.py:268-274`：

> 先删盘再改 sidecar（AP-38）。**Windows 上 rmtree 因文件占用失败是常态**：

失败报 **409 `SKILL_DELETE_FAILED`**（「无法删除技能目录（可能被占用）」）。

**为什么先删盘**：若先改 sidecar 再删盘失败，会留下「sidecar 说已删、磁盘还在」——
下次部署时该目录会被当作有效技能（`skills_deploy` 不删目标侧多余文件）。
反之先删盘失败时 sidecar 未改，状态一致。

### 5. 部署：整目录覆盖，不删目标侧多余文件

`skills_deploy.py:43-84`（ADR-0015 已覆盖覆盖策略，此处补细节）：

- 启动**强制覆盖**内置技能（`copytree(dirs_exist_ok=True)`）；
- 保持包内相对结构；
- **不删目标侧多余文件**——用户自建文件不被部署清掉；
- 跳过 `deleted` 与 `~` 墓碑目录。

### 6. `builtin_model_only_names`：管理面全隐

`skills_config.py:91-98`：`user-invocable: false` 的内置技能对**管理面全隐**，
PATCH / restore 返回 404。

**为什么**（配合 ADR-0078 §5 的框架 fail-open）：框架侧 `user-invocable` 是宽松 fail-open
（解析失败当 true），管理 API 必须**严格拒识**——避免用户「停用」一个本就不该出现在管理页的技能。

### 7. sidecar 读取无缓存

`skills_config.py:131-140`：每次读都整文件解析（无缓存）；
只有 `_builtin_skills` 有 `lru_cache`（:61-74）。
**取舍**：sidecar 是可变状态且体量小，缓存会带来「改了不生效」的风险。

### 8. 手动重扫端点

`api/skills.py:302-310`：`POST /skills/refresh` 手动触发 rescan——
ADR-0015 §7 的端点清单未列此端点。

## 后果

- **zip bomb 三重上限**：50MB 压缩包可解出数十 GB，故必须有解压后上限 + 条目数上限。
- **预览端点也受保护**：因为 preview 与 install 共用解压模块。
- **原子性避免半成品技能**：旧实现 `rmtree` 后逐文件写，中途失败会留下不完整技能目录
  （而 `SkillLoader` 会扫到它——ADR-0078 的损坏自愈机制会沿用旧内容，但首次安装没有旧内容）。
- **删除的 409 是常态**：Windows 文件占用导致删不掉，用户需关闭占用后重试。
- **部署不删多余文件**：用户自建文件安全，但目标侧可能累积历史残留（靠 `deleted` 墓碑与手动清理）。
- **验证**：`tests/test_skill_vendor_dirs.py`（`TestInstallerGrouping` / `TestDeployRecursion` /
  `TestNestedDelete` / `TestAssetDeployment` / `TestInstallAtomicity` / `TestDecompressionLimits` /
  `TestDeleteOrdering`）、`tests/test_skills_config.py`、`tests/test_skill_hot_reload.py`。
