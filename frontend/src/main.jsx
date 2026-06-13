import React, { useEffect, useMemo, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { AlertTriangle, ArrowRightLeft, Bot, CheckCircle2, Coins, FileText, KeyRound, Loader2, Send, Shield, Wallet } from 'lucide-react';
import './styles.css';

const API = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000';

async function fetchJson(path) {
  const response = await fetch(`${API}${path}`);
  if (!response.ok) throw new Error(`${path} ${response.status}`);
  return response.json();
}

async function fetchJsonOr(path, fallback) {
  try {
    return await fetchJson(path);
  } catch (error) {
    console.error(error);
    return fallback;
  }
}

function formatBps(value) {
  if (value === undefined || value === null) return 'n/a';
  return `${(Number(value) / 100).toFixed(2)}%`;
}

function formatSeth(value) {
  const amount = Number(value || 0);
  if (!Number.isFinite(amount)) return '0';
  return amount.toLocaleString('zh-CN', { maximumFractionDigits: 6 });
}

function cleanThinkText(value) {
  return String(value || '')
    .replace(/<think[^>]*>[\s\S]*?<\/think>/gi, ' ')
    .replace(/<\/?think[^>]*>/gi, ' ')
    .replace(/\s+/g, ' ')
    .trim();
}

const STATUS_TEXT = {
  ready: '就绪',
  blocked: '阻塞',
  active: '已同意',
  completed: '已完成',
  idle: '空闲',
  failed: '失败',
  rejected: '已拒绝',
  denied: '已拒绝',
  revoked: '已撤销',
  expired: '已过期',
  running: '运行中',
  created: '已创建',
  accepted: '已接受',
  submitting: '提交中',
  submitted: '已提交',
  pending_approval: '待批准',
  waiting_pact: '等待授权',
  submitted_tx: '交易已提交',
  pending: '待处理',
  info: '信息',
  warning: '警告',
  error: '错误',
  unknown: '未知',
};

const EVENT_TEXT = {
  runtime_ready: '运行时就绪',
  runtime_blocked: '运行被阻塞',
  runtime_error: '运行异常',
  goal_updated: '目标已更新',
  task_created: '任务已创建',
  report_created: '报告已生成',
  pact_submitted: '授权已提交',
  transaction_submitted: '交易已提交',
  transaction_failed: '交易失败',
  yield_snapshot: '收益快照',
  agent_turn_completed: 'Agent 巡检完成',
};

const TASK_TEXT = {
  manage_lp_position: '管理 LP 头寸',
  collect_fees: '收取 LP 手续费',
  close_position: '退出 LP 头寸',
  rebalance: '执行再平衡',
  return_funds: '返还闲置资金',
};

function normalizeStatus(status) {
  return String(status || 'unknown').toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '');
}

function statusText(status) {
  const value = String(status || 'unknown');
  if (value.startsWith('v')) return value;
  const normalized = normalizeStatus(value);
  return STATUS_TEXT[normalized] || value;
}

function eventText(type) {
  return EVENT_TEXT[type] || type || '未知事件';
}

function taskText(task) {
  const kind = task?.kind || '';
  const payload = task?.payload || {};
  if (kind === 'manage_lp_position') {
    if (payload.allocation_signal === 'lp_manager') return '按收益信号管理 LP 头寸';
    return '检查并维护 LP 头寸';
  }
  return TASK_TEXT[kind] || '处理 Agent 协作任务';
}

function taskMeta(task) {
  const sender = roleText(task.sender);
  const receiver = roleText(task.receiver);
  return `${sender} → ${receiver}`;
}

function stripVersion(value) {
  return String(value || '').replace(/\s+v\d+\b/gi, '').replace(/版本\s*\d+/g, '').trim();
}

function pactSummary(pact) {
  const text = stripVersion(cleanThinkText(pact.intent || pact.name || ''));
  if (/aave|weth|lending|deposit|withdraw/i.test(text)) return '申请管理 Aave WETH/SETH lending 授权';
  if (/uniswap|lp|position|mint|collect|liquidity|swap/i.test(text)) return '申请管理 Uniswap V3 LP 授权';
  if (/transfer|转账|lp manager/i.test(text)) return '申请 Agent 间资金转移授权';
  if (text) return text.length > 38 ? `${text.slice(0, 38)}...` : text;
  return '申请 CAW 钱包操作授权';
}

function pactRequestKey(pact) {
  return [pact.role, pact.name, pact.intent]
    .map((value) => cleanThinkText(value).toLowerCase())
    .join('|')
    .trim();
}

function isSubmittingPact(pact) {
  const status = normalizeStatus(pact.status);
  return status === 'submitting' || status === 'submitted';
}

function roleText(role) {
  if (role === 'yield_optimizer') return 'Yield Optimizer Agent';
  if (role === 'lp_manager') return 'LP Manager Agent';
  return role || '未知 Agent';
}

function shortTime(value) {
  if (!value) return '未知时间';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString('zh-CN', { hour12: false });
}

