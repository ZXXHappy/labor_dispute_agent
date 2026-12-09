"""真实同批次 MySQL/Milvus 检索；使用真实缓存向量，不伪造召回结果。"""

import json
import os
from collections import defaultdict
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter

import pytest

from backend.app.service.embedding_ingestion import EmbeddingCache
from backend.app.service.knowledge import V4KnowledgeBase
from backend.app.service.cases import CaseRepository, CaseService
from backend.evaluate_legal_v4 import EvaluationQueryCache
from tests.planning_support import issue_draft
from tests.test_agent_execution import ExecutionModel
from tests.test_phase3 import mysql_business


@pytest.fixture
async def real_agent(tmp_path, analyzer_factory, blocking_io, mysql_business):
    settings, database = mysql_business
    settings = replace(settings, checkpoint_db_path=tmp_path / "real-agent.sqlite3")
    knowledge = await blocking_io.run(V4KnowledgeBase, settings)
    analyzer = await analyzer_factory(settings, knowledge)
    CaseService(CaseRepository(database), analyzer, blocking_io)
    await knowledge.check_ready()
    return analyzer, knowledge, settings


@pytest.mark.mysql
@pytest.mark.milvus
@pytest.mark.parametrize("multiple", [False, True])
async def test_real_issue_retrieval_gold_region_and_single_parent_restore(real_agent, multiple):
    analyzer, knowledge, settings = real_agent
    gold = json.loads(Path("evaluation/chunk_size/gold.json").read_text("utf-8"))[:3]
    cache = EmbeddingCache(Path("data/legal_v4/embedding_cache_v2"), settings.embedding_model, settings.embedding_dimension)
    assert all(cache.get(row["query"], "query") for row in gold)
    knowledge.embeddings = EvaluationQueryCache(cache, knowledge.embeddings)
    issues = [issue_draft("解除条件", retrieval_queries=[row["query"] for row in gold[:2]] if multiple else [gold[0]["query"]],
                          second_query_reason="补充另一种解除事由" if multiple else None)]
    if multiple:
        issues.append(issue_draft("经济补偿规则", retrieval_queries=[gold[2]["query"]]))
    analyzer.model = ExecutionModel(issues, facts={"工作地点": "广东省深圳市"})
    calls = []
    restore = knowledge.arecover_provisions

    async def counted(ids, **kwargs):
        calls.append(list(ids))
        return await restore(ids, **kwargs)
    knowledge.arecover_provisions = counted
    response = await analyzer.case_service.turn("咨询一般法律规则，不需要试算")
    assert response["status"] == "succeeded"
    state = await analyzer.get_conversation(response["case_id"])
    assert len(calls) == (1 if multiple else 0)
    if calls:
        assert len(calls[0]) == len(set(calls[0]))
    pids = {row["provision_id"] for row in state["retrieved"]}
    assert gold[0]["expected_provision_id"] in pids
    if multiple:
        assert gold[2]["expected_provision_id"] in pids
    assert sum(len(row["text"]) for row in state["retrieved"]) <= 12000
    originals = {row["provision_id"]: row for row in json.loads(Path("data/legal_v4/provisions.json").read_text("utf-8"))}
    for row in state["retrieved"]:
        assert row["text"] == originals[row["provision_id"]]["text"]
        assert row["region_level"] == "national" or row["province"] == "广东省" and (row["region_level"] == "provincial" or row["city"] == "深圳市")
    print(json.dumps({"real_retrieval": "multi" if multiple else "single", "provisions": len(pids),
                      "parent_restore_batches": len(calls), "rerank_fallbacks": [row["trace"].get("fallback_reason") for row in state["retrieval_records"].values()]}, ensure_ascii=False))


LIVE_CASES = [
    "仅咨询一般法律规则，不判断我的个案事实：公司拖欠工资与一直未签书面劳动合同，劳动者分别有哪些权利？请分开分析两个争议，不计算金额。",
    "仅做明确选择的N方案条件试算，不要求认定现实法律责任。已确认入职日期2023-01-01、解除日期2026-01-01，计入工龄36个月整；解除前平均应得月工资9000元，当地最低月工资2500元，上年度职工月平均工资10000元。这些是固定测试标准，不对应真实地区年度。假设双方协商解除且公司同意给付N，请调用现有工具试算。",
    "仅按明确给定条件作假设试算，不要求判断现实请求权是否成立。已确认拖欠工资本金合计5000元；未签合同二倍工资差额应补3个月，该项专用月工资基数9000元；未休应补年假3天，该项专用平均月工资8700元，正常工资已付，补付倍数明确为2。请分开分析和计算这三个独立争议，数值都已经确认，不涉及解除。",
    "仅在以下明确假设条件下试算加班工资，不认定真实法律责任：已确认适用标准工时制，加班月工资基数8700元，单位安排加班，日期类型与补休均已确认。请计算以下实际提供的测试考勤 CSV，不另算补偿：\nwork_date,started_at,ended_at,break_minutes,day_type,compensatory_leave_minutes\n2025-01-01,2025-01-01T09:00,2025-01-01T18:00,60,statutory_holiday,0\n2025-01-02,2025-01-02T09:00,2025-01-02T20:00,60,workday,0\n2025-01-04,2025-01-04T09:00,2025-01-04T18:00,60,rest_day,120\n",

]


