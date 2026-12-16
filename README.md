# CS Agent

**简体中文** | [English](README.en.md)

CS Agent 是一个可适配多种业务领域的智能客服框架。客户消息由统一入口受理，LangGraph 运行时再根据请求性质选择确定性规则、FAQ、SOP、RAG、澄清、人工接管或安全退出。需要生成的知识型回复只形成坐席草稿，经过人工审核后才会发送给客户。

仓库提供应用源码、数据库迁移、通用内容样例与本地容器编排，不附带真实客户数据、业务知识文档或生产账号。接入方可以在保持主链路不变的情况下替换客户数据适配器、已发布内容和模型供应商。

## 首次使用

- **阅读源码**可从[消息受理](services/bff/messages.py)、[运行图](services/ai_runtime/graph.py)和[派单服务](services/bff/dispatch.py)开始，无需安装依赖或构建镜像。
- **本地运行**请先[准备环境](#环境要求)，再[初始化与启动](#初始化与启动)。启动后需要[准备客户资料和登录账号](#准备客户数据与账号)，系统没有通用的默认账号。
- **接入自有业务**需要提供客户资料、业务接口和审核后的服务内容。默认 FAQ 可以用于验证问答链路，RAG 需要另行发布知识文档。

## 系统结构

![运行拓扑](assets/runtime-topology.svg)

![分层架构](assets/architecture-layers.svg)

| 组件 | 职责 | 代码入口 |
| --- | --- | --- |
| Workbench | 客户咨询页与坐席工作台 | [`frontend/workbench`](frontend/workbench) |
| Nginx | TLS、静态资源与反向代理 | [`infra/docker/nginx`](infra/docker/nginx) |
| BFF | 登录鉴权、对象授权、幂等受理、消息落库、派单、人工接管、SSE 与输出门 | [`services/bff`](services/bff) |
| AI Runtime | LangGraph 编排、上下文、意图路由、FAQ、SOP、RAG 与安全边界 | [`services/ai_runtime`](services/ai_runtime) |
| Customer Data | 通用客户资料与服务记录适配器 | [`services/customer_data`](services/customer_data) |
| Content | FAQ、意图、SOP 与 RAG 内容的审核、发布和活动版本管理 | [`services/content`](services/content) |
| Quality | 异步质量记录与运行结果观察 | [`services/quality`](services/quality) |

PostgreSQL 保存应用事实、发布内容、审核记录和 LangGraph checkpoint；Redis 保存活动版本指针及精确查询投影；Milvus 保存可重建的意图、FAQ 与 RAG 向量索引。

## 核心边界

- FAQ 命中后读取已发布答案包，并检查版本与适用范围。
- SOP 负责有状态的槽位收集、确认和人工闸门；默认示例不执行外部系统写操作。
- FAQ 确认没有候选且满足准入条件时，才允许进入 RAG。
- RAG 默认关闭，仓库也不预置知识语料；启用前必须自行发布语料并构建索引。
- RAG 草稿只进入坐席审核面板，不会绕过输出门直接发送给客户。
- 不确定、证据不足、内容冲突或受保护操作不会被包装成确定答案。
- Jev 可作为旁路观察器与基线决策链对比，默认不决定真实业务路由。
- 客户申请人工服务后进入派单队列；坐席容量、接单邀请、超时回收、释放与转派都有独立状态和审计记录。
- 人工接管期间暂停 AI 自动回复；坐席可单独请求 Copilot 生成建议稿，建议稿不会自动发送给客户。
- 会话结束时释放仍在占用的人工分配，并生成可编辑、可确认的结构化服务小结。
- 客户注册由服务端匹配既有客户资料，核验成功后才激活账号；浏览器不能自行指定客户编号。
- 访问令牌保持短期有效，刷新令牌采用轮换、吊销和复用检测，坐席退出时同步结束接待状态。

## 环境要求

安装 Docker Desktop，或 Docker Engine 和支持 `include`、`--wait` 的 Docker Compose。以下命令均在仓库根目录执行。首次构建需要访问镜像仓库、依赖源和模型仓库。

[后端镜像](Dockerfile)自动安装 Python 依赖并下载 `Qwen/Qwen3-Embedding-0.6B`。[Web 镜像](Dockerfile.web)自动安装前端依赖并编译工作台。按下文部署和创建账号，宿主机只需 Docker，无需另装 Python、uv、Node.js 或 OpenSSL。

## 配置

```bash
cp -n .env.example .env
```

已有 `.env` 时对照模板补齐配置。新环境默认使用 Compose 项目名 `cs-agent-community`。已有环境请先用 `docker compose ls` 确认原项目名，沿用原来的 `COMPOSE_PROJECT_NAME`，避免误连到新建的空数据卷。同机运行多个实例还需分配独立的宿主机端口。容器之间通过服务名通信。仅在宿主机直接运行开发脚本时，才需要同步修改 `DATABASE_URL`、`REDIS_URL` 和 `MILVUS_URI` 的端口。

如果已有 `.env` 仍指向旧的 MinIO 镜像且无法拉取，请对照 [环境变量模板](.env.example) 核对 `MINIO_IMAGE`。升级已有实例前请先备份数据。

启动前按用途配置以下字段。

| 用途 | 配置 |
| --- | --- |
| 身份与内部调用 | 为 `BFF_JWT_SECRET` 和 `AI_RUNTIME_INTERNAL_TOKEN` 分别生成独立的随机密钥 |
| 数据存储 | 设置 `POSTGRES_PASSWORD` 和 `MINIO_ROOT_PASSWORD`，并让 `DATABASE_URL` 中的密码与 PostgreSQL 一致 |
| 语言模型 | 按供应商填写 `LLM_BASE_URL`、`LLM_MODEL` 和 `LLM_API_KEY`。规则或标准问命中并不代表模型调用已验证 |
| 可选模型服务 | 使用云端精排时配置 `DASHSCOPE_API_KEY`。启用 Jev 候选意图对比时配置 `TYPESAFE_API_KEY` |

`.env` 已被 Git 忽略，不应提交真实密钥。默认配置关闭 RAG；需要启用时，还需准备已审核知识内容、构建索引并配置相应的生成与精排服务。

`BFF_JWT_TTL_SECONDS` 控制短期访问令牌有效期；`BFF_REFRESH_TTL_SECONDS` 和 `BFF_REFRESH_IDLE_SECONDS` 分别控制登录会话的最长存续时间与空闲时限。刷新令牌只在同一浏览器标签页的会话存储中保存，服务端数据库只保存不可逆摘要。

## 初始化与启动

配置好 `.env` 后执行以下命令。首次构建和源码更新后使用 `--build`，日常启动直接执行 `docker compose up -d`。

```bash
docker compose up -d --build --wait
```

[根目录入口](compose.yaml)加载[服务配置](infra/docker/compose.yaml)。数据服务就绪后，一次性容器 [bootstrap](scripts/bootstrap_all.py) 先执行数据库迁移。它只在 PostgreSQL 项目表、Redis 和 Milvus 均为空时导入通用 FAQ、策略答案、意图和 SOP，并使用本地嵌入模型构建索引。迁移写入的版本号和角色字典不影响空库判断。已有完整基线会直接复用。

应用服务在初始化成功后启动。用 `docker compose ps -a` 查看状态，正常情况下有 11 个常驻服务，`bootstrap` 显示 `Exited (0)`。首次启动可在另一终端用 `docker compose logs -f bootstrap` 查看进度。

**初始化失败时**，先检查日志、项目名和存储连接。已有数据但发布记录、Redis 活动指针或 Milvus 索引不一致时，自动导入会停止。请备份并恢复一致的数据，再重新启动。避免使用 `down -v` 清除数据卷。

打开 <https://localhost:8443>，再按下一节准备客户资料和账号。Nginx 在首次启动时生成自签名证书并保存到命名卷，浏览器会提示证书不受信任。<http://localhost:8080> 自动跳转到 `NGINX_HTTPS_PORT` 指定的端口。

| 日常操作 | 命令 |
| --- | --- |
| 启动或应用新的运行配置 | `docker compose up -d` |
| 停止服务并保留容器和数据 | `docker compose stop` |
| 移除容器和网络，保留命名数据卷 | `docker compose down` |

## 准备客户数据与账号

数据库结构的权威来源是 Alembic 迁移和客户数据模型：

- [`infra/db/migrations/versions/0002_business_core.py`](infra/db/migrations/versions/0002_business_core.py)
- [`services/customer_data/infrastructure/models.py`](services/customer_data/infrastructure/models.py)

客户资料用于识别服务对象，登录账号用于验证访问者身份。客户自助注册只会绑定已有资料。新库没有客户资料时，直接在登录页注册会提示未匹配到客户。

### 1. 准备一条本地客户资料

下面使用虚构名称和联系方式后四位。仅在独立的本地开发库执行，实际部署应通过自己的业务系统导入资料。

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

### 2. 创建客户登录账号

在登录页选择注册，自行设置用户名和密码，填写名称“示例用户”和后四位“4821”。系统必须匹配到唯一、有效且未绑定的资料。按页面提示完成验证码核验后即可登录。本地模拟验证码仅供开发使用，正式部署需接入独立验证通道。

若由管理员预先创建客户账号，可改用以下命令。同一份客户资料只选择一种建号方式。

```bash
docker compose run --rm --no-deps bootstrap -m scripts.bootstrap.create_identity \
  --subject-id example_customer_user \
  --username example_customer \
  --role CUSTOMER \
  --customer-id example_person
```

### 3. 创建坐席并验证服务链路

```bash
docker compose run --rm --no-deps bootstrap -m scripts.bootstrap.create_identity \
  --subject-id example_support_user \
  --username example_support \
  --role AGENT \
  --customer-id example_person
```

命令在终端交互读取密码。传入多个 `--customer-id` 可授权同一坐席访问多个客户。重复使用同一主体编号会更新身份信息和密码。

1. 在两个独立的浏览器会话中分别登录客户和坐席账号，在坐席页的“人工接待”中点击“开始接待”。
2. 客户新建会话并提问“忘记登录密码怎么办？”，核对回复是否引导客户通过官方渠道重置密码。
3. 客户申请人工服务，坐席接受邀请并发送消息。客户页应收到该条人工回复。若一直等待接入，先核对客户授权关系、坐席在线状态与剩余容量。

## 默认内容

仓库只保留启动演示所需的通用内容：

- [`data/knowledge/faq_variants.json`](data/knowledge/faq_variants.json)：通用 FAQ 的语义问法；
- [`scripts/bootstrap`](scripts/bootstrap)：空环境下的审核、发布与索引构建实现；
- [`scripts/bootstrap_all.py`](scripts/bootstrap_all.py)：统一初始化入口。

知识文档、RAG 父子块和行业数据由部署方自行提供。默认初始化不会生成客户记录、登录账号或行业知识库。

## 常用检查

前两项在容器中执行。最后两项供源码开发使用，分别需要本机安装 uv 和 Node.js。

```bash
# 查看服务状态
docker compose ps -a

# 查看数据库迁移头
docker compose run --rm --no-deps bootstrap -m alembic heads

# 检查 Python 代码
uv run ruff check services shared prompts scripts infra/db/migrations

# 构建前端
npm --prefix frontend/workbench ci
npm --prefix frontend/workbench run build
```

排查问题时应同时核对 BFF、AI Runtime、Customer Data、Quality、PostgreSQL、Redis 与 Milvus，不要只根据页面提示猜测根因。

人工服务链路还应核对派单队列、当前分配和不可变历史事件。页面显示“等待接入”时，不等于派单失败；它可能表示当前没有可用坐席、接单邀请仍在等待确认，或上一份邀请已经超时并等待重派。

## 目录

```text
assets/                 README 架构图
data/knowledge/         通用 FAQ 语义问法
frontend/workbench/     Vue 客户页与坐席工作台
infra/db/               Alembic 数据库迁移
compose.yaml            容器启动入口
infra/docker/           本地容器、Nginx 与基础设施配置
prompts/                各模型环节的集中提示词
scripts/bootstrap/      空环境内容初始化实现
scripts/maintenance/    运行维护与重建工具
scripts/runtime/        启停入口
services/               各应用服务
shared/                 跨服务契约和公共基础能力
```

## 分支工作流

- `dev` 是日常开发分支，功能修改先提交并推送到 `dev`；
- 完成代码审查与验证后，再通过 Pull Request 或受控合并进入 `main`；
- `main` 只保留已经通过审核、可以部署或发布的版本；
- 不在 `main` 上直接开发，不向任一分支提交密钥、运行日志或本地缓存。

## 安全与生产部署

本地 Compose 便于开发和单机验证，不等同于生产部署方案。生产环境至少还需要：

- 使用密钥管理服务、正式证书、网络隔离和最小权限账号；
- 对客户数据、外部模型和决策服务建立授权、审计与数据出域审批；
- 配置监控告警、备份恢复、容量规划、灰度发布与回滚；
- 使用自身内容和真实流量重新校准检索阈值与安全边界；
- 对接正式业务系统时，为写操作补齐幂等、状态查询、补偿与人工复核。

## License

本项目采用 [Apache License 2.0](LICENSE)。
