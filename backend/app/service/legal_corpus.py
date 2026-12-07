"""固定上游、效力门禁、原文父文档和检索子块生成；不连接模型或 Milvus。"""
from collections import Counter
from datetime import date
import hashlib
import json
from pathlib import Path
import re
import subprocess

from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter

from .law_parser import ARTICLE_RE, _number_key, normalize_article_number

UPSTREAM_URL = "https://github.com/yizhi-shi/labor-law-cn"
UPSTREAM_COMMIT = "751786201059a55816177936c358f6419e6801a6"
# 300/500/1000 真实对照：500 与 1000 的父文档指标持平，保留子块更少的 1000。
# 依据 evaluation/chunk_size/summary.json；这里是正式语料的唯一长度配置。
CHUNK_SIZE = 1000
CHUNK_OVERLAP = 0
SEPARATORS = ["\n\n", "\n", "。", "；", "！", "？", "，", ""]
MAX_TEXT_BYTES = 65535
# 前缀也计入文本预算；8192 Token 的最终精确预算留给第二阶段供应商 tokenizer。
MAX_RETRIEVAL_CHARS = 1800
PARTIAL_REVIEW_REQUIRED = {"flk-ff80808177e75f88017800739d621b12": {"article:32"}}
PROVINCES = set("北京市 天津市 上海市 重庆市 河北省 山西省 辽宁省 吉林省 黑龙江省 江苏省 浙江省 安徽省 福建省 江西省 山东省 河南省 湖北省 湖南省 广东省 海南省 四川省 贵州省 云南省 陕西省 甘肃省 青海省 内蒙古自治区 广西壮族自治区 西藏自治区 宁夏回族自治区 新疆维吾尔自治区".split())
MUNICIPALITIES = {"北京市", "上海市", "天津市", "重庆市"}
APPROVED_STATUSES = {"approved", "approved_with_warnings"}


def is_approved(entry: dict) -> bool:
    return entry["review"]["status"] in APPROVED_STATUSES and not entry["exclusion_reasons"]


def provision_identity(law_id: str, locator: str) -> str:
    return digest(json.dumps(["provision", law_id, locator], ensure_ascii=False, separators=(",", ":")))


def chunk_identity(provision_id: str, part: int, text: str) -> str:
    return digest(json.dumps(["chunk", provision_id, part, digest(text)], ensure_ascii=False, separators=(",", ":")))


def digest(value: str | bytes) -> str:
    return hashlib.sha256(value.encode("utf-8") if isinstance(value, str) else value).hexdigest()


def read_json(path: Path):
    return json.loads(path.read_text("utf-8"))


def write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", "utf-8")


def markdown_body(text: str) -> str:
    """只移除确定的 YAML 外壳，不重新解析或改写正文。"""
    if text.startswith("---\n"):
        _, separator, body = text[4:].partition("\n---\n")
        if not separator:
            raise ValueError("Markdown 元数据未闭合")
        return body.lstrip("\n")
    return text


def infer_region(record: dict, issuer: str) -> dict:
    province = record.get("province", "")
    title = record["title"]
    if record.get("level_code") != 5:
        if province or re.search(r"(?:省|市|自治区|自治州)人民", issuer):
            raise ValueError("national_region_conflict")
        return {"region_level": "national", "province": "", "city": "", "basis": issuer}
    if province not in PROVINCES:
        raise ValueError("unknown_province")
    # 直辖市属于省级；仅覆盖区县或园区的记录不能借此扩大适用范围。
    if province in MUNICIPALITIES:
        if not title.startswith(province) or not issuer.startswith(province):
            raise ValueError("unknown_municipality_scope")
        return {"region_level": "provincial", "province": province, "city": "", "basis": issuer}
    authority = re.split(r"人民代表大会|人大|人民政府", issuer, maxsplit=1)[0]
    authority = re.sub(r"第[一二三四五六七八九十0-9]+届$", "", authority)
    if authority == province and title.startswith(province):
        return {"region_level": "provincial", "province": province, "city": "", "basis": issuer}
    authority = authority.removeprefix(province)
    if re.fullmatch(r"[\u4e00-\u9fff]{2,20}(?:市|自治州|地区|盟)", authority):
        # 制定机关与标题共同定位；经济特区名称可以省略“市”。
        stem = authority.removesuffix("市")
        if title.startswith(authority) or title.startswith(stem + "经济特区"):
            return {"region_level": "municipal", "province": province, "city": authority, "basis": issuer}
    raise ValueError("unknown_local_scope")


