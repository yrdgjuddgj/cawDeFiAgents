# CAW DeFi Portfolio Dual Agent 项目说明

## 1. 项目背景

本项目是一个运行在真实 Web3 测试网环境中的 DeFi 投资组合双 Agent 系统。它使用两个独立的 Cobo Agentic Wallet 分别托管两个 Agent 的操作权限：

- Yield Optimizer Agent：负责全局组合管理，查询收益信号、比较策略、决定资金配置、申请 CAW Pact 授权，并向 LP Manager Agent 分配资金。
- LP Manager Agent：负责 Uniswap V3 LP 头寸执行，接收 Yield Optimizer Agent 的任务，处理建仓、手续费收取、reposition、退出和返还资金。

系统强调真正的 Agent-to-Agent 工作关系：Yield Optimizer Agent 负责策略与资金调度，LP Manager Agent 负责 LP 头寸执行细节。两个 Agent 各自使用独立真实 CAW 钱包，所有链上动作都必须通过 CAW Pact 授权，不能使用虚拟钱包或本地私钥模拟。

默认链为 Ethereum Sepolia，CAW chain id 为 `SETH`。

查看[系统架构图](Architecture.html)了解更多细节。

## 2. 安装 / 运行方式

### 2.1 前置条件

需要准备：

- Python 3.11+
- Node.js 18+
- 两个真实 Cobo Agentic Wallet
- 每个钱包对应的 CAW API URL、API key、Wallet ID
- Sepolia RPC URL
- OpenAI-compatible LLM API key 和模型配置
- Sepolia 测试资产，例如 `SETH`

### 2.2 安装后端依赖

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
```

### 2.3 安装前端依赖

```bash
npm --prefix frontend install
```

### 2.4 配置环境变量

复制示例配置：

```bash
cp .env.example .env
```

至少需要配置这些变量：

```env
LLM_BASE_URL=
LLM_API_KEY=
LLM_MODEL=gpt-4.1-mini

YIELD_CAW_API_URL=https://api.agenticwallet.cobo.com
YIELD_CAW_API_KEY=
YIELD_CAW_WALLET_ID=

LP_CAW_API_URL=https://api.agenticwallet.cobo.com
LP_CAW_API_KEY=
LP_CAW_WALLET_ID=

CHAIN_ID=SETH
NATIVE_TOKEN_ID=SETH
SEPOLIA_RPC_URL=
```

Uniswap V3 Sepolia 池配置示例：

```env
UNISWAP_POOL_FEE=10000
UNISWAP_POOL_ADDRESS=0x6418EEC70f50913ff0d756B48d32Ce7C02b47C47
```

如果使用默认 0.3% fee tier，也可以配置：

```env
UNISWAP_POOL_FEE=3000
UNISWAP_POOL_ADDRESS=0x6Ce0896eAE6D4BD668fDe41BB784548fb8F59b50
```

### 2.5 启动后端

```bash
source .venv/bin/activate
uvicorn backend.app.main:app --host 0.0.0.0 --port 8000 --reload
```

后端启动时会校验两个真实 CAW 钱包。如果缺少任意一个钱包配置、两个 Agent 使用同一个钱包、或钱包没有 Sepolia 地址，系统会进入阻塞状态，不会用虚拟钱包代替运行。

### 2.6 启动前端

```bash
npm run dev
```

默认前端地址：

```text
http://localhost:5173
```

默认后端地址：

```text
http://localhost:8000
```

### 2.7 测试与检查

```bash
.venv/bin/pytest -q
.venv/bin/ruff check backend tests
npm --prefix frontend run build
```

## 3. 核心功能

### 3.1 双 Agent 投资组合运行

- 用户在前端输入持续投资目标或偏好。
- 目标或偏好会持久化到 SQLite，并递增版本。
- 用户更新目标后，Yield Optimizer Agent 会立即被唤醒并运行。
- 后台 worker 持续执行收益查询、策略决策、Pact 检查、交易提交和任务派发。

### 3.2 Yield Optimizer Agent

负责：

- 查询 Yield Optimizer 钱包余额。
- 查询 Aave V3 Sepolia WETH/SETH lending APY。
- 查询 Uniswap V3 Sepolia LP 收益信号。
- 计算风险调整后收益。
- 决定现金保留、Aave lending、LP Manager 分配。
- 向 LP Manager Agent 分配 `SETH`。
- 提交和复用 CAW Pact。
- 在 Pact 已批准后执行转账。
- 给 LP Manager Agent 派发结构化 A2A 任务。

### 3.3 LP Manager Agent

负责：

- 接收 Yield Optimizer Agent 的 LP 管理任务。
- 查询 LP Manager 钱包余额。
- 管理 Uniswap V3 LP 操作，包括 approve、mint、collect、decrease、burn、swap。
- 根据任务自主选择 LP 操作细节。
- 使用 CAW Pact 执行链上操作。
- 输出执行报告。
- 将手续费或闲置资金返还 Yield Optimizer Agent。

### 3.4 CAW Pact 权限管理

- 每个 Agent 使用独立 CAW 钱包。
- 每个 Agent 分别申请自己的 CAW Pact。
- Agent 间转账 Pact 使用 `SETH`，并设置 `tx_count=1`，执行一次后完成。
- 工具层会先查询已有 Pact，避免重复提交。
- 如果已有 `pending_approval` Pact，Agent 会等待用户批准。
- 如果已有 `active` Pact，Agent 会复用 `pact_id` 和 `pact_api_key` 直接执行交易。
- 如果目标包含“只转一次 / 一次性 / only once”，当前目标版本已有转账提交记录后，工具层会阻止重复转账和重复授权申请。

### 3.5 前端 Dashboard

前端展示：

- 两个 Agent 的状态。
- 每个 Agent 管理的 SETH 数量。
- 当前用户目标。
- 最新运行报告摘要。
- 收益信号。
- 最新授权 Pact 状态。
- A2A 任务。
- 交易记录。
- 实时运行事件。

## 4. 技术架构

### 4.1 后端

后端使用：

- FastAPI：REST API 和 SSE 事件流。
- LangChain：构建 Yield Optimizer Agent 和 LP Manager Agent。
- SQLite：持久化目标、状态、任务、Pact、交易、收益快照、报告、审计日志。
- Web3.py：读取 Sepolia 链上协议状态和构造链上调用数据。
- Cobo Agentic Wallet SDK：提交 Pact、查询 Pact、发起转账和合约调用。

主要目录：

```text
backend/app/
  main.py              FastAPI 入口
  config.py            环境变量和协议配置
  db.py                SQLite 持久化
  caw.py               Cobo Agentic Wallet wrapper
  events.py            SSE 事件总线
  api/routes.py        REST API / SSE 路由
  agents/runtime.py    双 Agent 运行循环
  agents/tools.py      LangChain 工具面
  defi/aave.py         Aave V3 Sepolia adapter
  defi/uniswap.py      Uniswap V3 Sepolia adapter
  defi/abi.py          ABI calldata 编码工具