function StatusPill({ status, label, size = 'normal' }) {
  const normalized = normalizeStatus(status);
  return <span className={`pill ${normalized} ${size === 'large' ? 'large' : ''}`}>{label || statusText(status)}</span>;
}

function Section({ title, icon: Icon, children }) {
  return (
    <section className="section">
      <div className="section-title">
        <Icon size={18} />
        <h2>{title}</h2>
      </div>
      {children}
    </section>
  );
}

function AgentPanel({ agent, balance, report }) {
  return (
    <div className={`agent-panel ${agent.role}`}>
      <div className="agent-head">
        <div>
          <h3>{roleText(agent.role)}</h3>
          <p>{agent.summary || '等待状态更新'}</p>
        </div>
        <StatusPill status={agent.status} size="large" />
      </div>

      <div className="agent-balance">
        <span>管理的 SETH</span>
        <strong>{balance?.success === false && !balance?.amount ? '正在查询' : formatSeth(balance?.amount)} <small>SETH</small></strong>
        {balance?.refreshing || balance?.stale ? <p className="balance-note">正在更新余额</p> : null}
      </div>

      <div className="kv">
        <span>Sepolia 地址</span>
        <strong>{agent.address || '不可用'}</strong>
      </div>

      <div className="agent-report">
        <div className="agent-report-title">
          <FileText size={16} />
          <span>最新运行报告</span>
        </div>
        {report ? (
          <article>
            <strong>{report.title}</strong>
            <span className="report-time">输出时间：{shortTime(report.created_at)}</span>
            <p>{cleanThinkText(report.summary || report.body)}</p>
          </article>
        ) : (
          <p className="empty">暂无报告。</p>
        )}
      </div>

      {agent.last_error ? <div className="error-text">{agent.last_error}</div> : null}
    </div>
  );
}

