"""第一阶段离线验收；不启动 Milvus，不调用 Embedding。"""
from copy import deepcopy
from datetime import date
import json
from pathlib import Path
import shutil

from langchain_core.documents import Document
import pytest

from backend.app.service.legal_corpus import (
    digest, infer_region, paragraph_units, prepare_corpus, read_json,
    review_effect, split_parent, validate_corpus, validate_evidence, provision_identity, screen_units,
)

TODAY = date(2026, 12, 7)
OUTPUT = Path("data/legal_v4")
SOURCE = Path("D:/work/labor-law-cn-audit")


def record():
    return {"id": "flk-test", "title": "测试法规", "status": "有效", "promulgated": "2020-01-01", "effective": "2020-01-01"}


def evidence():
    return {"checked_on": "2026-12-07", "url": "https://flk.npc.gov.cn/example", "response": {"data": {
        "bbbs": "test", "title": "测试法规", "sxx": 3, "gbrq": "2020-01-01", "sxrq": "2020-01-01"}}}


@pytest.mark.parametrize("status", ["已废止", "已修改", "尚未生效", "未知"])
def test_noncurrent_source_fails_even_when_manual_approval_exists(status):
    r = {**record(), "status": status}
    review, reasons = review_effect(r, evidence(), {"verified_current": True}, TODAY)
    assert review["status"] == "excluded" and reasons


def test_upstream_effective_is_not_an_official_review():
    review, reasons = review_effect(record(), {}, {}, TODAY)
    assert review["status"] == "pending"
    assert "official_effect_unconfirmed" in reasons


def test_partial_review_boolean_cannot_replace_a_concrete_action():
    r = {**record(), "id": "flk-ff80808177e75f88017800739d621b12"}
    e = evidence()
    e["response"]["data"]["bbbs"] = r["id"][4:]
    review, reasons = review_effect(r, e, {"partial_review_complete": True}, TODAY)
    assert review["status"] == "pending" and "missing_partial_effect_action" in reasons


@pytest.mark.parametrize("field,value,reason", [
    ("sxx", 1, "official_not_current"), ("title", "其他法规", "official_identity_mismatch"),
    ("gbrq", "2021-01-01", "official_version_mismatch"),
    ("sxrq", "2027-01-01", "future_effective"),
])
def test_official_status_version_and_dates_fail_closed(field, value, reason):
    data = evidence()
    data["response"]["data"][field] = value
    assert reason in review_effect(record(), data, {}, TODAY)[1]


def test_missing_dates_are_warnings_but_do_not_replace_official_status():
    e = evidence()
    e["response"]["data"].update(sxrq=None, gbrq=None)
    review, reasons = review_effect(record(), e, {}, TODAY)
    assert not reasons and review["status"] == "approved_with_warnings"
    assert set(review["warnings"]) == {"unconfirmed_effective", "unconfirmed_promulgated"}
    e["response"]["data"]["sxx"] = None
    assert "official_not_current" in review_effect(record(), e, {}, TODAY)[1]


def test_missing_upstream_date_can_be_completed_from_matching_official_record():
    r = {**record(), "promulgated": None, "effective": None}
    review, reasons = review_effect(r, evidence(), {}, TODAY)
    assert not reasons and review["status"] == "approved"
    assert {c["field"] for c in review["corrections"]} == {"effective", "promulgated"}
    assert r["id"] == "flk-test"


def test_law_identity_and_parent_identity_do_not_depend_on_dates():
    r = record()
    pid = provision_identity(r["id"], "article:1")
    r.update(promulgated=None, effective="2020-02-02")
    assert r["id"] == "flk-test" and pid == provision_identity(r["id"], "article:1")
    assert provision_identity("a:b", "c") != provision_identity("a", "b:c")


def test_bad_unit_is_quarantined_without_rejecting_reliable_sibling():
    review = {"warnings": [], "isolated_units": []}
    units = [{"no": "第一条", "n": 1, "text": "可靠正文。", "char_count": 5},
             {"no": "第二条", "n": 2, "text": "损坏\ufffd", "char_count": 3}]
    selected = screen_units(units, "可靠正文。\n损坏\ufffd", {}, review, {})
    assert len(selected) == 1 and selected[0]["n"] == 1
    assert review["isolated_units"][0]["locator"] == "article:2"


