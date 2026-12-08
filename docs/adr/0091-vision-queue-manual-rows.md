# ADR-0091: vision_queue 的 `manual` 行永不被覆盖（AP-50）

- 状态：已接受
- 日期：2026-12-08（**补记**——机制落地于 2026-10，本篇事后记录）
- 关联决议：ADR-0085（vision 图像解析索引）、ADR-0009（vision 结果写回图像元数据）

> **为什么补记**：这是一条**数据保护约束**——用户手写备注不得被 AI 结果覆盖。
> 「AP-50」这个编号在 `docs/` 下零命中（只存在于代码注释），ADR-0085 也没有 manual 条款。
> 这类「用户数据 > 缓存」的边界最容易在重构中被破坏。

## 背景

`vision_queue` 表里 `model='manual'` 的行是**用户手动写的备注**（不是 AI 解析结果）。

风险场景：图像文件变更（移动、改名、改内容）时 `vision_enqueue` 会把行重置为 `pending`，
worker 随后用 AI 结果整篇覆盖——**用户手写内容被无声抹掉**。

## 决策

### 1. `vision_enqueue` 的 `WHERE model != 'manual'` 守卫

`treesearch/fts.py:755-775`：

```sql
INSERT INTO vision_queue (...) VALUES (?, ?, 'pending', 0, '', '', ?)
ON CONFLICT(source_path) DO UPDATE SET
    rel_path = excluded.rel_path, status = 'pending', attempts = 0, ...
    WHERE vision_queue.model != 'manual'
```

注释（:758-761）：

> `model='manual'` 的行（用户手动备注）不是「文件变更」，不得被拉回 pending——
> 否则 worker 会用 AI 结果整篇覆盖用户手写内容（**AP-50**）。
> 手动备注的生命周期由 `set_manual_note` 显式管理。

即：**文件变更 ≠ 备注失效**。manual 行的生命周期只由 `set_manual_note` 显式控制。

### 2. 三处消费路径都跳过 manual

`fts.py:755-857`：`manual` 行永不被 `enqueue` / `clear` / `next_pending` 拉回。

### 3. `vision_requeue`：模型 tag 变化时 done + failed 均重置

`fts.py:844-857`：换视觉模型或 prompt 版本后，已完成与失败的行都要重跑（缓存失效）——
但 manual 行仍不受影响。

### 4. manual 备注不参与版本过期校验

`parsers/image_metadata.py:140-143`：`manual` 备注**不参与**版本过期校验
（AI 结果的 model/prompt tag 变了要重跑，手写备注没有版本概念）。

### 5. 载体与标记

`parsers/image_metadata.py:39-43,197-317`：

- JPEG → EXIF `XPComment`（0x9C9C，UTF-16LE）；
- PNG → `iTXt`；WebP → XMP；
- payload 末尾带元数据标记 `<!--doclens model={model_tag} prompt={prompt_version}-->`（:42）——
  HTML 注释，markdown 不渲染、Windows 备注可见但不喧宾夺主（:41）。

## 后果

- **用户手写备注是最高优先级数据**：任何自动流程（文件变更、模型切换、force 重建）都不得覆盖。
- **`model='manual'` 是数据语义而非缓存标记**——重构时不得把它当普通缓存行处理。
- **手动备注的删除只能显式操作**（`set_manual_note` 生命周期管理），
  意味着「删掉备注」需要用户主动做，不会被任何后台流程代劳。
- **标记格式含宿主名**：`<!--doclens` 是**已写回图像的持久化格式**，改动会破坏存量图片的兼容性
  （详见 ADR-0096「引擎内宿主名」）。
- **验证**：`tests/test_vision_manual_note.py`（manual 备注不被覆盖）、
  `tests/test_image_metadata.py`、`tests/test_image_fingerprint_injection.py`、
  `tests/test_writeback_observability.py`。
