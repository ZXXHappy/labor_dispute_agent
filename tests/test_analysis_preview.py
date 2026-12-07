"""Root-field JSON decoding and draft-only text events from one model stream."""

import asyncio
import json

import pytest
from langchain_core.messages import AIMessageChunk

from backend.app.exceptions import ModelOutputError
from backend.app.model.workflow import LegalAnalysisDraft
from backend.app.service.turn_events import AnalysisJSONPreview
from tests.test_stream import frames, streaming
from tests.test_turns import turns


@pytest.mark.parametrize("ascii_only", [False, True])
def test_analysis_json_all_split_points_and_single_char_chunks(ascii_only):
    text = '先核对“理由”，引号"和反斜线\\。\n第二段\t通知🧭。'
    raw = json.dumps({"issues": ['analysis: "不要泄露"'], "nested": {"analysis": "隐藏"},
                      "analysis": text, "citation_ids": ["私有字段"]}, ensure_ascii=ascii_only)
    for split in range(len(raw) + 1):
        parser = AnalysisJSONPreview()
        assert parser.feed(raw[:split]) + parser.feed(raw[split:]) == text
    parser = AnalysisJSONPreview()
    assert "".join(parser.feed(char) for char in raw) == text


def test_escaped_field_name_is_supported_and_other_values_never_emit():
    parser = AnalysisJSONPreview()
    assert parser.feed('{"issues":["秘密"],"analy\\u0073is":"正') == '正'
    assert parser.feed('文","other":{"analysis":"不输出"}}') == '文'


@pytest.mark.parametrize("raw", ['{"analysis":"\\q"}', '{"analysis":"\\uD800x"}',
                                 '{"analysis":"甲","analysis":"乙"}'])
def test_invalid_escapes_or_duplicate_analysis_reject_preview(raw):
    with pytest.raises(ValueError):
        AnalysisJSONPreview().feed(raw)


def test_locked_core_supports_trailing_strings_and_unfinished_escapes():
    from pydantic_core import from_json

    assert from_json(b'{"analysis":"partial', allow_partial="trailing-strings") == {"analysis": "partial"}
    parser = AnalysisJSONPreview()
    assert parser.feed(' \n\t') == ''
    assert parser.feed('{"analy') == ''
    assert parser.feed('sis":"甲\\') == '甲'
    assert parser.feed('"乙\\n') == '"乙\n'
    assert parser.feed('丙"') == '丙'
    assert parser.feed('}') == parser.feed('') == ''


def test_partial_unicode_surrogate_pair_never_emits_half_or_repeats():
    parser = AnalysisJSONPreview()
    assert parser.feed(r'{"analysis":"甲\ud83e') == '甲'
    assert parser.feed(r'\ud') == ''
    assert parser.feed('ded') == '🧭'
    assert parser.feed('乙"}') == '乙'
    assert parser.sent == '甲🧭乙'


@pytest.mark.parametrize("second", ['甲', '甲乙', '', '另一段', None, 123])
def test_duplicate_analysis_cannot_overwrite_or_extend_sent_text(second):
    parser = AnalysisJSONPreview()
    assert parser.feed('{"analysis":"甲"') == '甲'
    with pytest.raises(ValueError):
        parser.feed(',"analysis":' + json.dumps(second, ensure_ascii=False) + '}')
    assert parser.sent == '甲'


def test_duplicate_partial_string_is_frozen_even_when_it_extends_the_prefix():
    parser = AnalysisJSONPreview()
    assert parser.feed('{"analysis":"甲') == '甲'
    assert parser.feed('","analysis":"甲') == ''
    with pytest.raises(ValueError):
        parser.feed('乙')
    assert parser.sent == '甲'


def test_identical_duplicate_and_escaped_duplicate_key_fail_on_root_completion():
    parser = AnalysisJSONPreview()
    assert parser.feed('{"analysis":"甲"') == '甲'
    assert parser.feed(r',"analy\u0073is":"甲"') == ''
    with pytest.raises(ValueError, match="Duplicate analysis"):
        parser.feed('}')
    assert parser.sent == '甲'