function App() {
  const [status, setStatus] = useState(null);
  const [tasks, setTasks] = useState([]);
  const [pacts, setPacts] = useState([]);
  const [reports, setReports] = useState([]);
  const [sethBalances, setSethBalances] = useState({});
  const [transactions, setTransactions] = useState([]);
  const [snapshots, setSnapshots] = useState([]);
  const [message, setMessage] = useState('');
  const [sending, setSending] = useState(false);
  const [events, setEvents] = useState([]);

  const refresh = async () => {
    const statusData = await fetchJsonOr('/api/status', null);
    if (statusData) setStatus(statusData);

    const [taskData, pactData, reportData, balanceData, txData, snapshotData] = await Promise.all([
      fetchJsonOr('/api/tasks', { tasks }),
      fetchJsonOr('/api/pacts', { pacts }),
      fetchJsonOr('/api/reports', { reports }),
      fetchJsonOr('/api/agent-seth-balances', { balances: sethBalances }),
      fetchJsonOr('/api/transactions', { transactions }),
      fetchJsonOr('/api/yield-snapshots', { snapshots }),
    ]);
    setTasks(taskData.tasks || []);
    setPacts(pactData.pacts || []);
    setReports(reportData.reports || []);
    setSethBalances(balanceData.balances || {});
    setTransactions(txData.transactions || []);
    setSnapshots(snapshotData.snapshots || []);
  };

  useEffect(() => {
    refresh().catch(console.error);
    const timer = setInterval(() => refresh().catch(console.error), 8000);
    const source = new EventSource(`${API}/api/events`);
    source.onmessage = (event) => {
      const parsed = JSON.parse(event.data);
      setEvents((items) => [parsed, ...items].slice(0, 40));
      refresh().catch(console.error);
    };
    source.onerror = () => source.close();
    return () => {
      clearInterval(timer);
      source.close();
    };
  }, []);

  const latestAave = useMemo(() => snapshots.find((item) => item.source?.includes('aave')), [snapshots]);
  const latestLp = useMemo(() => snapshots.find((item) => item.source?.includes('uniswap')), [snapshots]);
  const orderedAgents = useMemo(() => {
    const rank = { yield_optimizer: 0, lp_manager: 1 };
    return [...(status?.agents || [])].sort((a, b) => (rank[a.role] ?? 9) - (rank[b.role] ?? 9));
  }, [status]);
  const latestReportByRole = useMemo(() => {
    const result = {};
    for (const report of reports) {
      if (!result[report.role]) result[report.role] = report;
    }
    return result;
  }, [reports]);
  const uniquePacts = useMemo(() => {
    const requestsWithCawResult = new Set(
      pacts
        .filter((pact) => pact.external_pact_id)
        .map((pact) => pactRequestKey(pact))
        .filter(Boolean)
    );
    const seen = new Set();
    const result = [];
    for (const pact of pacts) {
      const requestKey = pactRequestKey(pact);
      if (!pact.external_pact_id && isSubmittingPact(pact) && requestsWithCawResult.has(requestKey)) continue;
      const key = pact.external_pact_id || requestKey || `local-${pact.id}`;
      if (seen.has(key)) continue;
      seen.add(key);
      result.push(pact);
    }
    return result;
  }, [pacts]);

  const submitGoal = async (event) => {
    event.preventDefault();
    if (!message.trim()) return;
    setSending(true);
    try {
      await fetch(`${API}/api/chat`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ message }),
      });
      setMessage('');
      await refresh();
    } finally {
      setSending(false);
    }
  };

  return (
    <main>
      <header className="topbar">
        <div>
          <h1>CAW 多 Agent DeFi 投资组合</h1>
          <p>Sepolia · Cobo Agentic Wallet · A2A Runtime</p>
        </div>
        <div className={`network ${status?.ready ? 'ready' : 'blocked'}`}>
          {status?.ready ? <CheckCircle2 size={18} /> : <AlertTriangle size={18} />}
          <span>{status?.ready ? '就绪' : '阻塞'}</span>
        </div>
      </header>

      {!status?.ready ? (
        <div className="warning-band">
          <Shield size={20} />
          <div>
            <strong>需要两个真实 Cobo Agentic Wallet</strong>
            <p>{status?.wallet_gate_message || '系统不能使用虚拟钱包运行。请配置 YIELD_CAW_* 和 LP_CAW_* 环境变量。'}</p>
          </div>
        </div>
      ) : null}

      <form className="command" onSubmit={submitGoal}>
        <input
          value={message}
          onChange={(event) => setMessage(event.target.value)}
          placeholder="输入新的持续投资目标，例如：保留 30% SETH，其余比较 Aave WETH 与 LP 收益后自主配置"
        />
        <button disabled={sending || !message.trim()} title="更新目标" aria-label="更新目标">
          {sending ? <Loader2 className="spin" size={18} /> : <Send size={18} />}
          <span>更新目标</span>
        </button>
      </form>

      <div className="current-goal">
        <span>当前目标</span>
        <strong>{status?.goal?.message || '尚未设置'}</strong>
        {status?.goal ? <StatusPill status={`v${status.goal.version}`} /> : null}
      </div>

      <div className="grid two agents-grid">
        {orderedAgents.map((agent) => (
          <AgentPanel
            key={agent.role}
            agent={agent}
            balance={sethBalances[agent.role]}
            report={latestReportByRole[agent.role]}
          />
        ))}
      </div>

      <div className="grid two">
        <Section title="收益信号" icon={Coins}>
          <div className="signal-grid">
            <div>
              <span>Aave WETH/SETH</span>
              <strong>{formatBps(latestAave?.adjusted_apy_bps)}</strong>
              <p>风险调整后</p>
            </div>
            <div>
              <span>Uniswap V3 LP</span>
              <strong>{formatBps(latestLp?.adjusted_apy_bps)}</strong>
              <p>风险调整后</p>
            </div>
          </div>
        </Section>

        <Section title="授权 Pacts" icon={KeyRound}>
          <div className="list">
            {uniquePacts.slice(0, 2).map((pact) => (
              <div className="row pact-row" key={pact.id}>
                <div>
                  <strong>{pactSummary(pact)}</strong>
                  <span>{roleText(pact.role)} · {pact.updated_at ? `更新时间 ${shortTime(pact.updated_at)}` : '等待状态'}</span>
                </div>
                <StatusPill status={pact.status} label={pact.approval_label} />
              </div>
            ))}
            {!uniquePacts.length ? <p className="empty">暂无授权记录。</p> : null}
          </div>
        </Section>
      </div>

      <div className="grid two">
        <Section title="A2A 任务" icon={Bot}>
          <div className="list">
            {tasks.slice(0, 8).map((task) => (
              <div className="row" key={task.id}>
                <div>
                  <strong>任务 #{task.id}：{taskText(task)}</strong>
                  <span>{taskMeta(task)}</span>
                </div>
                <StatusPill status={task.status} />
              </div>
            ))}
            {!tasks.length ? <p className="empty">暂无任务。</p> : null}
          </div>
        </Section>

        <Section title="交易记录" icon={ArrowRightLeft}>
          <div className="list">
            {transactions.slice(0, 8).map((tx) => (
              <div className="row" key={tx.id}>
                <div>
                  <strong>{tx.operation === 'contract_call' ? '合约调用' : tx.operation === 'transfer' ? '转账' : tx.operation}</strong>
                  <span>{tx.request_id}</span>
                </div>
                <StatusPill status={tx.status} />
              </div>
            ))}
            {!transactions.length ? <p className="empty">暂无交易记录。</p> : null}
          </div>
        </Section>
      </div>

      <Section title="运行事件" icon={Wallet}>
        <div className="event-log">
          {events.slice(0, 12).map((item, index) => (
            <div key={`${item.created_at}-${index}`}>
              <strong>{eventText(item.type)}</strong>
              <span>{shortTime(item.created_at)}</span>
            </div>
          ))}
          {!events.length ? <p className="empty">等待事件。</p> : null}
        </div>
      </Section>

    </main>
  );
}

createRoot(document.getElementById('root')).render(<App />);

