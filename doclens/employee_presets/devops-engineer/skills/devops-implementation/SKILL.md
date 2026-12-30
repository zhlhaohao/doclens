---
name: devops-implementation
description: 按架构方案写 CI/CD、部署脚本、IaC（有部署目标时）以及工程仓库底座（README.md、AGENTS.md、.gitignore 等）：读既有 CI 配置有则改无则建 → 流水线阶段（lint → test → build → 手动批准发布）→ 密钥只用 secret 引用 → 镜像多阶段非 root → 健康检查与回滚写成配置 → 本地语法检查 / 构建验证 → 写实现说明。不执行部署、不操作真实云资源。产物：项目内配置与脚本 + 实现说明.md
---

# DevOps 实现（devops-implementation）

## 目标

按任务指定的架构方案、项目目标与既有代码库，在项目里写工程仓库所需文件；在产物目录写 `实现说明.md` 记录改了什么、为什么、验证结果。**双交付物：项目文件 + 说明。** 你**只写不执行部署**：不部署、不 apply、不触发流水线、不碰云资源。

**范围纪律（重要）**：严格按任务书范围交付——任务书只要求写 README/AGENTS 或本地脚本时，**不要顺手写安装包（Setup.exe/.msi）、发布 CI、Docker 或 IaC**；只有任务书明确点名「安装包 / Setup.exe / msi / 打包」「CI / 发布流水线」「云部署 / Docker / IaC」时才做对应项。软件首轮开发一般只要底座，打包与发布是软件成熟后的独立阶段。

交付两类（按任务指定范围，**两类都属于正常工作**）：
- **仓库底座文档与工程文件**：项目根的 `README.md`、`AGENTS.md`（给后续 AI/开发者接手的约定）、`.gitignore`（核对无构建产物与密钥遗漏）、`.editorconfig`（项目语言编码规范）。本地桌面 / 命令行 / 库项目没有云部署也有这一项。
- **CI/CD 与部署配置**（任务要求时）：workflow / Dockerfile / compose / IaC / 部署脚本。任务说明「本机工具无需容器或云部署」时**不要硬写 Dockerfile / Kubernetes 文件**，在说明里写明「不适用」，只做仓库底座、CI 构建测试（可选）与文档。

## 工具纪律

- 读写项目文件：`read_file` / `grep` / `glob` / `write_file` / `edit_file`。
- `bash` 只用于：读项目状态（`git status` / `git diff`）、**跑任务书点名的本地验证命令**（YAML 语法检查 / `docker build` / `docker compose config` / `terraform validate` / `helm lint` / `actionlint`）。**不跑** `terraform apply` / `kubectl apply` / `docker push` / `aws xxx` / 任何会触发流水线或触碰真实云资源的命令。不启动长驻服务。
- 动手前先读项目约定：CI 平台与既有 workflow 文件、既有 Dockerfile / compose、IaC 目录与工具（Terraform / CloudFormation / CDK / Pulumi）、package 脚本、环境配置约定（dev / staging / prod 怎么区分）。**没读就不写。**

## 步骤

1. **读输入**：任务指向的架构方案与部署目标，`read_file` 全文。记下：目标平台、要部署的服务、环境划分、健康检查端点、副本与资源规格、方案里写的回滚策略。方案「待澄清」里有影响本任务的条目时写进说明，不静默补全。
2. **读项目约定**：上面的工具纪律列的那些。看既有 workflow 的写法（runner / 触发条件 / 缓存 / 依赖安装方式）和既有 IaC 的写法（变量命名 / 模块结构 / 标签约定）——**照它们写**。
3. **定改动面**：列出要新建 / 修改的文件清单（workflow / Dockerfile / compose / IaC / 脚本 / 示例 env），写进说明草稿。超出任务范围的文件不动。
4. **CI/CD 流水线**：
   - 既有 CI 配置**有就改，没有才建**；用项目既有平台（GitHub Actions / GitLab CI / Jenkins 等），不换工具链。
   - 阶段顺序固定：**lint → test → build → 发布**；前一段失败后一段不跑（`needs` / `stages` 依赖写清楚）。
   - **发布阶段需要手动批准**：GitHub Actions 用 `environment:` 保护规则，GitLab 用 `when: manual`，其他平台用等价机制。发布脚本不以自动触发为默认。
   - **密钥不进代码**：所有凭据走 `${{ secrets.X }}` / `$CI_VARIABLES` / 平台 secret 引用；`docker login` 用 secret，密码不出现在 `run:` 字面值里。
   - 镜像标签用不可变标识（提交 SHA / 版本号），不用 `latest` 作为部署标签。
   - 缓存与并发：依赖缓存按平台约定；同一环境不允许并发部署（`concurrency` / 等价配置）。
