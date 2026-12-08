# ADR-0096: 引擎内宿主名与 `rust/` 的真实身份——两处越界、一处误读、一处分叉风险

- 状态：已接受（**记录现状与风险，本篇不改动代码**）
- 日期：2026-12-08
- 关联决议：ADR-0053（框架↔宿主纯注入，planify 侧）、CLAUDE.md「模块边界」规则 5（引擎代码中性化）、ADR-0002（pst-extract 来源）、ADR-0091（`_META_MARKER`）

> **为什么补记**：本篇记录**四处与 CLAUDE.md 描述不符的现状**，其中两处是红线越界、
> 一处是文档误读、一处是真实的库损坏风险。全部**只记录不改代码**——
> 因为每处改动都有兼容性代价，需要单独决策。

## 一、引擎内出现宿主名（违反 CLAUDE.md 规则 5「引擎代码不得出现 doclens」）

### 1. `_META_MARKER = "<!--doclens"`——持久化格式，**改动即破坏兼容性**

`treesearch/parsers/image_metadata.py:42`。

这是 vision 结果写回图像元数据时 payload 末尾的标记（ADR-0091 §5），
配套正则 `_META_RE`（:43）从 `model=... prompt=...` 提取版本 tag。

**为什么不能简单改掉**：该标记已写入**存量图像文件的元数据**（JPEG XPComment / PNG iTXt / WebP XMP）。
改标记 = 所有已写回的图像读不回 model/prompt 版本 → vision 结果的版本过期校验失效 →
可能触发全量重跑 vision API（ADR-0009 已为此付过一次「入场券」）。

**处置建议（未实施）**：加注记说明这是**有意的持久化格式豁免**，或在宿主侧做读写兼容层。

### 2. `_inline_md` 硬编码宿主路由 `/api/preview/asset`

`treesearch/parsers/image_store.py:70`：

```python
url = f"/api/preview/asset?path={quote(rel_path, safe='')}&id={seq}"
```

引擎产出的 markdown 内嵌宿主 HTTP 路由——独立使用 treesearch 时该链接无效。

**处置建议（未实施）**：改为宿主注入的 base URL 或相对路径模板。

### 3. 其他宿主名出现（非红线，属说明性）

| 位置 | 内容 | 性质 |
|---|---|---|
| `pathutil.py:19` | 排除列表含 `.cortex` / `.doclens` | 数据目录名硬编码（可接受，但理想是注入） |
| `pathutil.py:49` | 注释「doclens file watcher」 | 注释，不算依赖 |
| `watch.py:10-15` | 注释对比 `doclens/file_watcher.py` | 注释，不算依赖 |
| `config.py:71-72,149` | 注释「宿主 doclens 经 set_config() 注入」 | 注释 |
| `fts.py:2974` | 注释「宿主 doclens 的工具层并发」 | 注释 |
| `tools/pst-extract/go.mod:1` | module 名 `github.com/doclens/pst-extract` | Go module 名，外部工具非引擎核心 |

## 二、`rust/` 不是「Rust 原生引擎」，是**独立 CLI `ts`**

CLAUDE.md:46 写「`rust/` Rust 原生引擎（Cargo.toml + src/：engine / parser / scorer / tokenizer / output）」。

**实际**：

- crate 名 `treesearch` v1.0.8（`rust/Cargo.toml:1-16`），是**独立 CLI `ts`**；
- **Python 侧零调用**：全仓 grep `pyo3` / `cargo` / `rust/` 在 `treesearch/`、`doclens/`、`planify/`、`tests/` **无命中**；
  Python 使用的原生二进制只有 Go 的 `pst-extract`；
- 因此**不存在「缺失降级」**——它根本不在调用链上；
- `rust/` 最后提交 2026-04-17（`6d799e77 release: v1.0.8 add Homebrew tap`），之后 8 个月未动；
- 上游指向 `github.com/shibing624/TreeSearch`（`Cargo.toml:8-10`），非本仓库；
- 产物：`rust/target/` 被 gitignore（`.gitignore:79`）、无 Cargo.lock 入库；
  由 cargo-dist（`dist-workspace.toml`）经 `.github/workflows/release.yml` 发 GitHub Releases + Homebrew
  （tap `shibing624/homebrew-tap`），**不随 PyPI 包分发**；`ubuntu.yml` 只跑 pytest，不构建 Rust。

### `treesearch/_bin/pst-extract.exe` 的真实来源

CLAUDE.md 把 `rust/` 与 `treesearch/_bin/`（:96）并列，易误读为 rust 产物。

**实际**：源自 `tools/pst-extract/main.go`（**Go**），编译产物 `treesearch/_bin/pst-extract.exe`
（10,466,816 字节，已 git 跟踪）。ADR-0002:21 对此描述正确。

## 三、**Rust 与 Python 已分叉，且共用同一 `.treesearch/index.db`（真实风险）**

`rust/src/main.rs:248-251` 与 Python 侧写同一数据路径。