def official_article_numbers(node: dict | None) -> list[str]:
    if not node:
        return []
    result = []
    if re.fullmatch(r"第[〇零一二三四五六七八九十百千万两0-9]+条(?:之[一二三四五六七八九十0-9]+)?", node.get("title", "").strip()):
        result.append(_number_key(node["title"]))
    for child in node.get("children", []):
        result.extend(official_article_numbers(child))
    return result


def paragraph_units(body: str) -> list[dict]:
    """保留真实分项标题和换行；段号是来源定位符，绝不伪造法条。"""
    lines = body.splitlines(keepends=True)
    units, current, section = [], [], "正文"
    for line in lines:
        stripped = line.strip()
        if stripped.startswith(("#", ">", "![")) or stripped == "目　　录":
            continue
        heading = re.match(r"^[一二三四五六七八九十百]+[、．.]", stripped)
        if heading and current:
            units.append({"text": "".join(current).strip(), "section": section})
            current = []
        if heading:
            section = stripped
        if not stripped and current:
            units.append({"text": "".join(current).strip(), "section": section})
            current = []
        elif stripped:
            current.append(line)
    if current:
        units.append({"text": "".join(current).strip(), "section": section})
    return [dict(item, no="", n=index, chapter="", locator=f"paragraph:{index}")
            for index, item in enumerate(units, 1) if item["text"]]


def split_parent(parent: Document, *, chunk_size: int = CHUNK_SIZE) -> list[dict]:
    if chunk_size <= 0:
        raise ValueError("chunk_size 必须为正整数")
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=chunk_size, chunk_overlap=CHUNK_OVERLAP, length_function=len,
        keep_separator="end", strip_whitespace=False, separators=SEPARATORS,
    )
    children = ([parent] if len(parent.page_content) <= chunk_size else splitter.split_documents([parent]))
    if "".join(child.page_content for child in children) != parent.page_content:
        raise ValueError("split_not_lossless")
    result = []
    meta = parent.metadata
    prefix = " | ".join(v for v in [meta["law_name"], meta.get("chapter", ""), meta.get("section", ""), meta["label"]] if v)
    for part, child in enumerate(children, 1):
        raw = child.page_content
        retrieval = prefix + "\n" + raw
        if (len(raw) > chunk_size or len(retrieval) > MAX_RETRIEVAL_CHARS
                or len(retrieval.encode("utf-8")) > MAX_TEXT_BYTES):
            raise ValueError("retrieval_text_budget_exceeded")
        chunk_id = chunk_identity(meta["provision_id"], part, raw)
        result.append({**meta, "chunk_id": chunk_id, "part": part,
                       "original_text": raw, "context_prefix": prefix, "text": retrieval})
    return result


def verify_upstream(source: Path) -> None:
    commit = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"], text=True).strip()
    if commit != UPSTREAM_COMMIT:
        raise ValueError(f"上游提交不匹配：{commit}")
    if subprocess.check_output(["git", "-C", str(source), "status", "--porcelain"], text=True).strip():
        raise ValueError("上游工作区存在修改，不能生成正式语料")


