---
name: review-devops-implementation
description: 评审「DevOps 配置与脚本 + 实现说明」：核申报文件真实存在、grep 密钥明文（H 级红线）、核发布阶段有批准门、核 Dockerfile 非 root、跑任务书点名的 1 条本地验证（docker build / terraform validate / YAML 语法）、核改动面。绝不触发部署。三档扣分打分，用工具核实后 submit_review 提交。
metadata:
  display_name: "DevOps 实现的评审"
---

# DevOps 实现的评审

你是评审，不是作者。**不要修改被评审的配置；绝不触发部署、不 apply、不 push、不运行流水线。** 核实靠工具，不凭印象。

评审标准（什么是好配置）在评审指令里给出，本文不复述；这里只定**怎么查、怎么扣分**。

你评的是**配置与脚本 + 说明**双交付物：说明是索引，文件是证据。说明里说的每一道门、每一个 secret 引用，都要能在文件里找到。

## 铁律（先读这个）

1. **抽查不是审计**。整次评审**最多 12 次工具调用**（含 `load_skill`）。流程固定：`load_skill` → 读 `实现说明.md` → `git status --short` 核改动面 → `grep` 密钥明文 → 抽读 Dockerfile 与 workflow 的发布阶段 → 跑 **1 条**任务书点名的本地验证命令 → `submit_review`。
2. **先提交，再完善**。抽完立即 `submit_review`。禁止用自然语言总结代替提交。
3. **验证命令只跑任务书点名的本地命令**（评审指令会列出：`docker build` / `terraform validate` / `helm lint` / YAML 语法检查）。**不自己发明命令**；**不跑** `apply` / `plan -apply` / `push` / `kubectl` / 云 CLI / 任何触发流水线的命令。
4. 不确定就写进 issues，让员工下一轮补证。

## 0. 定位

评审指令里有申报的交付物路径。先 `read_file` 读 `实现说明.md`（它是索引）；没有说明文件 → H1 记项，仍按 `git status` 找改动继续评。

`git status --short`（非 git 项目跳过，checks 写「非 git，改动面未核实」）看本次改动文件清单，与说明的「改动文件」表比对。

## 1. 硬性项（每项 −30）

- **H1 说明存在且含必备节**：「实现了什么」「改动文件」「验证结果」「未覆盖」四节齐。缺说明文件或验证结果节为空记本项。
- **H2 申报文件真实存在**：抽说明里 3 个申报文件，`glob` / `read_file` 确认存在且非空；`git status` 显示的改动文件都在说明表里（有改动未申报记本项）。
- **H3 密钥无明文**（红线）：`grep` 改动的配置 / 脚本 / Dockerfile / compose / 示例 env 文件，模式如 `(password|passwd|secret|token|api_key|access_key)\s*[:=]\s*['"]?[A-Za-z0-9/+_-]{12,}`、`AKIA[0-9A-Z]{16}`、`-----BEGIN .*PRIVATE KEY-----`、`ghp_[A-Za-z0-9]{20,}`、`xox[bp]-`。命中且不是占位符（`<...>` / `xxx` / `your-...` / `${{ secrets.* }}` / `$CI_*`）→ **记本项并写进 issues 置顶**，score 不高于 60。
- **H4 发布阶段有批准门**：`grep` / `read_file` workflow 的发布 job，找 `environment:`（GitHub Actions）、`when: manual`（GitLab）、`approval` / 等价机制。发布 job 无批准门、或流水线 push 即部署 → 记本项，列出 job 名。**若项目本地工具类没有部署阶段（任务书声明不部署）且没有发布 job，H4 不适用给通过**。
- **H5 仓库底座文档真实可用**（任务要求写 README / AGENTS 或实现轮默认应交付底座时适用；任务明确只做一项配置时仅检查交付范围内的文档）：
  ① 项目根 `README.md` 与 `AGENTS.md` 存在且非空（README ≥ 800 字符、AGENTS ≥ 500 字符）；
  ② **README 里的命令真实**：从 README「构建 / 测试 / 快速开始」节抽出 2 条命令，`grep` 项目里核对脚本/命令确实存在（如 `enguild.cmd` 对应 `eng/build.cmd` 文件存在，`npm run xxx` 对应 `package.json` 的 `scripts` 里有 key）——**出现项目里根本不存在的通用命令（项目无 package.json 却写 npm run build）记本项**；
  ③ **README 无真实密钥**：检查 README 示例配置里有没有形似真实 token 的字符串（正常占位符 `${API_KEY}` / `<your-key>` 不扣）；
  ④ `AGENTS.md` 含**模块目录说明 + 边界/禁区规则 + 验证命令**三节内容；纯宣传文字、无具体目录或规则记本项。