def test_empty_analysis_is_also_frozen_and_nested_duplicates_are_not_root_keys():
    parser = AnalysisJSONPreview()
    assert parser.feed('{"analysis":""') == ''
    with pytest.raises(ValueError):
        parser.feed(',"analysis":"新文字')
    raw = '{"nested":{"analysis":"隐藏甲","analysis":"隐藏乙"},"analysis":"正文"}'
    parser = AnalysisJSONPreview()
    assert ''.join(parser.feed(char) for char in raw) == '正文'


def test_all_partial_snapshots_emit_only_new_prefix_including_split_field_name():
    raw = r'{"nested":{"analysis":"隐藏"},"analy\u0073is":"引号\"、反斜线\\、换行\n、\ud83e\udded。","tail":["秘密"]}'
    expected = json.loads(raw)['analysis']
    parser = AnalysisJSONPreview()
    emitted = ''
    for char in raw:
        emitted += parser.feed(char)
        assert expected.startswith(emitted)
        assert parser.feed('') == ''
    assert emitted == expected


class GatedTextModel:
    """Replace only the final stream of the existing scripted model."""

    def __init__(self, delegate, *, failure=False, invalid=False, duplicate=False):
        self.delegate = delegate
        self.entered, self.release = asyncio.Event(), asyncio.Event()
        self.calls = 0
        self.failure = failure
        self.invalid = invalid
        self.duplicate = duplicate

    def __getattr__(self, name):
        return getattr(self.delegate, name)

    def bind(self, *, response_format):
        assert response_format == {"type": "json_object"}
        owner = self

        class Runnable:
            async def astream(self, prompt):
                owner.calls += 1
                yield AIMessageChunk(content='{"issues":["解除"],"analysis":"先核对理由。\\n')
                owner.entered.set()
                await owner.release.wait()
                if owner.failure:
                    raise RuntimeError("controlled provider disconnect")
                tail = '再核对程序。","citation_ids":["劳动合同法.txt::第四十条"],"missing_information":[],"suggestions":[]}'
                if owner.duplicate:
                    tail = tail[:-1] + ',"analysis":"先核对理由。\\n再核对程序。"}'
                yield AIMessageChunk(content=tail[:-1] if owner.invalid else tail)
        return Runnable()


async def read_until_text(service, turn_id):
    observer = service.stream_events(turn_id)
    while True:
        event = frames(await anext(observer))[0]
        if event["event"] == "text_delta":
            return observer, event


async def test_live_preview_precedes_commit_disconnect_dedups_and_one_final_assistant(streaming):
    _, service, _, calls, _ = streaming
    model = GatedTextModel(service.analyzer.model)
    service.analyzer.model = model
    turn = await service.start_turn("我工作三年", request_id="live-text")
    try:
        await asyncio.wait_for(model.entered.wait(), 3)
        observer, event = await asyncio.wait_for(read_until_text(service, turn["turn_id"]), 3)
        assert event["data"]["text"] == "先核对理由。\n"
        assert all(event["data"][key] == turn[key] for key in ("case_id", "turn_id", "request_id"))
        assert (await service.get_turn(turn["turn_id"]))["status"] == "running"
        assert (await service.get_case(turn["case_id"])).result is None
        durable = await service.workers.run(service.repository.events, turn["turn_id"], 0)
        assert not any(item["event"] in {"text_delta", "result"} for item in durable)
        await observer.aclose()
        again = await service.start_turn("我工作三年", request_id="live-text")
        assert again["turn_id"] == turn["turn_id"] and model.calls == len(calls) == 1
        model.release.set()
        await service.aclose()
        saved = await service.get_case(turn["case_id"])
        assert len(saved.messages) == 2 and saved.messages[-1].content == "先核对理由。\n再核对程序。"
        assert saved.result["articles"][0]["id"] == "劳动合同法.txt::第四十条"
        replay = frames("".join([part async for part in service.stream_events(turn["turn_id"])]))
        assert not any(item["event"] == "text_delta" for item in replay)
        assert replay[-2]["event"] == "result" and not service._previews
    finally:
        model.release.set()