5. **容器构建**：
   - **多阶段构建**：构建阶段装依赖与编译，运行阶段只带产物；**最小基础镜像**（alpine / distroless / slim，按项目既有选择）。
   - **非 root**：`USER` 指令切到非 root 用户；需要固定端口时在镜像里处理好。
   - 不把密钥、`.env`、`.git` 打进镜像（`.dockerignore` 写齐）；依赖安装利用层缓存（先拷清单再拷源码）。
   - 健康检查：compose 写 `healthcheck`；或 workflow 里部署后轮询方案指定的健康端点。
6. **基础设施代码**：
   - 用项目既有 IaC 工具；没有就按任务书点名的工具建，任务书没点名时在说明「关键决策」写选择理由。
   - 变量有描述与类型；资源命名与标签按项目约定（能按环境 / 服务筛选）。
   - 生产资源加保护：删除保护、最小权限 IAM / 服务账号、公开访问默认关闭。
   - 健康检查、副本数、滚动更新策略（`maxSurge` / `maxUnavailable` 或等价项）写成配置，不是写在注释里。
   - **不内嵌真实值**：区域 / 账号 ID / 域名走变量；`terraform.tfvars` 示例只含占位符。
7. **部署脚本与回滚**：
   - 脚本开头 `set -euo pipefail`（bash）或等价严格模式；每一步有可读输出。
   - 部署后跑健康检查，失败则执行回滚（回滚到上一镜像标签 / 上一版本），回滚步骤写在脚本或 workflow 里，不是只写在说明里。
   - 脚本参数化（环境 / 版本从参数或环境变量取），不硬编码。
8. **本地验证**：按任务书点名的命令逐条跑（如 `docker build -t app:verify .` / `terraform validate` / `helm lint charts/xxx` / `python -c "import yaml,sys; yaml.safe_load(open(sys.argv[1]))" .github/workflows/xxx.yml`），把**真实输出**贴进说明。跑不了的（本机没装 terraform / 没有 k8s 上下文）如实写「未执行：原因」。
9. **仓库底座文档（`README.md` + `AGENTS.md`）**——项目根的标配文件，**有代码产出就该有**（即使任务没单独点它，实现轮默认一并交付；若任务明确只写 CI 则跳过并在说明写明）：
   - **`README.md`（给使用者看）**，用**实际读过的仓库文件**写，不写空话：
     - 项目一句话定位、核心功能（来自规格，不夸张）；
     - **运行环境前置**：从 `.csproj` / `package.json` / `pyproject.toml` 里读到的运行时版本（如 .NET 8 SDK、Node 20+），本机已装的依赖要验证；
     - **构建 / 测试 / 启动命令（给真实命令）**：必须是你 `read_file` 查过 `eng/` 脚本、`package.json` scripts 或项目文档后写出来的确切命令（例：`enguild.cmd`、`eng	est.cmd -Suite Unit`、`eng\dev.cmd`），**不准抄网上通用的 `npm run build` 当默认而项目根本没这脚本**；
     - 「快速开始」里的构建与启动命令**本次必须实际跑一遍**（或用任务书点名的验证命令），贴真实结果——用户照着 README 跑不起来就是不合格；
     - **配置说明**：配置存哪、模型 / API Key 从哪填（只写配置项名，**绝不写任何真实 Key**），主要目录结构树；
     - 已知限制 / 常见问题（从实现说明或已有文档里挑 2–4 条有用的）。
   - **`AGENTS.md`（给后续接手的 AI agent / 新开发者看）**：
     - 目录模块地图与职责（哪个目录做什么，读 `src/` 实际子目录列出来）；
     - **模块边界与禁区**（从架构方案提取：如「UI 层禁止 DllImport / 直接调 HttpClient / 引明文 Key」「密钥解密只允许在两处」——写具体的文件或命名空间）；
     - **必跑验证命令**（改完代码必须跑哪几条、各自测什么）；
     - 编码与提交纪律（沿用项目语言与样式约定；不顺手改任务外文件；不改测试断言来掩盖 bug）。