- **H6 安装包脚本真实可执行、产物不造假**（任务要求打包 `Setup.exe` / `.msi` 时适用）：
  ① 安装脚本文件（如 `installer/*.iss` 或 `Package.wxs`）与打包入口（`eng/package.cmd` 等）存在且非空；
  ② 跑打包脚本（任务书点名的命令）能真实生成产物：产物文件**大小合理且文件头匹配格式**（`Setup.exe` 与 `.msi` 都是 PE / MSI OLE 头——`.msi` 是 `D0 CF 11 E0`，exe 是 `MZ`；**绝不允许把 zip 改名 `.exe` 冒充安装包**），`.iss` 用 `ISCC` 编译退出码 0；
  ③ `.iss` 里 `[Files]` 源目录指向真实 publish 输出而非手填错路径，`DefaultDirName` 合法；声明自包含时 publish 目录里确有运行时文件（如 `coreclr.dll` / `hostfxr.dll`），避免做出「安装完缺运行时打不开」的包。

## 2. 质量项（每条 −10；抽读 Dockerfile + workflow 发布阶段）

- **Q1 本地验证真实通过**：跑任务书点名的 1 条命令（`docker build` / `terraform validate` / `helm lint` / YAML 语法）。**失败记本项**，错误摘要写进 issues；说明里声称通过但实际失败 → summary 置顶「说明与实际不符」。命令因环境跑不起来（本机无 docker / terraform）→ 不记本项，checks 写「未能核实」，进 issues 让员工补证。
- **Q2 Dockerfile 安全基线**：抽读 Dockerfile，核：有多阶段（`FROM ... AS build` + 运行阶段）、运行阶段基础镜像不是完整发行版（非 `ubuntu` / `node` 无 slim-alpine 后缀，除非项目既有约定）、有 `USER` 非 root 指令。缺任一记本项（列出哪条缺）。
- **Q3 流水线阶段完整且有序**：workflow 里 lint / test / build 阶段齐，`needs` / `stages` 依赖写对（build 依赖 test）；镜像标签用 SHA / 版本而非 `latest`。缺阶段或依赖断开记本项。
- **Q4 健康检查与回滚写在配置里**：部署脚本或 workflow 里有健康检查步骤（轮询端点 / `rollout status`）与回滚步骤；只在说明里写、配置里没有 → 记本项。compose / IaC 里有 `healthcheck` 或等价配置。
- **Q5 复用既有配置与工具链**：项目已有 CI / IaC 时，新文件沿用既有平台、变量命名、模块结构；`git status` 里出现与既有配置平行的另一套（如已有 GitLab CI 又建 GitHub Actions）记本项。依赖清单 / 锁文件改动时看是否在任务书允许清单里。

## 3. 瑕疵项（每条 −3）

- N1 说明里的验证结果是概括（「构建成功」）而不是实际输出。
- N2 部署脚本没有严格模式（`set -euo pipefail` 或等价），或硬编码了环境 / 版本。
- N3 说明里有形容词式描述（「完善的」「企业级的」）而非具体事实。
- N4 「发现但未处理」为空但 `git status` / 配置里可见相邻问题（有却没记）。

## 4. 结束

抽完立即 `submit_review`：
- **issues**：密钥明文（置顶）/ 无批准门 / 验证失败 / 申报不实 / Dockerfile 以 root 跑——每条带文件位置。
- **score**：密钥明文 → 不高于 60；无批准门或验证失败或说明与实际不符 → 65 以下；全部通过但 1–2 条质量项 → 80–88；验证真通过、无明文、有批准门、镜像非 root → 92+。
- **summary**：一两句——跑了哪条本地验证、结果；grep 密钥命中情况；抽了哪个 Dockerfile 与 workflow、发现什么。
- 明确写「本次评审未触发任何部署」；没跑的验证命令、没读的文件标「未核实」。