def review_effect(record: dict, evidence: dict, manual: dict, as_of: date) -> tuple[dict, list[str]]:
    reasons = []
    if record["status"] != "有效":
        reasons.append({"已废止": "upstream_repealed", "已修改": "upstream_historical", "尚未生效": "upstream_future"}.get(record["status"], "upstream_unknown"))
    official = evidence.get("response", {}).get("data", {})
    review = {"status": "pending", "checked_on": evidence.get("checked_on"), "evidence_url": evidence.get("url"),
              "official_status": official.get("sxx"), "effective": official.get("sxrq"),
              "promulgated": official.get("gbrq"), "issuer": official.get("zdjgName"), "corrections": [],
              "warnings": [], "isolated_units": []}
    if manual:
        review.update({k: v for k, v in manual.items() if k not in {"replacements", "excluded_units"}})
        review["unit_exclusions"] = manual.get("excluded_units", {})
    if record["status"] != "有效":
        review["status"] = "excluded"
        return review, reasons
    if not official and not manual.get("verified_current"):
        reasons.append("official_effect_unconfirmed")
    if official:
        if official.get("sxx") != 3:
            reasons.append("official_not_current")
        if official.get("bbbs") != record["id"].removeprefix("flk-") or official.get("title") != record["title"]:
            reasons.append("official_identity_mismatch")
        if official.get("gbrq") and record.get("promulgated") and official["gbrq"] != record["promulgated"]:
            reasons.append("official_version_mismatch")
    for key in ["effective", "promulgated"]:
        try:
            value = date.fromisoformat(review.get(key) or "")
            if value > as_of:
                reasons.append("future_" + key)
        except ValueError:
            review["warnings"].append("unconfirmed_" + key)
    if review.get("effective") and review.get("promulgated") and review["effective"] < review["promulgated"]:
        review["warnings"].append("effective_before_version")
    if re.search(r"部分.*(?:废止|取代)|仅作历史|不一致的", record.get("notes", "")) and not manual.get("partial_review_complete"):
        reasons.append("unresolved_partial_effect")
    if record["id"] in PARTIAL_REVIEW_REQUIRED and not manual.get("partial_review_complete"):
        reasons.append("unresolved_partial_effect")
    if record["id"] in PARTIAL_REVIEW_REQUIRED:
        actions = set(manual.get("replacements", {})) | set(manual.get("excluded_units", {}))
        if not PARTIAL_REVIEW_REQUIRED[record["id"]].issubset(actions):
            reasons.append("missing_partial_effect_action")
    if official.get("xgwj") and not manual.get("related_changes_reviewed"):
        reasons.append("unresolved_related_amendment")
    if manual.get("exclude_reason"):
        reasons.append(manual["exclude_reason"])
    for field in ["effective", "promulgated"]:
        if review.get(field) != record.get(field) and review.get(field):
            review["corrections"].append({"field": field, "original": record.get(field), "corrected": review[field], "basis": review.get("evidence_url")})
    review["status"] = review_disposition(record, review, reasons)
    return review, reasons


def review_disposition(record: dict, review: dict, reasons: list[str]) -> str:
    if not reasons:
        return "approved_with_warnings" if review.get("warnings") else "approved"
    if record["status"] != "有效" or review.get("official_status") in {1, 2, 4} or review.get("exclude_reason"):
        return "excluded"
    return "pending"


