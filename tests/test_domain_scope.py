"""Domain-neutral retrieval and calculator eligibility without changing persistence contracts."""


import json

import pytest

from backend.app.config import Settings
from backend.app.database import Database
from backend.app.exceptions import ModelOutputError
from backend.app.model.workflow import TurnUnderstanding
from backend.app.service.cases import CaseRepository, CaseService
from tests.test_severance import INPUTS, RemoteStub, SeveranceModel
from tests.test_tools import ToolModel
from tests.planning_support import issue_draft


class DomainKnowledge:
    def __init__(self, number):
        self.queries = []
        self.article = {
            "law_name": "劳动合同法", "article_number": number,
            "article_label": f"第{number}条", "source_file": "劳动合同法.txt",
            "source_type": "txt", "pages": [], "text": "仅为领域流程测试的法条占位文本。",
        }

    def search(self, query, limit):
        self.queries.append(query)
        return [{**self.article, "id": f"劳动合同法.txt::第{self.article['article_number']}条"}]

    def get_article(self, law_name, article_number, source_file):
        assert (law_name, article_number, source_file) == tuple(
            self.article[key] for key in ("law_name", "article_number", "source_file")
        )
        return dict(self.article)


class DomainModel(ToolModel):
    def __init__(self, goal, facts, calls=None, snapshot=None):
        super().__init__(calls or [])
        self.goal, self.facts, self.snapshot = goal, facts, snapshot or {}
        self.available = []

    def bind_tools(self, tools):
        self.available = [tool.name for tool in tools]
        return super().bind_tools(tools)

    def with_structured_output(self, schema, *, method):
        if schema is not TurnUnderstanding:
            return super().with_structured_output(schema, method=method)
        owner = self

        class Runnable:
            async def ainvoke(self, prompt):
                return TurnUnderstanding(issues=[issue_draft()],
                    fact_updates=owner.facts, question=owner.goal, search_query=owner.goal,
                    calculation_inputs=owner.snapshot, request_severance=False,
                )

        return Runnable()


@pytest.mark.parametrize("goal,facts,number", [
    ("合同期满终止的条件", {"合同到期日期": "2026-12-31"}, "四十四"),
    ("未签订书面劳动合同二倍工资", {"入职日期": "2026-09-01", "签约情况": "未签书面合同"}, "八十二"),
    ("试用期约定及工资标准", {"试用期工资": "6000", "约定月工资": "8000"}, "二十"),
    ("在职期间工资拖欠", {"拖欠工资期间": "2026年十月至十一月", "约定月工资": "8000"}, "三十"),
    ("加班工资及补休条件", {"加班工资基数": "8000", "工时制度": "标准工时"}, "三十一"),
    ("单方调岗降薪是否有效", {"调岗前工资": "8000", "调岗后工资": "6000"}, "三十五"),
])
async def test_six_domains_retrieve_and_publish_without_severance_parameters(
    tmp_path, analyzer_factory, blocking_io, goal, facts, number,
):
    settings = Settings(api_key="test", checkpoint_db_path=tmp_path / "cases.sqlite3")
    knowledge, remote = DomainKnowledge(number), RemoteStub()
    analyzer = await analyzer_factory(settings, knowledge, remote)
    model = DomainModel(goal, facts)
    analyzer.model = model
    database = Database(settings.checkpoint_db_path)
    await database.initialize()
    try:
        service = CaseService(CaseRepository(database), analyzer, workers=blocking_io)
        turn = await service.turn(goal, request_id="domain-request")
        assert turn["facts"] == facts
        assert turn["result"]["tool_results"] == []
        assert turn["result"]["missing_information"] == []
        assert turn["result"]["articles"][0]["article_number"] == number
        state = await analyzer.get_conversation(turn["case_id"])
        assert knowledge.queries == state["issue_plans"][0]["retrieval_queries"]
        assert "劳动合同解除" not in knowledge.queries[0]
        assert model.available == []
        assert remote.calls == []
        assert (await service.get_turn(turn["turn_id"]))["checkpoint_id"]
        assert (await service.get_case(turn["case_id"])).result == turn["result"]
    finally:
        (await database.engine.dispose())


async def test_prior_calculator_snapshot_does_not_authorize_unrequested_tool(
    tmp_path, analyzer_factory, blocking_io,
):
    settings = Settings(api_key="test", checkpoint_db_path=tmp_path / "cases.sqlite3")
    knowledge, remote = DomainKnowledge("三十"), RemoteStub()
    analyzer = await analyzer_factory(settings, knowledge, remote)
    analyzer.model = SeveranceModel(INPUTS)
    database = Database(settings.checkpoint_db_path)
    await database.initialize()
    try:
        service = CaseService(CaseRepository(database), analyzer, workers=blocking_io)
        first = await service.turn("按已选N方案试算", request_id="calculate")
        assert len(remote.calls) == 1
        approved = (await service.get_turn(first["turn_id"]))["checkpoint_id"]
        # Simulate a provider returning a call that was not offered to it.
        model = DomainModel("工资拖欠", {"约定月工资": "8000"}, snapshot=INPUTS, calls=[
            {"id": "unrequested", "name": "calculate_severance_pay", "args": {}},
        ])
        analyzer.model = model
        with pytest.raises(ModelOutputError, match="not allowed"):
            await service.turn("改问工资拖欠", first["case_id"], "unrequested")
        assert len(remote.calls) == 1
        assert model.available == []
        assert (await service.get_case(first["case_id"])).result == first["result"]
        assert (await service.get_turn(first["turn_id"]))["checkpoint_id"] == approved
        model.selected_calls = []
        followup = await service.turn("继续询问工资拖欠", first["case_id"], "followup")
        assert len(remote.calls) == 1
        assert followup["result"]["tool_results"] == []
        assert followup["result"]["missing_information"] == []
        assert "grossSeverance" not in json.dumps(followup["result"])
        assert followup["facts"]["约定月工资"] == "8000"
    finally:
        (await database.engine.dispose())