```

### 4.2 前端

前端使用：

- Vite
- React
- lucide-react icons
- REST polling + SSE 实时事件

主要目录：

```text
frontend/
  index.html
  src/main.jsx
  src/styles.css
```

### 4.3 数据流

```text
用户目标
  -> /api/chat
  -> SQLite portfolio_goal
  -> AgentRuntime wake
  -> Yield Optimizer Agent
  -> LangChain tools
  -> CAW Pact / DeFi adapters / A2A task queue
  -> SQLite 持久化
  -> REST API + SSE
  -> React Dashboard
```

### 4.4 A2A 工作关系

A2A 任务通过 SQLite task queue 持久化，典型状态包括：

```text
created -> accepted -> running -> waiting_pact -> submitted_tx -> completed / failed
```

Yield Optimizer Agent 只派发策略任务，不直接管理 Uniswap V3 NFT LP 细节。LP Manager Agent 接收任务后，自主处理 LP 具体执行。

## 5. 使用到的 API / SDK / AI 工具

### 5.1 Cobo Agentic Wallet

使用：

- `cobo-agentic-wallet[langchain]`
- CAW API URL / API key / Wallet ID
- CAW Pact 授权模型
- CAW token transfer
- CAW contract call
- CAW pact query / status refresh

用途：

- 钱包门禁校验。
- Sepolia 地址和余额读取。
- Pact 提交和授权状态刷新。
- Pact-scoped API key 执行受限交易。
- Agent 间 `SETH` 转账。
- Aave / Uniswap 合约调用。

### 5.2 LangChain

使用：

- `langchain`
- `langchain-core`
- `langchain-openai`
- `StructuredTool`
- `create_agent`
- `ChatOpenAI`

用途：

- 构建两个可调用工具的 LLM Agent。
- 将 CAW、DeFi、A2A、报告写入能力暴露为结构化工具。
- 支持 OpenAI-compatible LLM 服务。

### 5.3 OpenAI-compatible LLM API

通过这些变量配置：

```env
LLM_BASE_URL=
LLM_API_KEY=
LLM_MODEL=
LLM_TEMPERATURE=0.2
```

用途：

- Yield Optimizer Agent 生成策略决策。
- LP Manager Agent 生成 LP 执行方案。
- Agent 自主选择调用哪些工具。
- 生成运行报告和执行摘要。

### 5.4 Web3 / DeFi 协议

使用：

- `web3`
- `eth-abi`
- `eth-utils`
- Ethereum Sepolia RPC
- Aave V3 Sepolia contracts
- Uniswap V3 Sepolia contracts

用途：

- 读取 Aave WETH reserve data。
- 构造 Aave WETH Gateway deposit / withdraw calldata。
- 读取 Uniswap V3 pool `slot0` 和 `liquidity`。
- 构造 Uniswap V3 approve、mint、collect、decrease、burn、swap calldata。

### 5.5 FastAPI API

主要 API：

```text
GET  /api/status
POST /api/chat
GET  /api/agents
GET  /api/tasks
GET  /api/pacts
GET  /api/positions
GET  /api/reports
GET  /api/agent-seth-balances
GET  /api/transactions
GET  /api/yield-snapshots
GET  /api/events
```

`/api/events` 使用 Server-Sent Events，向前端推送 Agent 状态、Pact 状态、交易状态、收益快照和运行日志。

## 6. 安全与限制

- 项目必须使用两个真实 CAW 钱包，不能用虚拟钱包运行。
- 后端不会持有或管理私钥。
- 所有链上操作都必须通过 CAW Pact 授权。
- Pact 权限尽量最小化：限制链、token、目标地址或合约地址。
- 当前 Uniswap LP APR 默认仍可使用配置估算值；如需完整真实历史 fee APR，需要接入 subgraph 或自建 event indexer。
- 这是测试网项目，默认运行在 Ethereum Sepolia，不应直接用于主网资金管理。
