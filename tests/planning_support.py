"""旧有业务测试的最小合法模型计划；多争议点契约另有专项测试。"""


def issue_draft(goal="当前咨询", issue_type="termination", **updates):
    return {
        "issue_type": issue_type, "title": goal, "basis_facts": [],
        "retrieval_queries": [goal], "analysis_goal": goal, **updates,
    }
