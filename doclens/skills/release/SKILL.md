---
name: release
description: 发版发布流程（PyPI 三包：treesearch / planify / doclens）。用户说「发版」「发布」「release」「发 dev 版」「发预发布版」时使用。核心纪律：发版前全量 pytest 必须后台跑（background_run + 裸 check_background 轮询），逐包盘点改动，publish-pypi.ps1 逐包发包，人工 commit + push 收尾。双通道：release 分支发稳定版，develop 等分支用 --dev 发 1.2.x.devN 预发布版。
icon: package
---

# 发版流程（release）

三包独立发版：`treesearch` / `planify` / `doclens`，各有版本号与 PyPI tag（`pypi/<pkg>-<ver>`）。入口 `./publish-pypi.ps1 <pkg>`（pwsh 7，转发到 `publish_pypi.py`）。

## 流程总览

```
全量回归（后台）→ 逐包盘点改动 → 逐包 dry-run → 逐包实发 → commit bump → push（分支+tags）→ PyPI 验证
```

## 第 1 步：全量回归（必须后台跑）

全量 `pytest tests/ -q`（1900+ 用例 ≈ 4 分钟）——**禁止 bash 前台跑**（120s 超时掐断）：

```
background_run(
  command = 'cd <repo根> && <venv python> -m pytest tests/ -q > <repo根>/.doclens/tmp/pytest-full.log 2>&1; echo "EXIT=$?" >> <repo根>/.doclens/tmp/pytest-full.log',
  timeout = 900
)
```

- **输出必须落文件再看，不要用 `| tail -N` 管道**：完成通知只带管道尾部片段，中途输出永久丢失（看着像「被截断/超时」，实为管道所致）。结束后读 log 文件末行拿汇总（末行形如 `1904 passed, 1 skipped ... in 227.69s` + `EXIT=0`）。
- venv python 按 worktree 惯例取 `../cortex/.venv/Scripts/python.exe`（主仓库用 `.venv/`）。
- 发起后**只发裸 `check_background` 轮询**，不要 sleep、不要夹带 bash——框架对纯轮询自动指数退避，跑完发 `<background-results>` 通知提前唤醒。
- **禁止以「等通知唤醒」为由结束回合**：通知只在回合存续时自动送达，结束回合就没人叫醒你了。
- 有失败 → 先修再发（真 bug 修代码；断言过期/钉错则改测试并 commit），全量重跑至绿。
- 单独跑 `tests/test_architecture.py`（红线守卫）必须绿。
- **别拿超时当计时器**：已知会超时的命令第一次就 background_run。前台试探一次即白跑一轮。
- **别传未安装插件的参数**：本仓未装 pytest-timeout，`--timeout=300` 会让 pytest 直接报 `unrecognized arguments` 整轮白跑；要超时控制就用 background_run 的 `timeout`。

### 同样必须后台跑的其他命令

| 命令 | 已知耗时 | 备注 |
|---|---|---|
| `pytest tests/ -q` | ≈ 4 分钟 | 全量回归 |
| `npx vitest run`（前端全量） | 123 文件 / 1190 测试 | 逼近 120s，改动多时必超时 |
| `npm run build`（前端） | `tsc --noEmit && vite build` | ≈ 40s，边缘；改动多 + 大 bundle 会超 |
| `npm run test:e2e:search` | Playwright + 语料复制 + 索引构建 | 跨前后端旅程 |
| `playwright test`（全量 E2E） | 同上 | |
| `rag-bench run` | 每题 1–3 分钟 × 题数 | 见 rag-bench 技能 |
| `doclens index`（全库建索引） | 50 万文件级审计是分钟级 | |

## 第 2 步：逐包盘点改动

每个包比较「最后发布 tag → HEAD」的源码差异：

```bash
git diff pypi/treesearch-<ver>..HEAD --stat -- treesearch/ | tail -1
git diff pypi/planify-<ver>..HEAD --stat -- planify/ | tail -1
git diff pypi/doclens-<ver>..HEAD --stat -- doclens/ | tail -1
```

tag 名用 `git tag --sort=-creatordate | grep <pkg> | head -1` 取最新。**无源码改动的包跳过**（脚本也会自动跳过）；仅版本号差异不算改动。

## 第 2.5 步：双通道——稳定版 vs 预发布版（dev）

2026-12-03 决策：同一 PyPI 项目名靠 **PEP 440 预发布版本号**分通道，不另起项目名 / 不用 TestPyPI。

| | 稳定通道 | 预发布通道 |
|---|---|---|
| 分支 | `release`（脚本守卫，其他分支拒绝） | develop 等非 release 分支（`--dev` 在 release 上拒绝） |
| 命令 | `./publish-pypi.ps1 <pkg>` | `./publish-pypi.ps1 <pkg> --dev` |
| 版本号 | 最新稳定 tag patch+1：`1.2.126` | **最新稳定 tag** patch+1 + `.devN`：`1.2.126.dev0`、`.dev1`… |
| 改动检测 | 无改动 SKIP | 不检测，想发就发 |
| 谁装得到 | `pip install --upgrade doclens`（**默认排除预发布版**） | `pip install --pre --upgrade doclens planify treesearchlib` |