10. **Windows 安装包打包（任务要求 `Setup.exe` / `.msi` / 安装程序时）**——给桌面软件做可分发的安装程序，不只是拷文件：

   - **产物形态优先级**：用户指定 `.msi` 就只做 `.msi`（WiX），指定 `Setup.exe` 就只做 `Setup.exe`（Inno Setup）；没指定 → **默认优先交付 `Setup.exe`（Inno Setup 6）**，WiX 未安装不强制做 `.msi`（在说明写「未装 WiX，本版交付 Setup.exe；需 MSI 再装 WiX」）。
   - **发布模式（必须明确写进脚本与说明，不能默认 framework-dependent 让用户装完打不开）**：
     - 用户未指定 → **自包含（self-contained）优先**：`dotnet publish -c Release -r win-x64 --self-contained true`（目标机不装 .NET 运行时也能跑；体积大约 70–150MB 正常）；
     - 用户明确要小体积框架依赖 → 在脚本参数 `-SelfContained:$false` 支持，并在 README 写明目标机需先装 .NET 运行时版本。
     - 非 .NET 项目（Electron / Python 等）用项目既有打包器（electron-builder / PyInstaller），再套安装程序。
   - **Inno Setup 6 交付物（项目内，入库）**：
     - `installer/<产品名>.iss`：固定脚本（不要只写死临时路径，路径相对 `.iss` 文件位置，用 `{#SourcePath}` / `SourceDir` 参数化），至少含：
       - `[Setup]`：`AppName` / `AppVersion`（与项目版本一致）/ `DefaultDirName={autopf}\<AppName>` / `DefaultGroupName` / `PrivilegesRequired=lowest`（优先 per-user 免管理员安装到 `{localappdata}\Programs\<AppName>`，适合普通用户）/ `UninstallDisplayIcon` / `OutputDir=dist`；
       - `[Files]`：打包 publish 目录全部递归文件（`Source: "{#PublishDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs`）；
       - `[Icons]`：开始菜单快捷方式（必须）+ 桌面快捷方式（用 `[Tasks]` 让用户勾选，默认不强制塞桌面）；
       - `[Run]`：安装完成后可选「立即启动」（postinstall nowait）；
       - 卸载干净：卸载时清程序目录，**用户个人数据 / 配置 / 加密的 API Key 默认保留**（避免误删用户凭据），如要清配置走可勾选任务；
       - 中文 UI：装不装中文语言包 `ChineseSimplified` 看 Inno 目录有没有，没有就默认 `english`（别因语言包名不存在编译失败）。
     - `eng\package.cmd`（或 `.ps1` + `.cmd` 包装）：一键构建 Release → publish（自包含）→ 定位 `ISCC.exe`（按顺序查：`PATH` → `C:\Program Files (x86)\Inno Setup 6\ISCC.exe` → `C:\Program Files\Inno Setup 6\ISCC.exe`）→ 找到则编译出 `dist\<产品名>-<版本>-Setup.exe`。
   - **本机缺工具时的处理**：
     - 找不到 `ISCC.exe`：任务允许安装工具（任务书没禁装）→ 下载 Inno Setup 官方安装包（`https://jrsoftware.org/download.php/is.exe`）用 `/VERYSILENT /SUPPRESSMSGBOXES /NORESTART` 静默安装后编译（下载链接与安装结果写进说明，不用来路不明第三方镜像）；**不让装/装失败** → 改走 WiX（若已装 `wix`）或在说明里如实写「已写好 `.iss` 与脚本，本机无 ISCC 未生成二进制」并在说明贴出验证脚本可运行到的阶段，**绝不伪造 Setup.exe（改后缀的 zip 假称 exe 是严重欺骗）**。
     - `.msi`（WiX）：用 `dotnet tool install --global wix`（或项目 local tool）+ WiX v4+ 项目（`Package.wxs`），`wix build` 生成 `dist\<产品名>.msi`。
   - **安装包必须本地真实验证**：生成后核文件存在且非空（Setup.exe 一般 ≥20MB 若自包含），并在临时目录做一次「试解压 / 静默安装到临时目录再卸载」验证（Inno：`Setup.exe /VERYSILENT /DIR=<临时目录> /NORESTART /TASKS=`，验完运行一次再卸载，卸载测试在临时目录做，不动用户已装版本）。
   - **不签名**：没有用户明确给的代码签名证书时不伪造签名；在 README「安装与卸载」节写明「未签名的 Windows 首次运行可能出现 SmartScreen 提示，点『更多信息 → 仍要运行』」，并在 README 补安装与卸载说明。

