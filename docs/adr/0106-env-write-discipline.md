# ADR-0106: `.env` 写入纪律（AP-34）与 `validate_values` 的全局 env 副作用

- 状态：已接受（**validate 副作用已知未修**）
- 日期：2026-12-08（**补记**——机制分批落地，本篇事后记录）
- 关联决议：ADR-0011（模型预设物化进 .env）、ADR-0053（框架↔宿主注入）、ADR-0084（planify 配置双通路）

> **为什么补记**：`.env` 是宿主与 planify 的**唯一配置真相源**（ADR-0011/0053），
> 它的写入纪律决定「并发保存配置会不会互相截断」。而 `config_validator.validate_values`
> 为了复用 pydantic 校验**直接改 `os.environ` 再整体恢复，且无锁**——这是非线程安全的全局副作用，零记录。

## 决策

### 1. `write_env_values` 是 `.env` 的唯一写入口（AP-34）

`doclens/web_v2/config_store.py:26,273-314`：

- **进程级 `threading.RLock`**（`_ENV_WRITE_LOCK`，:26）串行化「读-改-写」；
- **同目录临时文件 + `os.replace`**（:192-197）——注释：「写一半崩溃不会留下截断的 `.env`」；
- **值转义**：处理 `#`、空格、引号、换行（`tests/test_config_store_env.py` 覆盖）；
- **空串 = 删键**，连同其注释块一起删（:314 附近）；
- 模块 docstring（:9）写明纪律：「进程级锁 + 临时文件 + `os.replace` + 值转义」。

**为什么需要**：`.env` 同时被宿主的设置页、预设切换（ADR-0011）、MCP 配置、兜底清单多处写；
无统一入口时「读-改-写」会互相覆盖（:292 注释：「会与并发保存互相截断，且绕过统一入口（AP-34）」）。

### 2. `reset_env_to_example` 保留三类密钥

重置配置到示例值时**保留** API key / 密码哈希 / MCP 密钥——重置的是行为配置，不是凭据。

### 3. 四个 JSON 存储同款纪律

`presets_store.py` / `mcp_servers_store.py` / `workdir_store.py` / 兜底清单（与 presets 同文件）：
锁 + `.tmp` + `os.replace`、**损坏回空结构**（静默）、字段白名单投影、GET 脱敏（`***`）。

**取舍**：损坏回空而非报错——配置损坏不该让应用起不来；但**静默**意味着用户可能不知道配置丢了
（应看日志）。

### 4. 密钥表更新语义不一致（记录现状）

| 存储 | 更新语义 |
|---|---|
| 预设的 `translate_envs` | **整体替换** |
| MCP 的 `env` / `headers` | **浅合并**，`***` 占位保留原值 |

各自有注释、无统一 ADR。`***` 保留原值是脱敏与更新的配合：GET 返回 `***`，
前端不改这个字段时原值必须保留。

### 5. `fallback_order` 与 presets 同文件，删预设不级联

`presets_store.py::get_fallback_order`：删掉某预设后，兜底清单里残留的 id 在**读取时静默剔除**。
取舍：避免级联删除的复杂事务；代价是清单里可能有失效 id（读取时过滤）。

### 6. 最近目录上限 20，读取时静默过滤不存在的目录

`workdir_store.py`：`_MAX_ITEMS = 20`，`list_recent` 过滤已删除的目录。

## 已知缺口：`validate_values` 直接改 `os.environ` 且无锁

`doclens/web_v2/config_validator.py:182-231`：

```python
def validate_values(values: dict[str, str]) -> ValidationErrors:
    env_backup = dict(os.environ)        # :204  全量备份
    ...
    os.environ.pop(key, None)            # :208  逐键改全局 env
    os.environ[key] = value              # :214
    ...
    os.environ.clear()                   # :230  整体恢复
    os.environ.update(env_backup)        # :231
```

**为什么这么做**：为了复用 `CortexConfig`（pydantic-settings）的校验逻辑——
pydantic 从 env 读值，所以校验前必须把待验证的值写进 env。

**风险**：

1. **非线程安全**：两个并发保存配置的请求会互相看到对方临时写入的 env，
   且 `:230-231` 的「整体恢复」会把对方的值一并清掉/覆盖；
2. **校验窗口内全局 env 被污染**：同进程的其他线程（如正在跑的对话读 `PLANIFY_*`）会读到待验证的临时值；
3. 若校验中途抛异常，`os.environ` 可能停在污染态（需确认是否有 try/finally 兜底）。

**未修**。改法方向：改为直接构造 `CortexConfig(**values)` 校验（不经 env），
或用进程级锁 + 只在无并发时改 env。

## 后果

- **`.env` 写入是可靠的**：锁 + 原子替换 + 转义，并发保存不截断（`test_config_store_env.py::TestConcurrentWrites` 覆盖）。
- **配置损坏不阻塞启动**：回空结构——代价是静默丢配置。
- **validate 的全局副作用是真实风险**：并发保存配置可能互相污染；单用户场景概率低，多用户/LAN 场景需注意。
- **验证**：`tests/test_config_store_env.py`（原子性 / 并发写 / 值转义 / 拷贝）、
  `tests/test_presets_store.py`、`tests/test_workdir_store.py`、`tests/test_workdir_config.py`。
  **`validate_values` 的并发安全无测试**（缺口 6 的防护缺失）。