| 维度 | Python | Rust |
|---|---|---|
| schema | 完整（含 `page_starts` / `failed_files` / `vision_queue` / `pst_email_meta` / ghost） | 仅 4 表（`nodes` / `fts_nodes` / `documents` / `index_meta`，`engine/fts.rs:293-342`） |
| env | 见 ADR-0097 | 多读 `TREESEARCH_SEARCH_MODE` / `MAX_NODES_PER_DOC` / `TOP_K_DOCS`（`config.rs:128-143`），Python 不认 |
| parser | 18 个 | 7 种（无 pdf / docx / pst / image） |

**风险**：两引擎互开对方库时，Python 会 `CREATE TABLE IF NOT EXISTS` **补空表**——
于是「用 ts 建索引、再用 Python 搜」会得到语义不一致的结果（缺表、缺 ghost/vision 语义）。
Rust 侧 `engine/fts.rs:3` 自述「Rust port of Python treesearch/fts.py」，但已落后 8 个月。

**处置建议（未实施）**：在 `rust/README.md` 加显著警告，或让 Python 侧检测 schema 版本不匹配时拒绝打开。

## 四、文档漂移清单

| 位置 | 文档说 | 代码实际 |
|---|---|---|
| CLAUDE.md:46 | `rust/` 是 Rust 原生引擎 | 独立 CLI，Python 零调用（见 §二） |
| `treesearch/README.md:168,184` | shadow MD 默认 on | **默认 False**（`config.py:154`，2026-11-06 起；见 ADR-0098） |
| `tokenizer.py:150` 注释 | jieba 是 required dependency | `pyproject.toml:43` 属 `[cjk]` **可选组** |
| `pyproject.toml:81-89`（**已修**） | `all` 组自引用 `treesearch[cjk]` | **2026-12-08 修正为 `treesearchlib[...]`**，见下 |

### `all` 组自引用缺陷（2026-12-08 已修复）

**问题**：`[project.optional-dependencies] all` 的 7 条自引用写的是 **import 名** `treesearch[cjk]`，
而分发名是 `treesearchlib`（:13——纯 `treesearch` 被 PyPI 相似性规则拦截，与 `tree-search` 仅差连字符）。
setuptools **不解析自引用**，原样写进元数据。已发布 wheel 实证：

```
Requires-Dist: treesearch[cjk]; extra == "all"      # ← 指向一个 PyPI 上不存在的名字
```

**实际后果 = `[all]` 组从未可用**（比「装错包」更糟）：

```
$ pip install "treesearchlib[all]"
ERROR: ResolutionImpossible
    treesearchlib[all] 1.2.5 depends on treesearch[cjk]; extra == "all"
    Additionally, some packages in these conflicts have no matching distributions:
        treesearch[cjk]
```

`treesearch` 在 PyPI 上**未被占用**（`https://pypi.org/simple/treesearch/` 404；对照 `treesearchlib` 200、
`tree-search` 200）——所以不存在被投毒/装错包的风险，但依赖解析无解、整次安装失败。

**为何长期未暴露**：

1. 自引用与改名出自**同一个 commit** `002a2624`（2026-09-03「PyPI 双形态分发」）——改名时漏改 extras，
   此后 1.1.0 → 1.2.24.dev0 共 8 个版本一直带着；
2. **doclens 自己不用 `[all]`**：根 `pyproject.toml:55` 逐组列举 `treesearchlib[cjk,parsers,image,convert,gitignore,legacy]`，
   `:122` 单独 `treesearchlib[ast]`——主链路从未踩到；
3. 发布流程（`publish_pypi.py`）只提升版本号下限，不校验 extras 能否解析。

**修复**：7 条改为 `treesearchlib[...]`（保留自引用写法与各组的联动，不展开成重复依赖列表）。
实测元数据渲染正确（`Requires-Dist: treesearchlib[cjk]; extra == "all"`），
`pip install --dry-run` 不再报 `ResolutionImpossible`，自引用被正确解析为本包。

**无破坏性**：修复前 `pip install "treesearchlib[all]"` 是 100% 失败，修复后成功——
不存在「原本能装、改完装不上」的用户。逐组列举的写法（doclens 及绕开此 bug 的用户）不受影响。

**遗留**：存量 wheel（1.1.0 ~ 1.2.24.dev0）的元数据仍是坏的，需发版后新版本才正确。
另发现 `treesearch/build/lib/treesearch/watch.py:6,56` 的提示文案写 `pip install pytreesearch[watch]`——
**第三个名字**，且 `watch` 组在现行 pyproject 里根本不存在（watchdog 不属任何组）；属构建产物陈旧文案，不影响发布内容。

## 后果

- **两处红线越界均未修**（本 ADR 只记录）：`_META_MARKER` 有兼容性代价、`_inline_md` 可改为注入。
- **`rust/` 的身份必须纠正**：CLAUDE.md 的描述会让读者以为存在「Rust 加速 + 缺失降级」的双引擎架构。
- **库损坏风险需要显式警告**：任何用 `ts` CLI 触碰 `.treesearch/index.db` 的行为都可能让 Python 侧读到不一致的库。
- **`pyproject.toml` 自引用缺陷已修**（2026-12-08，见 §四）：`[all]` 组从「必然安装失败」变为可用。
- **验证**：无（文档与打包层面，无运行时测试）。
