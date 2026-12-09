"""材料进入理解节点的边界：预算、逐字出处、撤回及 CSV 原文授权。"""

import hashlib
import json

from ..exceptions import ModelOutputError
from ..model.calculation import CAPABILITY_FIELDS, CalculationInputs
from ..model.workflow import RequiredQuestion


def model_materials(sources):
    return [{key: row[key] for key in ("attachment_id", "filename", "kind", "source_sha256", "summary", "chunks", "truncated") if key in row}
            | ({"summary_location": "CSV摘要"} if row["kind"] in {"payroll", "attendance"} else {}) for row in sources]


def validate_material_references(understood, sources):
    by_id = {row["attachment_id"]: row for row in sources}
    for claim in understood.material_facts:
        source = by_id.get(claim.attachment_id)
        if source is None:
            raise ModelOutputError("Material fact references an unavailable attachment")
        excerpts = source.get("chunks", [])
        if claim.location == "CSV摘要" and source["kind"] in {"payroll", "attendance"}:
            excerpts = [{"location": "CSV摘要", "text": json.dumps(source["summary"], ensure_ascii=False)}]
        if not any(row["location"] == claim.location and claim.quote in row["text"] for row in excerpts):
            raise ModelOutputError("Material quote is not present at the declared source location")
        if any(field not in CalculationInputs.model_fields or field in {"payroll_csv", "attendance_csv"} for field in claim.calculation_fields):
            raise ModelOutputError("Invalid material calculation field")
    for kind in ("payroll", "attendance"):
        selected = getattr(understood, kind + "_attachment_id")
        if selected and (selected not in by_id or by_id[selected]["kind"] != kind):
            raise ModelOutputError("CSV attachment has wrong kind or case")


def reconcile_materials(state, facts, inputs):
    """撤回来源只影响以它为唯一依据的事实和参数，历史审计仍留在 Checkpoint。"""
    sources = {row["attachment_id"]: row for row in state.get("attachment_sources", [])}
    provenance = {key: [dict(ref) for ref in refs] for key, refs in state.get("fact_sources", {}).items()}
    bindings = dict(state.get("material_calculation_fields", {}))
    for key, refs in list(provenance.items()):
        valid = [ref for ref in refs if ref["attachment_id"] in sources and sources[ref["attachment_id"]]["source_sha256"] == ref["source_sha256"]]
        if not valid:
            if not any(ref.get("status") == "user_statement_and_material" for ref in refs):
                facts.pop(key, None)
            provenance.pop(key, None)
        else:
            provenance[key] = valid
    for key, source in list(bindings.items()):
        if source["attachment_id"] not in sources or sources[source["attachment_id"]]["source_sha256"] != source["source_sha256"]:
            if not source.get("user_confirmed"):
                inputs[key] = getattr(CalculationInputs(), key)
            bindings.pop(key)
    # 模型不需要复述整张 CSV；实际内容稍后从附件快照注入。
    for key in ("payroll_csv", "attendance_csv"):
        if key in bindings:
            inputs[key] = None
    return facts, inputs, provenance, bindings


def apply_materials(understood, sources, facts, provenance, bindings, fact_key):
    validate_material_references(understood, sources)
    by_id = {row["attachment_id"]: row for row in sources}
    questions = []
    # 用户明确更正优先，保留原材料本身及历史来源以供后续核对。
    for key in understood.fact_updates:
        provenance.pop(fact_key(key), None)
    for claim in understood.material_facts:
        source = by_id.get(claim.attachment_id)
        key = fact_key(claim.fact_key)
        conflict = claim.conflicts_with_user or (key in facts and facts[key] != claim.value)
        if conflict:
            questions.append(RequiredQuestion(question=f"材料《{source['filename']}》{claim.location}记载“{claim.value}”，与当前陈述存在差异。请确认{key}及差异原因。",
                reason="材料记载与当事人陈述需核对，不能自动采用任何一方", fact_key=key,
                issue_indexes=[index for index, issue in enumerate(understood.issues) if key in issue.basis_facts] or [0]))
            for field in claim.calculation_fields:
                if field in CalculationInputs.model_fields:
                    setattr(understood.calculation_inputs, field, None)
            continue
        ref = {"attachment_id": source["attachment_id"], "source_sha256": source["source_sha256"],
               "location": claim.location, "quote": claim.quote, "status": "material_unverified"}
        if key not in provenance and key in facts and key in {fact_key(name) for name in understood.fact_updates}:
            ref["status"] = "user_statement_and_material"
        facts[key] = claim.value
        refs = provenance.setdefault(key, [])
        if ref not in refs:
            refs.append(ref)
        for field in claim.calculation_fields:
            if field not in CalculationInputs.model_fields or field in {"payroll_csv", "attendance_csv"}:
                raise ModelOutputError("Invalid material calculation field")
            bindings[field] = {"attachment_id": source["attachment_id"], "source_sha256": source["source_sha256"], "user_confirmed": ref["status"] == "user_statement_and_material"}
    for kind in ("payroll", "attendance"):
        field = kind + "_csv"
        selected = getattr(understood, kind + "_attachment_id")
        candidates = [row for row in sources if row["kind"] == kind]
        if selected is None and len(candidates) == 1:
            selected = candidates[0]["attachment_id"]
        if selected is None:
            if len(candidates) > 1 and any(field in CAPABILITY_FIELDS[name] for issue in understood.issues for name in issue.calculation_requirements):
                questions.append(RequiredQuestion(question=f"请选择本轮应采用哪一份{'工资' if kind == 'payroll' else '考勤'} CSV，避免混用材料。", reason="存在多份同类材料", fact_key=field, issue_indexes=[0]))
            continue
        source = by_id.get(selected)
        if source is None or source["kind"] != kind:
            raise ModelOutputError("CSV attachment has wrong kind or case")
        text = source["csv_text"]
        if hashlib.sha256(text.encode("utf-8")).hexdigest() != source["text_sha256"]:
            raise ModelOutputError("CSV attachment source hash mismatch")
        setattr(understood.calculation_inputs, field, text)
        bindings[field] = {"attachment_id": selected, "source_sha256": source["source_sha256"], "text_sha256": source["text_sha256"]}
        summary_key = "工资附件摘要" if kind == "payroll" else "考勤附件摘要"
        summary = {key: source["summary"][key] for key in ("record_count", "period_start", "period_end", "average_monthly_wage", "total_overtime_minutes") if key in source["summary"]}
        facts[summary_key] = f"材料记录{summary.get('record_count', 0)}条，期间{summary.get('period_start', '未知')}至{summary.get('period_end', '未知')}"
        if "average_monthly_wage" in summary:
            facts[summary_key] += f"，表内应得工资均值{summary['average_monthly_wage']}元（适用口径待核对）"
        provenance[summary_key] = [{"attachment_id": selected, "source_sha256": source["source_sha256"], "location": "CSV摘要",
                                    "quote": json.dumps(summary, ensure_ascii=False), "status": "material_unverified"}]
        if kind == "payroll":
            for wage in ("average_monthly_wage", "unsigned_contract_monthly_wage", "annual_leave_monthly_wage"):
                if getattr(understood.calculation_inputs, wage) == source["summary"].get("average_monthly_wage"):
                    bindings[wage] = {"attachment_id": selected, "source_sha256": source["source_sha256"]}
    return provenance, bindings, questions
