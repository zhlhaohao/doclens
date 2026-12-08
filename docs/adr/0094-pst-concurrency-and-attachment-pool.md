# ADR-0094: PST 并发限流（=1）与附件线程池取舍

- 状态：已接受
- 日期：2026-12-08（**补记**——机制分批落地，本篇事后记录）
- 关联决议：ADR-0002（PST 邮件解析索引）、ADR-0005（PST 预览增强）

> **为什么补记**：0002 讲解析路线（Go sidecar）、0005 讲附件落盘，但**限流与线程池的取舍**
> ——「为什么 PST 只能串行」「为什么附件用线程池而非进程池」——从未成篇。
> 这两个决策都来自真实崩溃/权衡，注释是唯一载体。

## 决策

### 1. PST 单独信号量 `max_pst_concurrency = 1`

`treesearch/config.py:85-88` + `indexer.py:1824-1842`。

**执行顺序**：先过 PST 门（信号量），再过通用并发门。
即 PST 文件**全局串行**——同一时刻只解析一个 PST，即使通用并发度更高。

理由（注释）：sidecar 崩溃 `exit 0xC000013A`（Windows 控制台关闭信号）——
多 PST 并发触发 sidecar 崩溃。

### 2. 附件解析：独立线程池 max 2 + 60s 超时

`treesearch/parsers/pst_parser.py:66-70,135-155`。

- 线程池上限 **2**（比通用并发低）；
- 单附件 **60s 超时**；
- **权衡不用进程池**：注释明确「线程不可杀」——线程池无法强制终止卡死的解析，
  但进程池会带来 sidecar/子进程管理成本与 Windows 上的句柄问题；
  60s 超时 + 线程不可杀是「宁可留一个僵线程，不引入进程管理复杂度」的取舍。

### 3. sidecar 定位：env 优先于包内

`pst_parser.py:77-95`：

1. `TREESEARCH_PST_EXTRACT` env（开发/调试用，可指向自编译版本）；
2. 包内 `treesearch/_bin/pst-extract.exe`（发行默认）。

sidecar 源码在 `tools/pst-extract/main.go`（Go），编译产物 `treesearch/_bin/pst-extract.exe`
（10.4MB，已 git 跟踪）——**不是 `rust/` 的产物**（见 ADR-0096）。

### 4. 部分成功优于 0 文档

`pst_parser.py:702-716`：sidecar 崩溃但已产出部分邮件 → **返回已有结果**，
不把整批丢掉。注释：「部分成功优于 0 文档」。

### 5. 附件落盘与正文并入的分工

- 全部 ≤100MB 附件落盘 `pst_attachments/<doc_hash>/<entry_id>/`（`pst_attachment_store.py:5-10,56-65`，
  邮件内重名 `_2` 去重）；
- **白名单格式才并入正文**（`pst_parser.py:43-49,552-559`）——图像/压缩包/超限只记名（ADR-0002/0005）。

## 后果

- **PST 索引吞吐受限于串行**：大 PST 库索引时间长，但避免了 sidecar 崩溃。
- **僵线程风险**：附件解析卡死时线程无法被杀，只能等超时返回——极端情况下线程池被占满（max 2）。
- **`TREESEARCH_PST_EXTRACT` 是唯一 env 口**：未在 `config.py` 的 env 清单中集中登记（见 ADR-0097）。
- **验证**：`tests/test_pst_parser.py`。并发限流与线程池超时**无专门测试**。
