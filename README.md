<div align="center">
  <img src="./assets/cs-agent-banner.webp" alt="客户发起咨询，AI 助手提交带有资料引用的回复草稿，人工坐席核对确认" width="100%">
  <h1>CS Agent</h1>
  <p><strong>面向真实生产边界的开源多领域智能客服与人工坐席协同框架</strong></p>
</div>

<div align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache_2.0-blue.svg" alt="License"></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/Python-3.12-3776AB?logo=python&amp;logoColor=white" alt="Python"></a>
  <a href="services/ai_runtime/graph.py"><img src="https://img.shields.io/badge/Orchestration-LangGraph-1C3C3C" alt="LangGraph"></a>
  <a href="frontend/workbench"><img src="https://img.shields.io/badge/Workbench-Vue_3_+_TypeScript-42B883?logo=vuedotjs&amp;logoColor=white" alt="Vue 3"></a>
  <a href="compose.yaml"><img src="https://img.shields.io/badge/Deploy-Docker_Compose_One--Line-2496ED?logo=docker&amp;logoColor=white" alt="Docker"></a>
</div>

<div align="center">
    
**简体中文** | [English](README.en.md)

[核心亮点](#核心亮点) · [演进与路线图](#演进历程与路线图) · [系统架构](#系统架构) · [核心边界](#核心工程边界) · [快速体验](#5-分钟快速体验) · [开发指南](#仓库目录与开发指南) · [生产清单](#安全与生产部署清单)

</div>

---

> 市面上大多数 AI 客服 Demo 只是一个「聊天框 + 调大模型 API」——上线立刻撞上四堵墙：**瞎编政策不敢放行、每句话调大模型又慢又贵、复杂业务无法与人工坐席平滑接力、出了事故既查不清也回滚不了**。
>
> **CS Agent** 从第一行代码就按**企业级可控、可审计、可回滚、人机协同**的工程标准构建：它不是玩具套壳，而是一套完整跑通「**客户端咨询 + 坐席工作台 + BFF 安全网关 + LangGraph 有状态编排 + 审核发布体系 + 派单接管与副驾驶**」的通用开源框架。  
> 仓库已剥离行业私有知识与真实业务数据，接入方可在保持主链路不变的前提下，独立替换客户数据适配器、审核发布内容与模型供应商，快速适配电商、SaaS、运营商、政企服务等多种业务领域。

---

## 核心亮点

| 维度 | 工程解法与独特优势 |
| --- | --- |
| **三级意图路由漏斗** | **确定性规则 / Redis 精确映射 → Milvus 向量双阈值语义检索 → LLM 结构化兜底 + 澄清追问**。高频标准问毫秒直出，不靠每句话硬调大模型；多意图、缺条件或低置信度时自动收敛澄清，拒绝瞎猜。 |
| **人机协同与实时 Diff 副驾驶** | **自动接待态**由 AI 编排 FAQ / SOP / RAG / 澄清 / 转人工；进入**人工专席接管态**后 AI 自动退居幕后静默，绝不抢答或误拉流程。坐席可按需唤起无状态 **AI Copilot 副驾驶**获取建议，填入输入框修改时实时高亮对比 Diff，并在「辅助与小结」沉淀 AI 原稿与采纳/修改状态供质检反哺。 |
| **强制人工审批与输出门** | 知识型 **RAG 回复默认只生成坐席草稿**，经人工审核（采纳 / 编辑 / 拒绝）并过统一输出门禁后才触达客户；业务写操作 SOP 同样内置人工审批停点，绝不让大模型直接篡改业务事实。 |
| **全链路发布与回滚治理** | PostgreSQL 保存权威内容与历史版本，Redis / Milvus 仅作可随时重建的在线投影。所有 FAQ、意图、SOP 与 RAG 知识均遵循 **草稿 → 审核 → 发布 → 指针切换**，支持秒级回退历史版本。 |
| **断点续跑与故障自愈** | 基于 LangGraph Checkpoint 持久化多轮状态与人工中断停点；独立 `bff-recovery` 后台巡检器自动接管超时/结果未知的 Run，并回收超时未确认的派单邀请自动重派。 |
| **零宿主机依赖一键启动** | 宿主机**只需安装 Docker**，无需本机折腾 Python、uv、Node.js 或 OpenSSL。后端镜像内置依赖与本地嵌入模型，Web 镜像自动编译前端并签发开发 TLS 证书，一条 `docker compose up -d --build --wait` 拉起全套服务。 |

---

## 演进历程与路线图

项目遵循「**先跑通可审计主链路 → 再补齐平台工程与人机协同 → 最后建设治理管理台**」的节奏稳步迭代：

### 第一期：可审计 AI 客服主链路底座（已完成 ✅）
聚焦“把一条真实客服消息从头到尾稳健跑通”：
- **双端工作台与安全入口**：Vue 3 客户咨询页 + 坐席工作台，Nginx HTTPS 入口，BFF 身份鉴权、对象级授权、请求幂等、聊天记录权威落库与 SSE 实时事件推流。
- **三级路由与三大核心执行引擎**：规则 / Redis 精确匹配 → Milvus 语义检索 → LLM 兜底分类；结构化 FAQ 答案包校验；有状态多轮 SOP 槽位收集与人工审批停点；基于证据引用的 RAG 草稿生成与人工审核门禁。
- **上下文治理与故障自愈**：LangGraph Postgres Checkpoint 持久化、Token 预算与摘要压缩、独立 `bff-recovery` 超时恢复，以及异步质量记录与可选 **Jev 决策旁路对比（Shadow）**。

### 第二期：平台基础、内容治理与专席协同（已完成 ✅）
聚焦“从能跑通走向团队可用、运维可控”：
- **派单排队与专席人工接管**：引入坐席在线状态、并发容量管理、客户排队、派单邀请（Offer）、超时自动回收重派、释放与转派全生命周期审计；接管期间 AI 自动静默，新增只读无状态 **AI Copilot 副驾驶**（右侧「AI建议」面板展示、填入输入框实时高亮修改 Diff、自动将 AI 原稿及采纳/修改状态沉淀进「辅助与小结」）。
- **服务小结与会话闭环**：会话结束时自动释放占用席位，生成可编辑、可确认的结构化服务小结。
- **账号与会话安全升级**：客户自助注册服务端资料匹配（浏览器不可伪造客户编号）；短期访问令牌 + 刷新令牌轮换、吊销与复用检测；坐席安全退出同步释放接待状态。
- **内容治理与全容器化交付**：独立管理发布版本与活动指针，防半成品数据污染冷启动；`bootstrap` 容器空库守卫、前端与 TLS 全容器化构建，宿主机零额外依赖。

### 第三期：治理管理台与模型中心（规划中 🚧）
聚焦“把平台能力可视化、运营化与可观测化”：
- [ ] **坐席运营台与统一 Work-Item 技能组路由**：账号与角色管理、客户授权关系配置、坐席在线状态/容量与实时排队监控大盘；在现有派单内核上扩展 `REVIEW_TASK` 轻任务队列（将 RAG/SOP 单点复核纳入在线分派、认领防双审与超时重派，不占用专席直聊席位），并在审批卡片上提供「一键升级为本人专席接管」桥接。
- [ ] **内容与热配置发布中心**：FAQ / 意图目录 / SOP 流程 / RAG 知识库的可视化草稿编辑、审核流、版本对比、一键发布与秒级回滚（严守后端权威状态机，不允许 UI 绕过审核直改线上指针）。
- [ ] **模型中心与成本观测**：多模型供应商与路由策略配置、Prompt 版本管理、Token 用量与前缀缓存命中率看板、离线评测与 Shadow 对比任务编排。
- [ ] **质量反哺工作流**：将坐席反馈、修改幅度与异步质检结果串联为可审核的数据反哺闭环。

---

## 系统架构

### 运行拓扑

![运行拓扑](assets/runtime-topology.svg)

### 分层架构

![分层架构](assets/architecture-layers.svg)

### 核心组件与源码入口

想先读代码再运行？无需安装任何依赖，推荐顺着 **[消息受理](services/bff/messages.py) → [LangGraph 运行图](services/ai_runtime/graph.py) → [派单服务](services/bff/dispatch.py)** 三份文件快速摸清全貌：

| 组件 | 核心职责 | 源码目录 |
| --- | --- | --- |
| **Workbench** | Vue 3 客户咨询页与坐席专家工作台（队列、派单、审批、直聊与副驾驶） | [`frontend/workbench`](frontend/workbench) |
| **Nginx** | 统一 HTTPS/TLS 入口、静态资源托管与反向代理 | [`infra/docker/nginx`](infra/docker/nginx) |
| **BFF** | 鉴权与对象级授权、幂等受理、消息与小结落库、派单排队、SSE 推流与输出门 | [`services/bff`](services/bff) |
| **AI Runtime** | LangGraph 状态编排、上下文管理、三级路由、FAQ / SOP / RAG 与安全边界 | [`services/ai_runtime`](services/ai_runtime) |
| **Customer Data** | 通用客户资料与服务记录适配器（接入自有业务时重点替换层） | [`services/customer_data`](services/customer_data) |
| **Content** | FAQ、意图、SOP 与 RAG 内容的审核、发布及活动版本指针管理 | [`services/content`](services/content) |
| **Quality** | 异步质量评估记录与运行结果观察 | [`services/quality`](services/quality) |

**三存储分工**：
- **PostgreSQL**：应用事实、客户资料、审核发布版本、派单/审计记录与 LangGraph Checkpoint（权威数据源，Schema 见 [`0002_business_core.py`](infra/db/migrations/versions/0002_business_core.py) 与 [`models.py`](services/customer_data/infrastructure/models.py)）。
- **Redis**：活动发布版本指针、FAQ 精确查询映射与短期缓存（可随时重建）。
- **Milvus**（内部依赖 `etcd` + `MinIO`）：意图、FAQ 与 RAG 向量索引（可随时重建）。

---

## 核心工程边界

系统在架构上坚持以下硬约束，避免 AI 在生产中失控：

- **精确口径优先与版本校验**：FAQ 命中后读取已发布答案包，严格校验版本与适用范围；只有 FAQ 确认无候选且通过准入判断时才进入 RAG。
- **知识生成强制人工闸门**：RAG 默认关闭且不预置私有语料；启用后草稿仅投递至坐席审核面板，严禁绕过输出门直接发给客户；证据不足、内容冲突或受保护操作一律受控退回，绝不包装成确定答案。
- **有状态流程与写操作保护**：SOP 负责跨轮槽位收集、确认与人工审批门禁；默认示例不触发外部系统真实写操作。
- **单点审批与会话接管严格解耦**：RAG 草稿审核与 SOP 写操作审批属于 AI 主控下的 **HITL 单点复核**（审完即归还 AI 自动接待，不占专席并发席位）；客户主动转人工或专席接单属于**会话级人工接管**（走派单队列与并发容量控制，接管期间暂停 AI 自动回复，Copilot 副驾驶草稿永不自动发送；会话结束自动释放席位并生成可编辑服务小结）。
- **旁路观测不影响主路**：可选 Jev 决策模型仅作 Shadow 旁路对比，默认不改写线上真实路由决策。
- **严格身份与会话安全**：客户自助注册必须匹配服务端已有客户资料（浏览器不可指定客户编号）；访问令牌短期有效，刷新令牌采用轮换、吊销与复用检测，坐席退出同步结束接待状态。

---

## 5 分钟快速体验

### 1. 环境准备

只需安装 **Docker Desktop**（或 Docker Engine + 支持 `include` 与 `--wait` 的 Docker Compose）。以下所有命令均在**仓库根目录**执行。

> 宿主机无需安装 Python、uv、Node.js 或 OpenSSL：[`Dockerfile`](Dockerfile) 会自动安装 Python 依赖并下载本地嵌入模型 `Qwen/Qwen3-Embedding-0.6B`，[`Dockerfile.web`](Dockerfile.web) 会自动编译前端并签发本地 HTTPS 证书。

### 2. 配置 `.env`

```bash
cp -n .env.example .env
```

打开 `.env`，按需填写以下核心配置（`.env` 已被 Git 忽略，切勿提交真实密钥）：

| 分组 | 关键字段 | 说明 |
| --- | --- | --- |
| **安全密钥（必填）** | `BFF_JWT_SECRET`、`AI_RUNTIME_INTERNAL_TOKEN` | 分别生成独立随机密钥，用于登录签发与服务间内网鉴权 |
| **数据存储（必填）** | `POSTGRES_PASSWORD`、`MINIO_ROOT_PASSWORD`、`DATABASE_URL` | 建议使用长随机十六进制密码（Compose 直接拼入连接串），并保证 `DATABASE_URL` 密码与 PostgreSQL 一致 |
| **主语言模型（推荐）** | `LLM_BASE_URL`、`LLM_MODEL`、`LLM_API_KEY` | OpenAI 兼容接口；规则或标准 FAQ 命中并不代表模型链路已验证 |
| **可选增强能力** | `DASHSCOPE_API_KEY` / `TYPESAFE_API_KEY` | 分别用于云端 RAG 精排与 Jev 决策旁路对比（默认均关闭） |

<details>
<summary>展开查看：多实例部署、升级旧环境与令牌时效说明</summary>

- **Compose 项目名与数据卷**：新环境默认使用 `COMPOSE_PROJECT_NAME=cs-agent-community`。升级已有环境前请先执行 `docker compose ls` 确认原项目名并沿用，避免误连到新建空数据卷；同机运行多个实例时需分配独立宿主机端口（仅在宿主机直接跑开发脚本时，才需同步修改 `DATABASE_URL`、`REDIS_URL` 与 `MILVUS_URI` 端口）。
- **MinIO 镜像提醒**：旧 `.env` 若指向已无法拉取的旧 MinIO 镜像，请对照 [`.env.example`](.env.example) 更新 `MINIO_IMAGE`；升级已有实例前请先备份数据。
- **RAG 默认关闭**：启用 RAG 前需自行发布审核后的知识语料、构建索引，并配置生成与精排服务。
- **登录会话安全**：`BFF_JWT_TTL_SECONDS` 控制短期访问令牌有效期；`BFF_REFRESH_TTL_SECONDS` 与 `BFF_REFRESH_IDLE_SECONDS` 控制刷新会话最长存续与空闲超时。刷新令牌仅存于当前浏览器标签页的 `sessionStorage`，服务端仅保存不可逆摘要。

</details>

### 3. 一键构建、初始化并启动

```bash
docker compose up -d --build --wait
```

启动流程自动完成：
1. [`compose.yaml`](compose.yaml) 加载 [`infra/docker/compose.yaml`](infra/docker/compose.yaml)，先拉起 PostgreSQL、Redis、etcd、MinIO 与 Milvus；
2. 一次性容器 [`bootstrap`](scripts/bootstrap_all.py) 执行数据库迁移，并**仅在 PostgreSQL 业务/内容表、Redis 与 Milvus 均为空时**导入通用示例 FAQ、策略答案、意图目录与 SOP，使用本地模型构建向量索引（已有完整基线直接复用，不覆盖）；
3. 初始化成功后拉起全部 11 个常驻服务，Nginx 首次启动自动生成开发自签名证书并保存到命名卷。

> 首次启动构建向量索引通常需要 1～3 分钟，可另开终端用 `docker compose logs -f bootstrap` 观察进度；用 `docker compose ps -a` 核对：10 个服务 `healthy`、`bff-recovery` 处于 `Up`（无 HTTP 健康端口）、`bootstrap` 显示 `Exited (0)`。  
> **访问入口**：<https://localhost:8443>（开发自签名证书请在浏览器点击继续访问；<http://localhost:8080> 会自动跳转 HTTPS）。

#### 日常启停速查

| 日常操作 | 命令 |
| --- | --- |
| 启动或应用最新运行配置 | `docker compose up -d` |
| 源码更新后重建并启动 | `docker compose up -d --build --wait` |
| 停止服务（保留容器与数据） | `docker compose stop` |
| 移除容器和网络（保留数据卷） | `docker compose down` |

> ⚠️ 初始化失败或遇到数据冲突时，请先核对 `bootstrap` 日志、项目名与存储一致性，**切勿随意执行 `docker compose down -v`**（`-v` 会清空全部命名数据卷）。

### 4. 创建示例客户与坐席账号并验证主链路

出于安全考虑，系统**不预置全局默认账号**。客户自助注册只绑定服务端已有客户资料，请按以下 3 步快速跑通双端闭环：

**第 1 步：写入一条本地虚构客户资料**（仅限独立本地开发库；实际部署应由业务系统导入）

```bash
docker compose exec -T postgres \
  sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' <<'SQL'
INSERT INTO business.customer
    (customer_id, display_name, contact_last4, service_level, status)
VALUES
    ('example_person', '示例用户', '4821', 'STANDARD', 'ACTIVE')
ON CONFLICT (customer_id) DO NOTHING;
SQL
```

**第 2 步：创建客户账号（二选一）与坐席账号**
- **方式 A（页面自助注册）**：在 <https://localhost:8443> 登录页切到「注册」，输入名称 `示例用户`、联系方式后四位 `4821` 并设置用户名与密码，完成开发验证码核验即可登录（本地模拟验证码仅供开发，正式部署需接入独立验证通道）。
- **方式 B（命令行预创建）**：终端交互输入密码（重复执行同一 `--subject-id` 会更新信息与密码；传入多个 `--customer-id` 可授权同一坐席访问多位客户）：

```bash
# 创建客户账号（若已通过页面注册则跳过本条）
docker compose run --rm --no-deps bootstrap -m scripts.bootstrap.create_identity \
  --subject-id example_customer_user \
  --username example_customer \
  --role CUSTOMER \
  --customer-id example_person

# 创建坐席账号并绑定客户访问权限
docker compose run --rm --no-deps bootstrap -m scripts.bootstrap.create_identity \
  --subject-id example_support_user \
  --username example_support \
  --role AGENT \
  --customer-id example_person
```

**第 3 步：双窗口 1 分钟冒烟验收**
1. 打开一个普通窗口和一个无痕窗口，分别登录客户账号与坐席账号；在坐席页的「人工接待」中点击「**开始接待**」。
2. **验证 AI 问答链路**：客户新建会话并发送 `忘记登录密码怎么办？`，核对系统是否引导客户通过官方渠道重置密码。
3. **验证派单接管与 Copilot 副驾驶**：客户申请人工服务 → 坐席接受邀请 → 按需点击「✦ 生成参考建议」，在右侧「AI建议」查看建议并填入输入框修改体验实时 Diff → 发送回复并确认客户页实时收到；随后在「辅助与小结」核对沉淀的 AI 原稿与采纳状态，结束咨询后核对结构化服务小结。

---

## 仓库目录与开发指南

<details>
<summary>展开查看：完整仓库目录结构与默认内容说明</summary>

```text
cs-agent/
├── assets/                 README 中英文架构图
├── compose.yaml            根目录统一容器启动入口
├── Dockerfile              后端统一镜像（Python + Qwen3-Embedding-0.6B）
├── Dockerfile.web          前端构建与 Nginx TLS 镜像
├── data/knowledge/         通用示例 FAQ 语义问法（faq_variants.json）
├── frontend/workbench/     Vue 3 客户页与坐席工作台
├── infra/
│   ├── db/                 Alembic 增量数据库迁移
│   └── docker/             Compose 拓扑、Nginx 与基础设施配置
├── prompts/                集中管理的各环节受控提示词
├── scripts/
│   ├── bootstrap/          空环境审核、发布与索引构建实现
│   ├── bootstrap_all.py    统一冷启动初始化入口
│   ├── maintenance/        索引重建与运维工具
│   └── runtime/            启停辅助脚本
├── services/               BFF / AI Runtime / Customer Data / Content / Quality
└── shared/                 跨服务 Pydantic 契约与公共基础能力
```

**关于默认内容**：仓库仅随附验证问答链路所需的通用示例 FAQ（[`faq_variants.json`](data/knowledge/faq_variants.json)）与初始化脚本，**不附带**真实客户记录、默认账号或行业知识库。接入自有业务时只需替换客户数据适配器、导入审核后的知识库并构建索引。

</details>

### 常用检查与排查命令

```bash
# 1. 容器内执行（无需本机安装 Python / Node）
docker compose ps -a                                            # 查看全部服务健康状态
docker compose run --rm --no-deps bootstrap -m alembic heads    # 查看数据库迁移最新版本

# 2. 源码开发检查（需本机安装 uv / Node.js）
uv run ruff check services shared prompts scripts infra/db/migrations
npm --prefix frontend/workbench ci && npm --prefix frontend/workbench run build
```

> **排查提示**：排查异常时请联动核对 BFF、AI Runtime、Customer Data、Quality 与 PostgreSQL / Redis / Milvus，不要仅凭前端文案猜测根因。人工服务显示「等待接入」不等于派单报错，可能表示暂无可用坐席、接单邀请待确认或上一份邀请超时等待重派，请核对客户授权关系、坐席在线状态与剩余容量。

### 分支工作流

- `dev` 为日常开发分支，功能改动与修复先提交并推送至 `dev`；
- 经代码审查与验证通过后，再通过 Pull Request 或受控合并进入 `main`；
- `main` 只保留已验收、可部署或发布的稳定版本；严禁向任一分支提交密钥、运行日志或本机缓存。

---

## 安全与生产部署清单

本地 Docker Compose 面向开发评估与单机验证，**不可直接照搬至生产环境**。上线前请逐项落实：

- [ ] 使用平台密钥管理服务（KMS / Secret）、正式 CA 证书、网络隔离与最小权限数据库账号；
- [ ] 对客户数据、外部大模型与决策服务建立完整的授权、审计留痕与数据出域审批；
- [ ] 配置监控告警、备份恢复演练、容量规划、灰度发布与版本回滚预案；
- [ ] 使用自有语料与真实流量重新校准向量检索阈值、精排门禁与安全护栏；
- [ ] 对接正式业务系统写接口时，补齐幂等键、状态反查、补偿机制与人工复核流程。

---

## License

本项目采用 [Apache License 2.0](LICENSE) 开源协议。