def screen_units(raw_units: list[dict], body: str, official: dict, review: dict, manual: dict) -> list[dict]:
    """只隔离无法可靠定位的单元；缺号不猜正文，附件不冒充末条的一部分。"""
    marker = re.compile(r"(?m)^(?:#{1,6}\s*)?(?:附件(?:[一二三四五六七八九十0-9]+)?(?:[：:、\s]|$)|附录(?:[：:、\s]|$)|附[：:])")
    normalized = re.sub(r"\s+", "", body)
    units = raw_units or paragraph_units(body)
    numbers = [_number_key(u["no"]) for u in raw_units]
    duplicates = {n for n, count in Counter(numbers).items() if count > 1}
    tree = official_article_numbers(official.get("content"))
    result = []

    def isolate(unit, index, reason, text=None):
        locator = unit.get("locator") or "article:" + _number_key(unit.get("no", ""))
        review["isolated_units"].append({"source_index": index, "locator": locator, "reason": reason,
                                         "text_sha256": digest(text if text is not None else unit["text"])})
        review["warnings"].append("incomplete_text_unit_isolation")

    if raw_units and all(n.isdigit() for n in numbers) and [int(n) for n in numbers] != list(range(1, len(numbers) + 1)):
        review["warnings"].append("article_number_gap_or_duplicate")
    if tree and tree != numbers:
        review["warnings"].append("incomplete_official_article_structure")
    in_unverified_annex = False
    for index, unit in enumerate(units, 1):
        unit = dict(unit)
        text = unit["text"]
        if in_unverified_annex:
            isolate(unit, index, "unverified_attachment_continuation")
            continue
        reason = None
        if not text.strip() or "\ufffd" in text:
            reason = "empty_or_damaged_unit"
        elif raw_units:
            number = _number_key(unit.get("no", ""))
            if number in duplicates:
                reason = "duplicate_article_number"
            elif not re.fullmatch(r"第[〇零一二三四五六七八九十百千万两0-9]+条(?:之[一二三四五六七八九十0-9]+)?", unit["no"]):
                reason = "invalid_article_number"
            elif str(unit.get("n")) != number or unit.get("char_count") != len(text.replace("\n", "")):
                reason = "article_fields_inconsistent"
            elif tree and number not in tree:
                reason = "article_not_in_official_structure"
        if reason is None and any(re.sub(r"\s+", "", line) not in normalized for line in text.splitlines() if line.strip()):
            reason = "unit_not_in_markdown"
        if reason:
            isolate(unit, index, reason)
            continue
        boundary = marker.search(text)
        if boundary:
            main, annex = text[:boundary.start()].rstrip("\n"), text[boundary.start():]
            if manual.get("attachments_reviewed"):
                for item in paragraph_units(annex):
                    result.append({**item, "locator": "annex:" + str(item["n"]), "unit_kind": "attachment"})
            else:
                isolate({**unit, "locator": f"annex:{index}"}, index, "unverified_attachment", annex)
                # 非条文附件跨越多个段落，附件标记之后的段落均属于附件，不能恢复成主体正文。
                in_unverified_annex = not raw_units
            text = main
        if not text.strip():
            continue
        # 官方目录缺号时，前条可能吞入未识别条头；隔离该单元而非把两个法条混合。
        if raw_units and ARTICLE_RE.search(text):
            isolate(unit, index, "embedded_article_heading", text)
            continue
        if re.search(r"(?m)^\|.+\|$|^!\[", text) or len(text) > 10000:
            isolate(unit, index, "unverified_table_or_abnormal_unit", text)
            continue
        unit["text"] = text
        result.append(unit)
    if re.search(r"(?m)^(?:#{1,6}\s*)?(?:附件|附录|附[：:])|^\|.+\|$|^!\[", body) and not manual.get("attachments_reviewed"):
        review["warnings"].append("unstructured_attachment_not_included")
    return result


