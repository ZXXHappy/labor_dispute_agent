"""固定任务模板、输入指纹和状态调度；任务结果只保存在 Checkpoint。"""

import hashlib
import json
from graphlib import TopologicalSorter
from uuid import NAMESPACE_URL, uuid5

from ..model.execution import ExecutionTask
from ..model.calculation import CALCULATION_ISSUES, CAPABILITY_FIELDS, inputs_for_tool, authorized_calculations


TOP_K = 6  # 沿用原工作流的实际值，而不是知识库方法签名的默认值。
CONTEXT_CHARS = 12000
TOOL_NAMES = {"lookup_law_article", *CALCULATION_ISSUES}


def merge_records(left, right):
    return {**(left or {}), **(right or {})}


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def task_id(issue, kind, suffix=""):
    return issue["task_id"] if kind == "analysis" else str(uuid5(NAMESPACE_URL, f"{issue['task_id']}:{kind}:{suffix}"))


def refresh_tasks(tasks):
    tasks = {key: dict(value) for key, value in tasks.items()}
    TopologicalSorter({key: value["depends_on"] for key, value in tasks.items()}).prepare()
    for item in tasks.values():
        if item["status"] not in {"pending", "ready", "blocked"}:
            continue
        dependencies = [tasks.get(key) for key in item["depends_on"]]
        if any(dep is None for dep in dependencies):
            item.update(status="blocked", blocked_reason="前置任务不存在")
        elif any(dep["status"] in {"failed", "blocked"} for dep in dependencies):
            item.update(status="blocked", blocked_reason="前置任务失败或受阻")
        elif any(dep["status"] not in {"succeeded", "skipped"} for dep in dependencies):
            item.update(status="pending", blocked_reason="等待前置任务")
        elif item.get("blocked_reason", "") and item["blocked_reason"].startswith("缺少事实"):
            item["status"] = "blocked"
        else:
            item.update(status="ready", blocked_reason=None)
    return tasks


def plan_tasks(state, scope, retrieval_identity):
    facts = state["facts_by_key"]
    version = fingerprint({"facts": facts, "fact_sources": state.get("fact_sources", {}), "calculation_sources": state.get("material_calculation_fields", {})})
    turn = state.get("turn_id") or "direct"
    previous = state.get("tasks", {})
    tasks, history, issue_fingerprints = {}, list(state.get("task_history", [])), {}
    issues = {issue["issue_id"]: issue for issue in state["issue_plans"]}
    order = tuple(TopologicalSorter({key: item["depends_on"] for key, item in issues.items()}).static_order())

    def create(issue, kind, inputs, dependencies, suffix="", arguments=None):
        key = task_id(issue, kind, suffix)
        digest = fingerprint(inputs)
        old = previous.get(key)
        if old and old["fingerprint"] == digest and old["status"] in {"succeeded", "skipped"}:
            tasks[key] = {**old, "depends_on": dependencies, "required": True}
        else:
            if old:
                history.append({**old, "invalidated_by": turn})
            tasks[key] = ExecutionTask(
                task_id=key, issue_id=issue["issue_id"], kind=kind, fingerprint=digest,
                facts_version=version, origin_turn_id=turn, depends_on=dependencies,
                legal_depends_on=issue["depends_on"], fact_keys=issue["basis_facts"], arguments=arguments or {},
            ).model_dump()
        return key

    for issue_id in order:
        issue = issues[issue_id]
        basis = {key: facts.get(key) for key in issue["basis_facts"]} if issue["basis_facts"] else facts
        material_sources = {key: refs for key, refs in state.get("fact_sources", {}).items() if key in basis}
        calculation_sources = {key: ref for key, ref in state.get("material_calculation_fields", {}).items()
                               if any(key in CAPABILITY_FIELDS[name] for name in CALCULATION_ISSUES if issue["issue_type"] in CALCULATION_ISSUES[name])}
        base = {"goal": state["question"], "issue": {key: issue[key] for key in ("issue_type", "analysis_goal", "retrieval_queries", "calculation_requirements")},
                "facts": basis, "material_sources": material_sources, "calculation_sources": calculation_sources, "scope": scope, "corpus": retrieval_identity,
                "calculation_authorized": sorted(name for name in authorized_calculations(state) if issue["issue_type"] in CALCULATION_ISSUES[name]),
                "calculation_inputs": {name: inputs_for_tool(state, name) for name in CALCULATION_ISSUES if issue["issue_type"] in CALCULATION_ISSUES[name]},
                "upstream": [issue_fingerprints[key] for key in issue["depends_on"]]}
        issue_fingerprints[issue_id] = fingerprint(base)
        retrievals = [create(issue, "retrieve", {"query": query, "scope": scope, "basis": basis, "material_sources": material_sources, "config": retrieval_identity}, [], str(index), {"query": query})
                      for index, query in enumerate(issue["retrieval_queries"])]
        predecessors = [issues[key]["task_id"] for key in issue["depends_on"]]
        assessment = create(issue, "assessment", base, [*retrievals, *predecessors])
        tools = []
        for name in issue["calculation_requirements"]:
            arguments = inputs_for_tool(state, name)
            tools.append(create(issue, name, {"base": base, "inputs": arguments}, [assessment, *predecessors], arguments=arguments))
        create(issue, "analysis", {"base": base}, [assessment, *tools])

    # 分析中发现的工具需求也可复用，但其原始前提和参数必须仍然有效。
    for key, old in previous.items():
        issue = issues.get(old["issue_id"])
        if key not in tasks and issue and old["kind"] in TOOL_NAMES and old.get("discovered"):
            assessment = tasks[task_id(issue, "assessment")]
            if old.get("assessment_fingerprint") == assessment["fingerprint"] and old["status"] in {"succeeded", "skipped"}:
                tasks[key] = old
                tasks[issue["task_id"]]["depends_on"].append(key)
        if key not in tasks:
            history.append({**old, "status": "skipped", "blocked_reason": "计划已变更", "invalidated_by": turn})
    return refresh_tasks(tasks), history


