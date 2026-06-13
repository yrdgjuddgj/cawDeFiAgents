from __future__ import annotations

import json
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from .events import utc_now


def _json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True)


def _loads(value: str | None) -> Any:
    if not value:
        return None
    return json.loads(value)


REPORT_BODY_LIMIT = 160


def _clean_model_text(body: str) -> str:
    # 去掉模型内部推理标签和格式噪声，只保留可审计的可见输出。
    text = str(body or '').replace('\r', ' ').strip()
    text = re.sub(r'<think[^>]*>.*?</think>', ' ', text, flags=re.S | re.I)
    text = re.sub(r'</?think[^>]*>', ' ', text, flags=re.I)
    text = re.sub(r'```.*?```', ' ', text, flags=re.S)
    text = re.sub(r'(?m)^\s{0,3}[-*#>]+\s*', '', text)
    text = re.sub(r'`([^`]*)`', r'\1', text)
    return re.sub(r'\s+', ' ', text).strip(' -:：')


def _compact_report_body(body: str, limit: int = REPORT_BODY_LIMIT) -> str:
    # 前端只展示短决策，详细分析保存到 data.analysis。
    text = _clean_model_text(body)
    if not text:
        return '暂无报告内容。'
    for marker in ('本轮自主决策', '本轮决策', '本次决策', '执行摘要', '执行结果', '本次执行', '任务结果', '决策：', '已提交', '已派发', '已完成', '已准备', '已收取', '已退出', '已创建', '未执行', '持有并继续', '持有并持续观察', '等待 CAW', '等待授权', 'LLM 未配置', '任务已处理'):
        index = text.find(marker)
        if index >= 0:
            text = text[index:]
            break
    sentence_end = min([pos for pos in (text.find('。'), text.find(';'), text.find('；')) if pos >= 0] or [-1])
    if 0 <= sentence_end < limit:
        return text[: sentence_end + 1]
    if len(text) <= limit:
        return text
    clipped = text[:limit]
    cut = max(clipped.rfind(ch) for ch in ('。', '；', ';', '，', ','))
    if cut >= int(limit * 0.55):
        clipped = clipped[: cut + 1]
    return clipped.rstrip() + '...'


def _pact_approval_label(status: str) -> tuple[str, str]:
    # Pact 状态转成用户能直接理解的授权结果。
    normalized = re.sub(r'[^a-z0-9]+', '_', str(status or '').lower()).strip('_')
    if normalized in {'active'}:
        return 'approved', '已同意'
    if normalized in {'completed'}:
        return 'approved_completed', '已同意/已完成'
    if normalized in {'rejected', 'denied'}:
        return 'rejected', '已拒绝'
    if normalized == 'revoked':
        return 'revoked', '已撤销'
    if normalized == 'expired':
        return 'expired', '已过期'
    if normalized in {'pending_approval', 'pending', 'reviewing'}:
        return 'pending', '待批准'
    if normalized in {'submitting', 'submitted'}:
        return 'submitting', '提交中'
    return 'unknown', '未知'