def test_paragraph_attachment_continuation_cannot_leak_back_into_parents():
    review = {"warnings": [], "isolated_units": []}
    body = "主体有效正文。\n\n附件：\n\n请示标题\n\n未核验请示正文。"
    units = screen_units([], body, {}, review, {})
    assert [u["text"] for u in units] == ["主体有效正文。"]
    assert len(review["isolated_units"]) == 3


@pytest.mark.parametrize("province,title,issuer,level,city", [
    ("", "中华人民共和国劳动法", "全国人民代表大会常务委员会", "national", ""),
    ("广东省", "广东省工资支付条例", "广东省人民代表大会常务委员会", "provincial", ""),
    ("广东省", "深圳经济特区集体协商条例", "深圳市人民代表大会常务委员会", "municipal", "深圳市"),
    ("北京市", "北京市劳动合同规定", "北京市人民政府", "provincial", ""),
    ("新疆维吾尔自治区", "克孜勒苏柯尔克孜自治州劳动规定", "克孜勒苏柯尔克孜自治州人民代表大会", "municipal", "克孜勒苏柯尔克孜自治州"),
    ("广西壮族自治区", "广西壮族自治区工资规定", "广西壮族自治区人民代表大会常务委员会", "provincial", ""),
])
def test_region_scope(province, title, issuer, level, city):
    region = infer_region({"title": title, "province": province, "level_code": 5 if province else 1}, issuer)
    assert (region["region_level"], region["province"], region["city"]) == (level, province, city)


def test_city_law_cannot_fall_back_to_province_scope():
    with pytest.raises(ValueError, match="unknown_local_scope"):
        infer_region({"title": "深圳市工资支付条例", "province": "广东省", "level_code": 5}, "广东省人民代表大会常务委员会")


@pytest.mark.parametrize("size", [300, 500, 1000])
@pytest.mark.parametrize("text", ["短法条。\n第二款。", ("段落。\n" * 300), "字" * 2501,
                                      ("中文；保留，分隔。\n\n空行！问号？\n" * 130)])
def test_recursive_splitter_is_lossless_and_ids_are_stable(text, size):
    parent = Document(page_content=text, metadata={"provision_id": "stable-parent", "law_name": "某法规", "chapter": "第二章", "section": "", "label": "第十条"})
    first, second = split_parent(parent, chunk_size=size), split_parent(parent, chunk_size=size)
    assert first == second
    assert "".join(c["original_text"] for c in first) == text
    assert all(0 < len(c["original_text"]) <= size for c in first)
    assert len({c["chunk_id"] for c in first}) == len(first)
    assert [c["part"] for c in first] == list(range(1, len(first) + 1))
    assert all(c["text"] == c["context_prefix"] + "\n" + c["original_text"] for c in first)
    assert len(first) == 1 if len(text) <= size else len(first) > 1


def test_paragraph_source_has_real_items_and_no_invented_articles():
    units = paragraph_units("# 通知\n\n一、工作时间\n\n年工作日：248天\n\n二、工资折算\n\n月计薪天数：21.75天\n")
    assert units and all(u["no"] == "" for u in units)
    assert units[-1]["section"] == "二、工资折算"
    assert units[-1]["locator"].startswith("paragraph:")


@pytest.fixture(scope="module")
def actual_corpus():
    if not (OUTPUT / "catalog.json").exists():
        pytest.skip("未生成本地标准化语料")
    return (read_json(OUTPUT / "catalog.json"), read_json(OUTPUT / "provisions.json"),
            [json.loads(line) for line in (OUTPUT / "chunks.jsonl").read_text("utf-8").splitlines()])