def prepare_corpus(source: Path, output: Path, as_of: date) -> dict:
    verify_upstream(source)
    output.mkdir(parents=True, exist_ok=True)
    manual_path = output / "reviews.json"
    reviews = read_json(manual_path) if manual_path.exists() else {}
    supplements = read_json(output / "supplements.json") if (output / "supplements.json").exists() else []
    records = read_json(source / "data/index.json")["documents"]
    current_groups = Counter(r.get("version_group") or r["title"] for r in [*records, *supplements]
                             if r["status"] == "有效")
    catalog, parents, chunks, issues = [], [], [], []
    versions_seen, parents_seen = set(), set()
    for record in [*records, *supplements]:
        record = dict(record)
        law_id = record["id"]
        manual = reviews.get(law_id, {})
        evidence_path = output / "evidence" / (law_id + ".json")
        evidence = read_json(evidence_path) if evidence_path.exists() else {}
        review, reasons = review_effect(record, evidence, manual, as_of)
        entry = {"law_id": law_id, "raw_metadata": record, "review": review,
                 "evidence_file": f"evidence/{law_id}.json" if evidence else None,
                 "evidence_sha256": digest(evidence_path.read_bytes()) if evidence else None}
        if manual.get("evidence_files"):
            for filename, expected in manual["evidence_files"].items():
                path = output / filename
                if not path.is_file() or digest(path.read_bytes()) != expected:
                    reasons.append("manual_evidence_missing_or_changed")
        elif manual.get("verified_current"):
            reasons.append("manual_evidence_missing")
        entry["law_id"] = law_id
        try:
            region = infer_region(record, review.get("issuer") or record.get("issuer", ""))
            entry.update(region)
        except ValueError as exc:
            reasons.append(str(exc))
        try:
            path = (output if record.get("supplement") else source) / record["path"]
            body = markdown_body(path.read_text("utf-8"))
            entry["body_sha256"] = digest(body)
            if record.get("sha256") != digest(body):
                reasons.append("body_hash_mismatch")
            if not body.strip() or "\ufffd" in body:
                reasons.append("empty_or_damaged_body")
            article_path = (output / record["articles_path"] if record.get("supplement")
                            else source / "data/articles" / (law_id + ".json"))
            data = read_json(article_path)
            if data.get("id") != law_id or data.get("title") != record["title"]:
                reasons.append("article_identity_mismatch")
            units = data["articles"]
            if len(units) != record["articles"]:
                review["warnings"].append("article_count_metadata_mismatch")
            units = screen_units(units, body, evidence.get("response", {}).get("data", {}), review, manual)
            if not units:
                reasons.append("no_eligible_units")
            entry["source_units"] = len(units)
        except (OSError, ValueError, KeyError) as exc:
            units = []
            reasons.append("source_error:" + str(exc))
        identity = record.get("version_group") or record["title"]
        if record["status"] == "有效" and current_groups[identity] > 1:
            reasons.append("ambiguous_current_versions")
        if identity in versions_seen:
            reasons.append("multiple_current_records_same_law")
        # 只有通过所有门禁的版本才占用去重键，避免坏源挤掉合格来源。
        law_parents, law_chunks = [], []
        if not reasons:
            for unit in units:
                locator = unit.get("locator") or "article:" + _number_key(unit["no"])
                original = unit["text"]
                exclusions = manual.get("excluded_units", {})
                if locator in exclusions:
                    reason = exclusions[locator] if isinstance(exclusions, dict) else "repealed_unit"
                    issues.append({"law_id": law_id, "locator": locator, "reason": reason, "evidence": manual.get("evidence_url")})
                    continue
                replacement = manual.get("replacements", {}).get(locator)
                if replacement:
                    if digest(original) != replacement["original_sha256"]:
                        reasons.append("partial_amendment_original_mismatch")
                        break
                    if (not replacement.get("removed_text") or replacement["removed_text"] not in original
                            or original.replace(replacement["removed_text"], "", 1).lstrip("\n") != replacement["text"]
                            or replacement.get("effective_from", "9999") > as_of.isoformat()):
                        reasons.append("invalid_partial_effect_action")
                        break
                    original = replacement["text"]
                    issues.append({"law_id": law_id, "locator": locator, "reason": "repealed_paragraph_removed", "removed_text": replacement["removed_text"], "evidence": manual.get("evidence_url")})
                    review["corrections"].append({"locator": locator, **replacement})
                provision_id = provision_identity(law_id, locator)
                meta = {"provision_id": provision_id, "law_id": law_id,
                        "law_name": record["title"], "short_title": record.get("short_title", record["title"]),
                        "article_number": normalize_article_number(unit["no"]), "article_index": unit["n"],
                        "unit_kind": unit.get("unit_kind") or ("article" if unit["no"] else "paragraph"), "locator": locator,
                        "label": unit["no"] or (f"附件第{unit['n']}段" if unit.get("unit_kind") == "attachment" else f"原文第{unit['n']}段"), "chapter": unit.get("chapter", ""),
                        "section": unit.get("section", ""), "law_type": record["level"],
                        **{k: entry[k] for k in ["region_level", "province", "city"]},
                        "source_url": review.get("text_source_url") or record["source"], "source_file": law_id.replace(":", "_") + ".md"}
                if not original.strip() or provision_id in parents_seen:
                    reasons.append("empty_or_duplicate_parent")
                    break
                parent = Document(page_content=original, metadata=meta)
                try:
                    law_chunks.extend(split_parent(parent))
                except ValueError as exc:
                    reasons.append(str(exc))
                    break
                law_parents.append({**meta, "text": original, "text_sha256": digest(original)})
            if not law_parents and not reasons:
                reasons.append("no_eligible_units")
        review["warnings"] = sorted(set(review["warnings"]))
        for isolated in review["isolated_units"]:
            issues.append({"law_id": law_id, "disposition": "isolated_unit", **isolated})
        if review["warnings"]:
            issues.append({"law_id": law_id, "disposition": "warning", "warnings": review["warnings"]})
        reasons = sorted(set(reasons))
        review["status"] = review_disposition(record, review, reasons)
        entry["exclusion_reasons"] = reasons
        entry["text_coverage"] = "partial" if review["isolated_units"] or review.get("unit_exclusions") or any("incomplete" in w or "attachment" in w or "gap" in w for w in review["warnings"]) else "structured_units"
        if not reasons:
            versions_seen.add(identity)
            parents_seen.update(p["provision_id"] for p in law_parents)
            parents.extend(law_parents)
            chunks.extend(law_chunks)
        else:
            issues.append({"law_id": law_id, "title": record["title"], "disposition": review["status"], "reasons": reasons,
                           "official_error": evidence.get("error"), "evidence_url": review.get("evidence_url")})
        entry["provision_hashes"] = {p["provision_id"]: p["text_sha256"] for p in law_parents} if not reasons else {}
        catalog.append(entry)
    result = {"schema_version": 3, "review_policy": "current_only_with_warnings", "as_of": as_of.isoformat(), "upstream_url": UPSTREAM_URL,
              "upstream_commit": UPSTREAM_COMMIT, "attribution": "yizhi-shi/labor-law-cn contributors (CC BY 4.0); processing code MIT",
              "chunking": {"chunk_size": CHUNK_SIZE, "chunk_overlap": CHUNK_OVERLAP, "length_function": "len",
                           "keep_separator": "end", "strip_whitespace": False, "separators": SEPARATORS}, "laws": catalog}
    validate_corpus(result, parents, chunks)
    validate_evidence(result, output)
    write_json(output / "catalog.json", result)
    write_json(output / "provisions.json", parents)
    for name, rows in [("chunks.jsonl", chunks), ("issues.jsonl", issues)]:
        (output / name).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), "utf-8")
    for name in ["LICENSE", "LICENSE-CODE"]:
        (output / name).write_bytes((source / name).read_bytes())
    stats = corpus_statistics(result, parents, chunks)
    write_json(output / "statistics.json", stats)
    return stats