@pytest.mark.mysql
@pytest.mark.milvus
@pytest.mark.skipif(os.getenv("RUN_RETRIEVAL_GOLD") != "1", reason="显式启用44问真实检索回归")
async def test_all_gold_queries_through_parallel_issue_workflow(real_agent, tmp_path):
    analyzer, knowledge, settings = real_agent
    gold = json.loads(Path("evaluation/chunk_size/gold.json").read_text("utf-8"))
    originals = {row["provision_id"]: row for row in json.loads(Path("data/legal_v4/provisions.json").read_text("utf-8"))}
    cache = EmbeddingCache(Path("data/legal_v4/embedding_cache_v2"), settings.embedding_model, settings.embedding_dimension)
    knowledge.embeddings = EvaluationQueryCache(cache, knowledge.embeddings)
    scopes = defaultdict(list)
    for row in gold:
        scopes[(row["province"], row["city"])].append(row)
    results = []
    for (province, city), rows in scopes.items():
        for start in range(0, len(rows), 3):
            batch = rows[start:start + 3]
            issues = [issue_draft(f"检索回归-{row['id']}", retrieval_queries=[row["query"]]) for row in batch]
            analyzer.model = ExecutionModel(issues, facts={"工作地点": (province or "") + (city or "")} if province else {})
            response = await analyzer.case_service.turn("仅按给定计划检索，不作金额计算")
            assert response["status"] == "succeeded"
            state = await analyzer.get_conversation(response["case_id"])
            parents = {block["provision_id"]: block for block in state["retrieved"]}
            assert sum(len(block["text"]) for block in parents.values()) <= 12000
            for block in parents.values():
                assert block["text"] == originals[block["provision_id"]]["text"]
                assert block["region_level"] == "national" or block["province"] == province and (block["region_level"] == "provincial" or block["city"] == city)
            for row, issue in zip(batch, state["issue_plans"]):
                record = next(record for record in state["retrieval_records"].values() if record["query"] == row["query"])
                ids = list(dict.fromkeys(link["provision_id"] for link in state["issue_evidence"][issue["issue_id"]]))
                assert not record["trace"].get("fallback_reason") and record["trace"].get("rerank_indexes") is not None
                expected = row["expected_provision_id"]
                results.append({"question_id": row["id"], "candidate_rank": record["ids"].index(expected) + 1 if expected in record["ids"] else None,
                                "context_rank": ids.index(expected) + 1 if expected in ids else None, "context_provisions": ids})
    report = {"generated_at": datetime.now(timezone.utc).isoformat(), "collection": settings.milvus_collection,
              "embedding_model": settings.embedding_model, "rerank_model": settings.rerank_model,
              "questions": len(results), "top_k": 6, "context_chars": 12000, "max_issues_per_case": 3,
              "candidate_recall_at_6": sum(row["candidate_rank"] is not None for row in results) / len(results),
              "context_recall": sum(row["context_rank"] is not None for row in results) / len(results),
              "real_milvus_mysql_rerank": True, "full_parents_and_region_checked": True,
              "note": "规划与文本生成使用确定性测试模型；检索使用真实缓存向量、Milvus、MySQL与在线Rerank。不是法律意见质量评测。", "results": results}
    Path(os.getenv("AGENT_EVAL_OUTPUT", str(tmp_path / "gold-report.json"))).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", "utf-8")
    print(json.dumps({key: value for key, value in report.items() if key != "results"}, ensure_ascii=False))


@pytest.mark.mysql
@pytest.mark.milvus
@pytest.mark.skipif(os.getenv("RUN_LIVE_AGENT_EVAL") != "1", reason="需要显式启用真实模型、Embedding、Rerank/MCP 调用")
@pytest.mark.parametrize("index", [0, 1, 2, 3])
async def test_live_model_and_mcp_complete_case(real_agent, index):
    analyzer, _, settings = real_agent
    started = perf_counter()
    response = await analyzer.case_service.turn(LIVE_CASES[index])
    state = await analyzer.get_conversation(response["case_id"])
    observed = {"live_case": index, "status": response["status"], "seconds": round(perf_counter() - started, 2),
                      "issues": [row["issue_type"] for row in state.get("issue_plans", [])],
                      "tool_statuses": [row["result"]["status"] for row in state.get("tool_results", [])],
                      "citations": len((response.get("result") or {}).get("articles", [])),
                      "required_questions": response.get("pending_clarification")}
    print(json.dumps(observed, ensure_ascii=False))
    if output := os.getenv("AGENT_LIVE_EVAL_OUTPUT"):
        path = Path(output)
        report = json.loads(path.read_text("utf-8")) if path.exists() else {"cases": {}}
        report.update(generated_at=datetime.now(timezone.utc).isoformat(), chat_model=settings.chat_model,
                      embedding_model=settings.embedding_model, rerank_model=settings.rerank_model,
                      business_database=settings.business_mysql_database,
                      note="真实模型、Embedding、Rerank、业务/法律MySQL、Milvus与MCP端到端；合成样例覆盖一般规则、补偿、三项独立工资计算及考勤加班；不构成法律意见质量验收。")
        report["cases"][str(index)] = {**observed, "input": LIVE_CASES[index], "result": response.get("result"),
                                      "tasks": [{"kind": task["kind"], "status": task["status"], "attempts": task["attempts"]} for task in state.get("tasks", {}).values()]}
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", "utf-8")
    assert response["status"] == "succeeded"
    if index == 0:
        assert {"unpaid_wages", "written_contract"} <= {row["issue_type"] for row in state["issue_plans"]}
    else:
        expected = {1: {"calculate_severance_pay": 27000}, 2: {"calculate_unpaid_wages": 5000, "calculate_unsigned_contract_wages": 27000, "calculate_annual_leave": 2400}, 3: {"calculate_overtime_pay": 1950}}[index]
        actual = {row["name"]: row["result"]["data"]["amount"] for row in state["tool_results"] if row["result"]["status"] == "ok"}
        assert actual == expected
        assert all(row["result"].get("source") == "worker-rights-cn" for row in state["tool_results"])