- 排序 `1.2.125 < 1.2.126.dev5 < 1.2.126`：稳定版一出自然压过 dev，普通用户无感知，无需任何切换。
- dev 发完 planify/treesearch 后根 pyproject 依赖会写成 `planify>=1.2.47.dev0`——specifier 自身含预发布版时 pip 对该依赖隐式放行，**不需要 --pre** 就能解析；下次稳定发版脚本会重写回稳定号，无残留。
- **每次稳定发版后必须把 release 合回 develop**（标准 git flow）。否则 develop 上跑 `--dev` 会被 `dev_is_behind` 守卫拦下：`当前分支未包含最新稳定 tag pypi/…-1.2.126——先把它合进来再发 dev`。不拦的话 dev 基线落后，`--pre --upgrade` 会被同号稳定版压住装不到。
- dev 流程**不要求全量 pytest**（给自己测试用，本来就未经严格验证）；但 `doclens --dev` 仍过前端产物完整性校验（favicon 等缺失会中止——那是空白页事故防线，不是测试）。
- dev 发完同样要 commit 版本号 + 依赖下限改动并 push（分支 + `pypi/<pkg>-<ver>.devN` tag）。push 到 github 的开发分支，**不要推到 release**。
- `--dev` 与 `--mark-only` / `--bump` 互斥（基线固定为稳定版 patch+1）。
- 稳定通道的变化检测与 bump 一律以**最新稳定 tag** 为基准（跳过 dev tag）：dev 发过再合回 release 时，不会把 dev 号误当稳定号，也不会与已占的 dev 号冲突。

## 第 3 步：逐包发包

每个有改动的包，先预演再实发：

```bash
pwsh -NoProfile -File ./publish-pypi.ps1 <pkg> --dry-run   # 看动作清单
pwsh -NoProfile -File ./publish-pypi.ps1 <pkg>             # 实发
```

脚本自动做（顺序依赖，planify/treesearch 先发、doclens 后发——doclens 依赖要提到刚发的版本）：

1. 无改动 → SKIP；有改动 → bump patch（`--bump minor` 用于破坏性改动）
2. 构建 + twine check
3. 上传 PyPI（凭据：repo 根 `.pypirc`，gitignored）
4. 打 tag `pypi/<pkg>-<新ver>`（不自动推）
5. treesearch/planify 发完 → 自动提升根 `pyproject.toml` 依赖下限

实发后核对输出各行 `[OK]`；`[SKIP]` 是正常跳过不是错误。

## 第 4 步：人工收尾（脚本不做）

```bash
git status --short          # 版本文件 + 根 pyproject 依赖改动
git add -A && git commit -m "chore: release doclens <ver>（依赖 planify>=<ver>，<一句话要点>）"
git push github release --follow-tags
git push github pypi/doclens-<ver> pypi/planify-<ver>   # tags 显式推（--follow-tags 偶尔漏）
```

push 后验证远端与 PyPI 落地：

```bash
git ls-remote --tags github | grep <新ver>
curl -s https://pypi.org/pypi/<pkg>/json | <python> -c "import json,sys;print(json.load(sys.stdin)['info']['version'])"
```

## 硬约束与事故教训

- **全量 pytest 只许 background_run**：2026-10-24 实战 bash 前台 120s 被掐两次。
- **后台命令的输出落文件，不走 `| tail` 管道**：通知只带管道尾部，中途输出永久丢失（2026-11-17 实战：连踩「前台试探超时」+「臆造 `--timeout=300`」+「管道截断」三轮白跑）。
- **「结束回合等通知」是假的**：通知只在回合存续时自动送达，结束回合就没人消费；要等结果必须在回合内持续 `check_background`。
- **轮询期间禁 git stash**：后台测试在跑时弹储藏会污染工作区（同日事故——pop 引发 index.html 冲突，靠 `reset --hard` 才还原，stash 条目险些丢失）。要暂存改动先等测试跑完。
- **push 失败 `Could not resolve host: github.com`** ≠ 代码问题：本地 DNS（路由器 192.168.50.1）解析不出但公共 DNS 能（`nslookup github.com 223.5.5.5`）时，取 IP 写 hosts 救急（`Add-Content $env:SystemRoot\System32\drivers\etc\hosts "20.205.243.166 github.com"`，pwsh 管理员），网络恢复后删掉。
- **发行版依赖 PyPI 版本**：改了 `planify/**`/`treesearch/**` 不发版，发行版用户永远停旧版——用户说「发版」默认覆盖所有有改动的包，不只 doclens。
- 脚本绝不自动 commit/push——bump 改动必须人工核对 diff（版本号 + 依赖下限两处）再提交。
- **git 操作以调用者 cwd 所在仓库/worktree 为准**（`git()` 辅助函数），不是脚本所在目录：worktree 惯例 `../cortex/.venv/python.exe ../cortex/publish_pypi.py` 下，ROOT 指主仓库但分支守卫 / diff / merge-base 看的是 cwd 那个 worktree 的 HEAD。