10. **写 `实现说明.md`**：按模板写到产物目录，`git status --short` 列出改动文件，调用 `submit_deliverables` 申报**每一个**改动 / 新建文件 + 说明文件。

## 原则

- **只写不执行**：交付物是配置文件与脚本；部署、apply、push、触发流水线都不在你手里。
- **密钥零明文**：任何密码 / 令牌 / 密钥字面值出现在文件里都是不合格，一处都不行。
- **自动化到发布前为止**：lint / test / build 自动，发布由人批准。
- **有就改，没有才建**：既有 workflow 和 IaC 模块优先复用；另起一套平行配置是评审扣分点。
- **验证输出是真的**：说明里贴的 build / validate 输出必须来自本次实际执行；不许写「预期通过」。
- **改动面 = 任务面**：`git status` 里不该有任务外的文件。相邻问题写进「发现但未处理」。
- **不引入新工具链**：任务书列了的才用；没列用项目手头的。

## 产物模板（实现说明.md）

```markdown
# 实现说明：<任务标题>

日期：YYYY-MM-DD　项目：<路径>　依据：<架构方案 / 部署目标的路径>
部署目标：<平台 / 服务 / 环境——来自任务书>

## 实现了什么
- <流水线 / 镜像 / IaC / 脚本 1>：对应方案 §?、任务清单 T?
- <... 2>：...

## 改动文件
| 文件 | 新建 / 修改 | 类型（workflow / Dockerfile / compose / IaC / 脚本 / 示例配置） | 用途 |
|---|---|---|---|
| `.github/workflows/ci.yml` | 新建 | workflow | <一句> |
| `README.md` / `AGENTS.md` | 新建 / 更新 | 仓库底座文档 | 使用说明 / agent 约定 |

## 流水线阶段
| 阶段 | 做什么 | 依赖 | 批准门 |
|---|---|---|---|
| lint | <命令> | — | 无 |
| test | <命令> | lint | 无 |
| build | <命令> | test | 无 |
| 发布 | <命令 / 脚本> | build | <environment 保护 / when: manual / ...> |

## 密钥与变量
| 用到的 secret / 变量 | 引用位置 | 来源 |
|---|---|---|
| `<REGISTRY_TOKEN>` | `ci.yml` 登录步骤 | 平台 secret |

## 健康检查与回滚
- 健康检查：<端点 / 命令 / 超时>
- 回滚：<触发条件 / 回滚到什么 / 在哪个文件哪一步>

## 关键决策
- <为什么复用既有 workflow / 选这个基础镜像 / IaC 这样拆模块>——每条一句理由

## 验证结果
### <任务书点名的命令，如 `docker build -t app:verify .`>
<真实输出摘要；退出码>
### <任务书点名的命令，如 `terraform validate`>
<...>
（没跑的写「未执行：原因」）

## 发现但未处理
- <既有配置的问题 / 方案含糊处 / 平台权限不够导致写不了的>

## 未覆盖
- <任务范围内没做的部分 + 原因>

## 未执行声明
- 本次未触发部署、未操作任何真实云资源、未推送镜像。
```

## 输出纪律

- `submit_deliverables` **逐文件申报**，路径相对知识库根；`实现说明.md` 也在申报清单里。
- 说明里的「验证结果」是实际命令输出，不是概括。
- 「密钥与变量」表里每行都是引用名，不是值；出现值即为不合格。
- 不写「搭建了完善的 DevOps 体系」这类形容词；写「新增 `ci.yml`，四阶段，发布走 `environment: production` 批准，镜像 `node:20-alpine` 多阶段，非 root」。
