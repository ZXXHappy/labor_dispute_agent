"""案件规划的确定性校验和标识分配；不在此执行依赖或工具。"""

from uuid import uuid4

from ..model.workflow import IssuePlan, TurnUnderstanding


def _identity(text: str) -> str:
    return "".join(text.split()).casefold()


def build_issue_plans(understood: TurnUnderstanding, facts: dict, previous: list[dict], normalize_key) -> list[dict]:
    previous = [IssuePlan.model_validate(item) for item in previous]
    remaining = {item.issue_id: item for item in previous}
    identified = []
    for draft in understood.issues:
        basis = list(dict.fromkeys(normalize_key(key) for key in draft.basis_facts))
        if any(key not in facts for key in basis):
            raise ValueError("争议点引用了不存在的案件事实")
        candidates = [item for item in remaining.values() if item.issue_type == draft.issue_type]
        exact = [item for item in candidates if _identity(item.title) == _identity(draft.title)
                 or _identity(item.analysis_goal) == _identity(draft.analysis_goal)]
        # 同类型只有一个旧点和一个新点时，标题因纠正而变化仍沿用标识。
        same_type_count = sum(item.issue_type == draft.issue_type for item in understood.issues)
        match = exact[0] if len(exact) == 1 else candidates[0] if len(candidates) == same_type_count == 1 else None
        issue_id = match.issue_id if match else str(uuid4())
        task_id = match.task_id if match else str(uuid4())
        if match:
            remaining.pop(match.issue_id)
        identified.append((draft, basis, issue_id, task_id))
    return [IssuePlan(
        **draft.model_dump(exclude={"basis_facts", "depends_on"}),
        issue_id=issue_id, task_id=task_id, basis_facts=basis,
        depends_on=[identified[index][2] for index in draft.depends_on],
    ).model_dump(mode="json") for draft, basis, issue_id, task_id in identified]