def add_tool_task(state, tasks, issue, name, arguments):
    if name not in TOOL_NAMES:
        raise ValueError("工具未注册")
    if name in CALCULATION_ISSUES:
        if issue["issue_type"] not in CALCULATION_ISSUES[name] or name not in authorized_calculations(state):
            raise ValueError("当前目标未授权补偿试算")
        arguments = inputs_for_tool(state, name)
        key = task_id(issue, name)
    else:
        key = task_id(issue, name, fingerprint(arguments))
    if key not in tasks:
        assessment = tasks[task_id(issue, "assessment")]
        tasks[key] = {**ExecutionTask(
            task_id=key, issue_id=issue["issue_id"], kind=name,
            depends_on=list(assessment["depends_on"]) if name == "lookup_law_article" else [assessment["task_id"]],
            legal_depends_on=issue["depends_on"], fact_keys=issue["basis_facts"],
            fingerprint=fingerprint({"assessment": assessment["fingerprint"], "name": name, "args": arguments}),
            facts_version=fingerprint(state["facts_by_key"]), origin_turn_id=state.get("turn_id") or "direct", arguments=arguments,
        ).model_dump(), "discovered": True, "assessment_fingerprint": assessment["fingerprint"]}
    if key not in tasks[issue["task_id"]]["depends_on"]:
        tasks[issue["task_id"]]["depends_on"] = [*tasks[issue["task_id"]]["depends_on"], key]
    return key


def select_evidence(records, issues, parents, rrf_k=60):
    links, ordered = {}, []
    for issue in issues:
        rows = [records.get(task_id(issue, "retrieve", str(index)), {}) for index in range(len(issue["retrieval_queries"]))]
        if len(rows) == 1:
            ids = rows[0].get("ids", [])  # 单查询直接保留已有排名。
        else:
            scores = {}
            for row in rows:
                for rank, pid in enumerate(row.get("ids", []), 1):
                    scores[pid] = scores.get(pid, 0) + 1 / (rrf_k + rank)
            ids = sorted(scores, key=lambda pid: (-scores[pid], pid))[:TOP_K]
        links[issue["issue_id"]] = [
            {"provision_id": pid, "query": row["query"], "query_task_id": row["task_id"], "source": row.get("source", "hybrid"), "rank": rank}
            for row in rows for rank, pid in enumerate(row.get("ids", []), 1) if pid in ids
        ]
        ordered.append(ids)
    # 按争议点轮流分配原有正文预算；同一父条文只计一次，不截断完整条文。
    selected, used = {}, 0
    for rank in range(TOP_K):
        for ids in ordered:
            if rank < len(ids) and ids[rank] in parents and ids[rank] not in selected:
                block = parents[ids[rank]]
                if used + len(block["text"]) <= CONTEXT_CHARS:
                    selected[ids[rank]] = block
                    used += len(block["text"])
    links = {key: [row for row in rows if row["provision_id"] in selected] for key, rows in links.items()}
    return list(selected.values()), links