def validate_corpus(catalog: dict, parents: list[dict], chunks: list[dict]) -> None:
    """独立于生成循环的全量门禁；第二阶段写库前还应再次调用。"""
    approved = {r["law_id"] for r in catalog["laws"] if is_approved(r)}
    identities = set()
    for entry in catalog["laws"]:
        if entry["review"]["status"] in APPROVED_STATUSES and entry["exclusion_reasons"]:
            raise ValueError("审核通过状态与实质排除原因矛盾")
        if entry["law_id"] not in approved:
            continue
        review = entry["review"]
        identity = entry["raw_metadata"].get("version_group") or entry["raw_metadata"]["title"]
        if identity in identities:
            raise ValueError("同一法规存在多个现行记录")
        identities.add(identity)
        if review["status"] == "approved_with_warnings" and not review.get("warnings"):
            raise ValueError("警告审核结果缺失警告记录")
        if entry["raw_metadata"]["status"] != "有效" or not (review.get("official_status") == 3 or review.get("verified_current")):
            raise ValueError("有效性审核证据不足")
        if any(review.get(k) and review[k] > catalog["as_of"] for k in ["effective", "promulgated"]):
            raise ValueError("日期门禁未通过")
        if entry["law_id"] != entry["raw_metadata"]["id"]:
            raise ValueError("法规 ID 与原始记录不一致")
        if entry["law_id"] in PARTIAL_REVIEW_REQUIRED and not review.get("partial_review_complete"):
            raise ValueError("部分废止未经处理")
        if entry.get("region_level") not in {"national", "provincial", "municipal"}:
            raise ValueError("地域未确认")
        if entry["region_level"] != "national" and entry.get("province") not in PROVINCES:
            raise ValueError("省级地域不规范")
        if entry["region_level"] == "municipal" and not entry.get("city"):
            raise ValueError("市级法规缺失城市")
    parent_map = {p["provision_id"]: p for p in parents}
    law_map = {r["law_id"]: r for r in catalog["laws"]}
    if len(law_map) != len(catalog["laws"]):
        raise ValueError("法规 ID 重复")
    expected_parents = {pid for version in approved for pid in law_map[version]["provision_hashes"]}
    if len(parent_map) != len(parents) or len({c["chunk_id"] for c in chunks}) != len(chunks):
        raise ValueError("父子标识重复")
    if set(parent_map) != expected_parents:
        raise ValueError("父文档与审核目录不一致")
    by_parent = {}
    for child in chunks:
        parent = parent_map.get(child["provision_id"])
        if not parent or parent["law_id"] not in approved or child["law_id"] != parent["law_id"]:
            raise ValueError("未通过审核或父子版本不一致")
        for key in parent.keys() - {"text", "text_sha256"}:
            if child.get(key) != parent[key]:
                raise ValueError("父子元数据不一致")
        if (child["text"] != child["context_prefix"] + "\n" + child["original_text"] or len(child["original_text"]) > catalog["chunking"]["chunk_size"]
                or len(child["text"]) > MAX_RETRIEVAL_CHARS or len(child["text"].encode("utf-8")) > MAX_TEXT_BYTES):
            raise ValueError("检索上下文与原文混淆或分块超长")
        if child["chunk_id"] != chunk_identity(parent["provision_id"], child["part"], child["original_text"]):
            raise ValueError("子块标识不匹配")
        by_parent.setdefault(child["provision_id"], []).append(child)
    for parent in parents:
        children = sorted(by_parent.get(parent["provision_id"], []), key=lambda c: c["part"])
        if parent["law_id"] not in approved or [c["part"] for c in children] != list(range(1, len(children) + 1)):
            raise ValueError("父文档未审核或缺少子块")
        if not children or "".join(c["original_text"] for c in children) != parent["text"] or digest(parent["text"]) != parent["text_sha256"]:
            raise ValueError("父文档无法无损恢复")
        entry = law_map[parent["law_id"]]
        if (parent["text_sha256"] != entry["provision_hashes"][parent["provision_id"]]
                or parent["provision_id"] != provision_identity(parent["law_id"], parent["locator"])):
            raise ValueError("父文档身份或正文与审核目录不一致")
        if any(parent[k] != entry[k] for k in ["region_level", "province", "city"]):
            raise ValueError("父文档地域与审核目录不一致")
        if parent["locator"] in entry["review"].get("unit_exclusions", {}):
            raise ValueError("排除单元混入父文档")
        if parent["locator"] in {u["locator"] for u in entry["review"].get("isolated_units", [])}:
            raise ValueError("待核验单元混入父文档")
        for correction in entry["review"].get("corrections", []):
            if correction.get("removed_text") and correction["removed_text"] in parent["text"]:
                raise ValueError("已废止款项混入父文档")


