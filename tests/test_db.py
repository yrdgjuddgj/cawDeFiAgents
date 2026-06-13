from backend.app.db import Database


def test_goal_versions_increment(tmp_path):
    db = Database(tmp_path / "agent.sqlite3")
    db.init()
    first = db.set_goal("first")
    second = db.set_goal("second")
    assert first["version"] == 1
    assert second["version"] == 2
    assert db.get_goal()["message"] == "second"


def test_task_lifecycle(tmp_path):
    db = Database(tmp_path / "agent.sqlite3")
    db.init()
    task = db.create_task(1, "yield_optimizer", "lp_manager", "manage_lp", {"x": 1})
    assert task["status"] == "created"
    assert db.next_task_for("lp_manager")["id"] == task["id"]
    db.update_task(task["id"], "completed", {"ok": True})
    updated = db.get_task(task["id"])
    assert updated["status"] == "completed"
    assert updated["result"] == {"ok": True}



def test_report_splits_short_decision_and_saved_analysis(tmp_path):
    db = Database(tmp_path / "agent.sqlite3")
    db.init()
    long_body = "# 决策报告\n" + "这是详细分析。" * 20 + "本轮自主决策：持有并持续观察。后续按策略周期复查。"
    report = db.add_report("yield_optimizer", "测试报告", long_body, {"raw": long_body})

    assert report["summary"] == report["body"]
    assert report["body"] == "本轮自主决策：持有并持续观察。"
    assert "这是详细分析" in report["data"]["analysis"]
    assert report["created_at"]


def test_pact_approval_labels(tmp_path):
    db = Database(tmp_path / "agent.sqlite3")
    db.init()
    active = db.upsert_pact("yield_optimizer", "Aave", "Active", "intent", [], [])
    pending = db.upsert_pact("lp_manager", "LP", "Pending Approval", "intent", [], [])
    rejected = db.upsert_pact("lp_manager", "LP", "Rejected", "intent", [], [])

    assert active["approval_label"] == "已同意"
    assert pending["approval_label"] == "待批准"
    assert rejected["approval_label"] == "已拒绝"


def test_report_strips_think_tags(tmp_path):
    db = Database(tmp_path / "agent.sqlite3")
    db.init()
    report = db.add_report("yield_optimizer", "测试", "<think>内部推理</think>本轮决策：继续监控。</think>", {})

    assert "think" not in report["body"].lower()
    assert "内部推理" not in report["body"]
    assert "内部推理" not in report["data"]["analysis"]
    assert "本轮决策" in report["body"]


def test_lp_manager_report_splits_summary_and_full_analysis(tmp_path):
    db = Database(tmp_path / "agent.sqlite3")
    db.init()
    body = "详细分析：当前 LP 价格接近区间中部，手续费未达到收取阈值。执行结果：继续持有 LP 头寸。下一步等待下一轮巡检。"
    report = db.add_report("lp_manager", "LP Manager 执行报告", body, {"task_id": 7})

    assert report["body"] == "执行结果：继续持有 LP 头寸。"
    assert "当前 LP 价格接近区间中部" in report["data"]["analysis"]
    assert report["data"]["task_id"] == 7