@pytest.mark.parametrize("invalid,duplicate", [(False, False), (True, False), (False, True)])
async def test_partial_text_failure_never_enters_committed_history(streaming, invalid, duplicate):
    _, service, _, _, _ = streaming
    first = await service.turn("我被辞退了，工作三年，能拿多少钱？")
    old = await service.get_case(first["case_id"])
    model = GatedTextModel(service.analyzer.model, failure=not invalid and not duplicate, invalid=invalid, duplicate=duplicate)
    service.analyzer.model = model
    turn = await service.start_turn("工龄说错了，其实是两年半", first["case_id"], "partial-fail")
    try:
        observer, _ = await asyncio.wait_for(read_until_text(service, turn["turn_id"]), 3)
        await observer.aclose()
        model.release.set()
        await service.aclose()
        failed = await service.get_turn(turn["turn_id"])
        assert failed["status"] == "failed" and failed["response"] is None
        current = await service.get_case(first["case_id"])
        assert current.facts == old.facts and current.result == old.result
        assert len(current.messages) == 3 and sum(message.role == "assistant" for message in current.messages) == 1
        assert all("先核对理由" not in message.content for message in current.messages)
        events = await service.workers.run(service.repository.events, turn["turn_id"], 0)
        assert events[-2]["event"] == "error" and events[-1]["event"] == "done"
        assert not service._previews
    finally:
        model.release.set()


async def test_library_preview_retains_non_numeric_stream_guard(streaming):
    _, service, _, _, _ = streaming
    model = GatedTextModel(service.analyzer.model)
    model.release.set()

    class NumberedModel:
        def bind(self, **kwargs):
            class Runnable:
                async def astream(self, prompt):
                    async for chunk in model.bind(**kwargs).astream(prompt):
                        yield AIMessageChunk(content=chunk.content.replace('再核对程序。', '补偿9000元。'))
            return Runnable()

    service.analyzer.model = NumberedModel()
    previews = []
    async def receive(text):
        previews.append(text)
    draft = await service.analyzer._stream_analysis('fixed test prompt', receive, non_numeric=True)
    assert model.calls == 1
    assert ''.join(previews) == '先核对理由。\n'
    assert draft.analysis.endswith('补偿9000元。')  # Existing final guard runs above this parser.


async def test_stream_contexts_are_isolated_between_cases(streaming):
    _, service, _, _, _ = streaming
    model = GatedTextModel(service.analyzer.model)
    service.analyzer.model = model
    try:
        a = await service.start_turn("我工作三年", request_id="case-a")
        await asyncio.wait_for(model.entered.wait(), 3)
        b = await service.start_turn("我工作三年", request_id="case-b")
        async def both_ready():
            while not (b["turn_id"] in service._previews and service._previews[b["turn_id"]]["text"]):
                await asyncio.sleep(0)
        await asyncio.wait_for(both_ready(), 3)
        assert a["case_id"] != b["case_id"] and model.calls == 2
        for turn in (a, b):
            assert service._previews[turn["turn_id"]]["identity"]["case_id"] == turn["case_id"]
            assert service._previews[turn["turn_id"]]["text"] == "先核对理由。\n"
    finally:
        model.release.set()


async def test_streamed_result_retains_citations_and_remote_calculation_card(streaming, monkeypatch):
    from backend.app.service.mcp_client import ShebaoMCPClient
    from tests.test_severance import INPUTS, RemoteStub, SeveranceModel
    from tests.test_workflow import ScriptedModel

    _, service, client, _, _ = streaming
    remote = RemoteStub()
    async def calculate(self, arguments):
        return await remote.acalculate(arguments)
    monkeypatch.setattr(ShebaoMCPClient, "acalculate", calculate)

    class StreamSeverance(SeveranceModel):
        bind = ScriptedModel.bind

    model = StreamSeverance(INPUTS)
    service.analyzer.model = model
    response = await client.post("/api/case-turns/stream", json={"message": "按固定参数试算N", "request_id": "stream-calculation"})
    result = next(event["data"] for event in frames(response.text) if event["event"] == "result")
    assert result["result"]["articles"][0]["id"] == "劳动合同法.txt::第四十条"
    tool = result["result"]["tool_results"][0]
    assert tool["result"]["status"] == "ok" and tool["result"]["data"]["grossSeverance"] == 27000
    assert len(remote.calls) == len(model.final_messages) == 1
    assert sum(message["role"] == "assistant" for message in result["messages"]) == 1