def validate_evidence(catalog: dict, output: Path) -> None:
    for entry in catalog["laws"]:
        if not is_approved(entry):
            continue
        expected = dict(entry["review"].get("evidence_files", {}))
        if entry.get("evidence_file"):
            expected[entry["evidence_file"]] = entry["evidence_sha256"]
        if not expected:
            raise ValueError("缺失效力核验证据")
        for filename, sha in expected.items():
            path = (output / filename).resolve()
            if not path.is_relative_to(output.resolve()) or not path.is_file() or digest(path.read_bytes()) != sha:
                raise ValueError(f"核验证据缺失或改变：{filename}")
        if entry.get("evidence_file"):
            official = read_json(output / entry["evidence_file"]).get("response", {}).get("data", {})
            raw = entry["raw_metadata"]
            if official and (official.get("sxx") != 3 or official.get("bbbs") != entry["law_id"].removeprefix("flk-")
                             or official.get("title") != raw["title"]
                             or official.get("gbrq") and raw.get("promulgated") and official["gbrq"] != raw["promulgated"]):
                raise ValueError("官方证据与现行版本身份不一致")


def corpus_statistics(catalog: dict, parents: list[dict], chunks: list[dict]) -> dict:
    approved = [r for r in catalog["laws"] if is_approved(r)]
    def distribution(values):
        values = sorted(values)
        return {"count": len(values), "min": min(values, default=0), "max": max(values, default=0),
                **{f"p{p}": values[min(len(values) - 1, int(len(values) * p / 100))] if values else 0 for p in [50, 90, 95, 99]}}
    return {"upstream_laws": sum(not r["raw_metadata"].get("supplement") for r in catalog["laws"]),
            "upstream_candidates": sum(r["raw_metadata"]["status"] == "有效" and not r["raw_metadata"].get("supplement") for r in catalog["laws"]),
            "supplements": sum(bool(r["raw_metadata"].get("supplement")) for r in catalog["laws"]),
            "approved_laws": len(approved), "excluded_laws": len(catalog["laws"]) - len(approved),
            "fully_approved_laws": sum(r["review"]["status"] == "approved" for r in approved),
            "approved_with_warnings": sum(r["review"]["status"] == "approved_with_warnings" for r in approved),
            "warning_reasons": dict(Counter(w for r in catalog["laws"] for w in r["review"].get("warnings", []))),
            "isolated_units": sum(len(r["review"].get("isolated_units", [])) for r in catalog["laws"]),
            "dispositions": dict(Counter(r["review"]["status"] for r in catalog["laws"])),
            "regions": dict(Counter(r["region_level"] for r in approved)),
            "exclusion_reasons": dict(Counter(reason for r in catalog["laws"] for reason in r["exclusion_reasons"])),
            "parent_units": len(parents), "unit_kinds": dict(Counter(p["unit_kind"] for p in parents)),
            "chunks": len(chunks), "parent_characters": sum(len(p["text"]) for p in parents),
            "parent_lengths": distribution([len(p["text"]) for p in parents]),
            "original_chunk_lengths": distribution([len(c["original_text"]) for c in chunks]),
            "retrieval_chunk_lengths": distribution([len(c["text"]) for c in chunks]),
            "retrieval_max_utf8_bytes": max((len(c["text"].encode("utf-8")) for c in chunks), default=0)}