def test_full_corpus_catalog_coverage_and_evidence(actual_corpus):
    catalog, parents, chunks = actual_corpus
    validate_corpus(catalog, parents, chunks)
    validate_evidence(catalog, OUTPUT)
    assert {p["region_level"] for p in parents} == {"national", "provincial", "municipal"}
    assert {p["unit_kind"] for p in parents} >= {"article", "paragraph"}
    assert all(r["law_id"] == r["raw_metadata"]["id"] and "version_id" not in r for r in catalog["laws"])
    assert all("version_id" not in r and "upstream_id" not in r for r in parents + chunks)


def test_noncritical_dates_cannot_change_existing_identity(actual_corpus):
    catalog, parents, chunks = deepcopy(actual_corpus)
    law = next(l for l in catalog["laws"] if l["review"]["status"] == "approved_with_warnings")
    before = law["law_id"]
    law["review"].update(effective=None, promulgated=None)
    validate_corpus(catalog, parents, chunks)
    assert before == law["law_id"] == law["raw_metadata"]["id"]


def test_new_ingest_cli_validation_does_not_call_embedding_or_milvus(monkeypatch, capsys, actual_corpus):
    from backend import ingest
    from backend.app.service import knowledge
    def forbidden(*args, **kwargs):
        raise AssertionError("离线门禁不允许连接向量服务")
    monkeypatch.setattr(knowledge, "MilvusClient", forbidden)
    monkeypatch.setattr(knowledge, "BailianEmbeddings", forbidden)
    monkeypatch.setattr("sys.argv", ["backend.ingest", "validate", "--output", str(OUTPUT)])
    ingest.main()
    assert "门禁通过" in capsys.readouterr().out


def test_repealed_paragraph_absent_from_both_parents_and_children(actual_corpus):
    catalog, parents, chunks = actual_corpus
    law = next(r for r in catalog["laws"] if r["law_id"] == "flk-ff80808177e75f88017800739d621b12")
    correction = next(c for c in law["review"]["corrections"] if c.get("locator") == "article:32")
    selected = [p for p in parents if p["law_id"] == law["law_id"] and p["locator"] == "article:32"]
    assert len(selected) == 1 and selected[0]["text"] == correction["text"]
    assert all(correction["removed_text"] not in p["text"] for p in parents)
    assert all(correction["removed_text"] not in c["original_text"] for c in chunks)


def test_holiday_full_text_and_annex_separation(actual_corpus):
    _, parents, _ = actual_corpus
    assert len([p for p in parents if p["law_id"] == "official:gov-cn:521605:consolidated"]) == 8
    minimum = [p for p in parents if p["law_id"] == "mohrss-431587"]
    assert len(minimum) == 15 and all("附件" not in p["text"] for p in minimum if p["article_index"] == 15)
    assert all("20.92" not in p["text"] for p in minimum)


@pytest.mark.parametrize("change", ["missing_parent", "wrong_city", "excluded_version", "changed_raw"])
def test_independent_gate_rejects_tampered_outputs(actual_corpus, change):
    catalog, parents, chunks = deepcopy(actual_corpus)
    if change == "missing_parent":
        parents.pop()
    elif change == "wrong_city":
        chunks[0]["city"] = "错误城市"
    elif change == "excluded_version":
        law = next(l for l in catalog["laws"] if l["law_id"] == parents[0]["law_id"])
        law["review"]["status"] = "excluded"
    else:
        chunks[0]["original_text"] += "污染"
    with pytest.raises(ValueError):
        validate_corpus(catalog, parents, chunks)


def test_complete_regeneration_is_byte_stable(tmp_path, actual_corpus):
    if not SOURCE.exists():
        pytest.skip("本地固定提交克隆不存在")
    out = tmp_path / "corpus"
    shutil.copytree(OUTPUT / "evidence", out / "evidence")
    shutil.copytree(OUTPUT / "supplements", out / "supplements")
    for name in ["reviews.json", "supplements.json"]:
        shutil.copyfile(OUTPUT / name, out / name)
    prepare_corpus(SOURCE, out, TODAY)
    for name in ["catalog.json", "provisions.json", "chunks.jsonl", "issues.jsonl", "statistics.json"]:
        assert digest((out / name).read_bytes()) == digest((OUTPUT / name).read_bytes()), name