@dataclass
class Database:
    path: Path

    def __post_init__(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def connect(self):
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def init(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS portfolio_goal (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    version INTEGER NOT NULL,
                    message TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS agent_state (
                    role TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    wallet_id TEXT,
                    address TEXT,
                    summary TEXT,
                    last_error TEXT,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    goal_version INTEGER NOT NULL,
                    sender TEXT NOT NULL,
                    receiver TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    status TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    result_json TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS pacts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    role TEXT NOT NULL,
                    external_pact_id TEXT,
                    name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    intent TEXT NOT NULL,
                    policies_json TEXT NOT NULL,
                    completion_json TEXT NOT NULL,
                    api_key TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS transactions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    role TEXT NOT NULL,
                    request_id TEXT NOT NULL UNIQUE,
                    pact_id TEXT,
                    chain_id TEXT NOT NULL,
                    operation TEXT NOT NULL,
                    status TEXT NOT NULL,
                    tx_hash TEXT,
                    payload_json TEXT NOT NULL,
                    result_json TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS positions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    role TEXT NOT NULL,
                    token_id TEXT,
                    pool_address TEXT,
                    status TEXT NOT NULL,
                    lower_tick INTEGER,
                    upper_tick INTEGER,
                    liquidity TEXT,
                    metadata_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS yield_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT NOT NULL,
                    apy_bps INTEGER NOT NULL,
                    risk_bps INTEGER NOT NULL,
                    adjusted_apy_bps INTEGER NOT NULL,
                    details_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS reports (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    role TEXT NOT NULL,
                    task_id INTEGER,
                    title TEXT NOT NULL,
                    body TEXT NOT NULL,
                    data_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS audit_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    level TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    message TEXT NOT NULL,
                    data_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )

    def set_agent_state(self, role: str, status: str, wallet_id: str = "", address: str = "", summary: str = "", last_error: str = "") -> None:
        now = utc_now()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO agent_state(role, status, wallet_id, address, summary, last_error, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(role) DO UPDATE SET
                    status = excluded.status,
                    wallet_id = excluded.wallet_id,
                    address = excluded.address,
                    summary = excluded.summary,
                    last_error = excluded.last_error,
                    updated_at = excluded.updated_at
                """,
                (role, status, wallet_id, address, summary, last_error, now),
            )

    def set_goal(self, message: str) -> dict[str, Any]:
        now = utc_now()
        current = self.get_goal()
        version = int(current["version"]) + 1 if current else 1
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO portfolio_goal(id, version, message, status, created_at, updated_at)
                VALUES (1, ?, ?, 'active', ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    version = excluded.version,
                    message = excluded.message,
                    status = 'active',
                    updated_at = excluded.updated_at
                """,
                (version, message, now, now),
            )
        return self.get_goal() or {}

    def get_goal(self) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM portfolio_goal WHERE id = 1").fetchone()
        return dict(row) if row else None

    def create_task(self, goal_version: int, sender: str, receiver: str, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        now = utc_now()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO tasks(goal_version, sender, receiver, kind, status, payload_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'created', ?, ?, ?)
                """,
                (goal_version, sender, receiver, kind, _json(payload), now, now),
            )
            task_id = int(cur.lastrowid)
        return self.get_task(task_id) or {}

    def update_task(self, task_id: int, status: str, result: dict[str, Any] | None = None) -> None:
        now = utc_now()
        with self.connect() as conn:
            conn.execute(
                "UPDATE tasks SET status = ?, result_json = COALESCE(?, result_json), updated_at = ? WHERE id = ?",
                (status, _json(result) if result is not None else None, now, task_id),
            )

    def get_task(self, task_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return self._decode_task(row) if row else None

    def list_tasks(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM tasks ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [self._decode_task(row) for row in rows]

    def next_task_for(self, receiver: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM tasks WHERE receiver = ? AND status IN ('created', 'accepted', 'running') ORDER BY id ASC LIMIT 1",
                (receiver,),
            ).fetchone()
        return self._decode_task(row) if row else None

    def upsert_pact(self, role: str, name: str, status: str, intent: str, policies: list[dict[str, Any]], completion: list[dict[str, Any]], external_pact_id: str = "", api_key: str = "") -> dict[str, Any]:
        now = utc_now()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO pacts(role, external_pact_id, name, status, intent, policies_json, completion_json, api_key, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (role, external_pact_id, name, status, intent, _json(policies), _json(completion), api_key, now, now),
            )
            pact_row_id = int(cur.lastrowid)
        return self.get_pact_by_row_id(pact_row_id) or {}

    def update_pact_status(self, external_pact_id: str, status: str, api_key: str = "") -> None:
        now = utc_now()
        with self.connect() as conn:
            conn.execute(
                "UPDATE pacts SET status = ?, api_key = COALESCE(NULLIF(?, ''), api_key), updated_at = ? WHERE external_pact_id = ?",
                (status, api_key, now, external_pact_id),
            )

    def get_pact_by_row_id(self, row_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM pacts WHERE id = ?", (row_id,)).fetchone()
        return self._decode_pact(row) if row else None

    def get_pact_by_external_id(self, pact_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM pacts WHERE external_pact_id = ?", (pact_id,)).fetchone()
        return self._decode_pact(row) if row else None

    def get_pact_api_key(self, pact_id: str) -> str:
        # 只供后端工具内部使用，API 返回仍会在 _decode_pact 中隐藏 api_key。
        with self.connect() as conn:
            row = conn.execute("SELECT api_key FROM pacts WHERE external_pact_id = ?", (pact_id,)).fetchone()
        return str(row["api_key"] or "") if row else ""

    def list_pacts(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM pacts ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [self._decode_pact(row) for row in rows]

    def record_transaction(self, role: str, request_id: str, pact_id: str, chain_id: str, operation: str, status: str, payload: dict[str, Any], result: dict[str, Any] | None = None, tx_hash: str = "") -> dict[str, Any]:
        now = utc_now()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO transactions(role, request_id, pact_id, chain_id, operation, status, tx_hash, payload_json, result_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(request_id) DO UPDATE SET
                    status = excluded.status,
                    tx_hash = COALESCE(NULLIF(excluded.tx_hash, ''), transactions.tx_hash),
                    result_json = excluded.result_json,
                    updated_at = excluded.updated_at
                """,
                (role, request_id, pact_id, chain_id, operation, status, tx_hash, _json(payload), _json(result or {}), now, now),
            )
        return self.get_transaction(request_id) or {}

    def get_transaction(self, request_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM transactions WHERE request_id = ?", (request_id,)).fetchone()
        return self._decode_transaction(row) if row else None

    def list_transactions(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM transactions ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [self._decode_transaction(row) for row in rows]

    def add_yield_snapshot(self, source: str, apy_bps: int, risk_bps: int, details: dict[str, Any]) -> dict[str, Any]:
        now = utc_now()
        adjusted = apy_bps - risk_bps
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO yield_snapshots(source, apy_bps, risk_bps, adjusted_apy_bps, details_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (source, apy_bps, risk_bps, adjusted, _json(details), now),
            )
            snapshot_id = int(cur.lastrowid)
            row = conn.execute("SELECT * FROM yield_snapshots WHERE id = ?", (snapshot_id,)).fetchone()
        return self._decode_json_row(row, ("details_json",))

    def list_yield_snapshots(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM yield_snapshots ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [self._decode_json_row(row, ("details_json",)) for row in rows]

    def upsert_position(self, role: str, status: str, metadata: dict[str, Any], token_id: str = "", pool_address: str = "", lower_tick: int | None = None, upper_tick: int | None = None, liquidity: str = "") -> dict[str, Any]:
        now = utc_now()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO positions(role, token_id, pool_address, status, lower_tick, upper_tick, liquidity, metadata_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (role, token_id, pool_address, status, lower_tick, upper_tick, liquidity, _json(metadata), now, now),
            )
            row = conn.execute("SELECT * FROM positions WHERE id = ?", (int(cur.lastrowid),)).fetchone()
        return self._decode_json_row(row, ("metadata_json",))

    def list_positions(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM positions ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [self._decode_json_row(row, ("metadata_json",)) for row in rows]

    def add_report(self, role: str, title: str, body: str, data: dict[str, Any], task_id: int | None = None) -> dict[str, Any]:
        now = utc_now()
        summary = _compact_report_body(body)
        report_data = dict(data or {})
        report_data.setdefault("analysis", _clean_model_text(body))
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO reports(role, task_id, title, body, data_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (role, task_id, title, summary, _json(report_data), now),
            )
            row = conn.execute("SELECT * FROM reports WHERE id = ?", (int(cur.lastrowid),)).fetchone()
        return self._decode_report(row)

    def list_reports(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM reports ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [self._decode_report(row) for row in rows]

    def add_audit(self, level: str, actor: str, message: str, data: dict[str, Any] | None = None) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO audit_logs(level, actor, message, data_json, created_at) VALUES (?, ?, ?, ?, ?)",
                (level, actor, message, _json(data or {}), utc_now()),
            )

    def list_audits(self, limit: int = 200) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM audit_logs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [self._decode_json_row(row, ("data_json",)) for row in rows]

    def list_agent_states(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM agent_state ORDER BY role ASC").fetchall()
        return [dict(row) for row in rows]

    def _decode_task(self, row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        item["payload"] = _loads(item.pop("payload_json"))
        item["result"] = _loads(item.pop("result_json"))
        return item

    def _decode_pact(self, row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        item["policies"] = _loads(item.pop("policies_json")) or []
        item["completion"] = _loads(item.pop("completion_json")) or []
        item["approval_status"], item["approval_label"] = _pact_approval_label(item.get("status", ""))
        if item.get("api_key"):
            item["api_key"] = "***"
        return item

    def _decode_report(self, row: sqlite3.Row) -> dict[str, Any]:
        item = self._decode_json_row(row, ("data_json",))
        data = item.get("data") or {}
        if "analysis" not in data:
            data["analysis"] = _clean_model_text(item.get("body", ""))
            item["data"] = data
        item["body"] = _compact_report_body(item.get("body", ""))
        item["summary"] = item["body"]
        return item

    def _decode_transaction(self, row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        item["payload"] = _loads(item.pop("payload_json")) or {}
        item["result"] = _loads(item.pop("result_json")) or {}
        return item

    def _decode_json_row(self, row: sqlite3.Row, keys: Iterable[str]) -> dict[str, Any]:
        item = dict(row)
        for key in keys:
            decoded_key = key.removesuffix("_json")
            item[decoded_key] = _loads(item.pop(key)) or {}
        return item

