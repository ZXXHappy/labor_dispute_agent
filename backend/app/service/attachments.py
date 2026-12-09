"""案件私有材料：有界上传、本地原件、SQLAlchemy 元数据及可信来源快照。"""

import hashlib
import csv
import io
from pathlib import Path
from uuid import UUID, uuid4
from zipfile import BadZipFile, ZipFile

from fastapi import UploadFile
from sqlalchemy import select

from ..model.case import AttachmentRecord, CaseRecord
from ..exceptions import AttachmentError as HTTPException
from ..model.calculation import calculation_model_view
from .document_parser import decode_txt, read_source

MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_ATTACHMENTS = 10
MAX_STORED_ATTACHMENTS = 30
MAX_TEXT_CHARS = 400000
MATERIAL_CONTEXT_CHARS = 16000
SUFFIXES = {".pdf", ".docx", ".txt", ".csv"}


class AttachmentService:
    def __init__(self, cases):
        self.cases = cases
        self.database = cases.repository.database
        self.root = cases.analyzer.settings.attachment_dir.resolve()

    def path(self, attachment_id, suffix):
        try:
            if str(UUID(attachment_id)) != attachment_id or suffix not in SUFFIXES:
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            raise HTTPException(404, "附件不存在") from None
        path = self.root / (attachment_id + suffix)
        if path.resolve().parent != self.root or path.is_symlink():
            raise HTTPException(404, "附件不存在")
        return path

    @staticmethod
    def public(row):
        return {key: getattr(row, key) for key in (
            "attachment_id", "case_id", "filename", "size", "source_sha256", "kind", "status", "error", "created_at", "deleted_at",
        )} | {"summary": row.parsed.get("summary", {}), "locations": [span["location"] for span in row.parsed.get("spans", [])][:100]}

    async def list(self, case_id):
        async with self.database.session() as session:
            return [self.public(row) for row in await session.scalars(select(AttachmentRecord).where(
                AttachmentRecord.case_id == case_id).order_by(AttachmentRecord.created_at))]

    async def record(self, case_id, attachment_id):
        async with self.database.session() as session:
            row = await session.get(AttachmentRecord, attachment_id)
            if row is None or row.case_id != case_id or row.deleted_at:
                raise HTTPException(404, "附件不存在或已删除")
            return row

    async def upload(self, file: UploadFile, case_id: str | None, csv_kind: str | None):
        from .cases import _timestamp
        existing_case_requested = case_id is not None
        if existing_case_requested and await self.cases.repository.get_summary(case_id) is None:
            raise HTTPException(404, "案件不存在")
        filename = (file.filename or "").replace("\\", "/").split("/")[-1]
        if not filename or len(filename) > 240 or any(ord(c) < 32 for c in filename):
            raise HTTPException(422, "附件名称无效")
        suffix = Path(filename).suffix.lower()
        if suffix not in SUFFIXES:
            raise HTTPException(415, "仅支持 PDF、DOCX、TXT 和工资/考勤 CSV")
        if csv_kind not in {None, "payroll", "attendance"}:
            raise HTTPException(422, "CSV 类型应为 payroll 或 attendance")
        attachment_id = str(uuid4())
        path = self.path(attachment_id, suffix)
        self.root.mkdir(parents=True, exist_ok=True)
        size, digest = 0, hashlib.sha256()
        try:
            with path.open("xb") as output:
                while chunk := await file.read(65536):
                    size += len(chunk)
                    if size > MAX_FILE_BYTES:
                        raise HTTPException(413, "每个附件不得超过 10 MiB")
                    digest.update(chunk)
                    output.write(chunk)
            if not size:
                raise HTTPException(422, "不能上传空文件")
            # 解析不持有案件锁；写元数据时再次检查数量和案件，避免并发突破配额。
            parsed, error, kind = {}, None, csv_kind or "document"
            try:
                parsed, kind = await self._parse(path, suffix, csv_kind)
            except Exception as exc:
                # 只暴露本地格式错误，外部 MCP 异常不能回传内部连接信息。
                error = str(exc)[:300] if isinstance(exc, ValueError) else "解析失败，请检查 CSV 类型、内容或计算服务状态"
            case_id = case_id or str(uuid4())
            async with self.cases._case_lock(case_id):
                async with self.database.session() as session:
                    case = await session.get(CaseRecord, case_id)
                    if case is None:
                        # 仅服务端生成的新案件可由上传创建。
                        if existing_case_requested:
                            raise HTTPException(404, "案件不存在")
                        session.add(CaseRecord(id=case_id, title=filename[:40], created_at=_timestamp(), updated_at=_timestamp()))
                    count = len(list(await session.scalars(select(AttachmentRecord.attachment_id).where(
                        AttachmentRecord.case_id == case_id, AttachmentRecord.deleted_at.is_(None)))))
                    if count >= MAX_STORED_ATTACHMENTS:
                        raise HTTPException(422, "每个案件最多保留 30 个未删除附件")
                    row = AttachmentRecord(attachment_id=attachment_id, case_id=case_id, filename=filename,
                        suffix=suffix, size=size, source_sha256=digest.hexdigest(), kind=kind,
                        status="failed" if error else "ready", parsed=parsed, error=error, created_at=_timestamp())
                    session.add(row)
                return self.public(row)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        finally:
            await file.close()

    async def _parse(self, path, suffix, csv_kind):
        def document():
            raw = path.read_bytes()
            if suffix == ".pdf" and not raw.startswith(b"%PDF-"):
                raise ValueError("实际文件不是 PDF")
            if suffix == ".docx":
                try:
                    with ZipFile(path) as archive:
                        if "word/document.xml" not in archive.namelist() or sum(i.file_size for i in archive.infolist()) > 40 * 1024 * 1024:
                            raise ValueError("DOCX 格式无效或解压内容过大")
                except BadZipFile:
                    raise ValueError("实际文件不是 DOCX") from None
            if suffix in {".txt", ".csv"}:
                text = decode_txt(raw, "附件")
                if any(ord(c) < 32 and c not in "\n\r\t" for c in text) or raw.startswith((b"%PDF-", b"PK\x03\x04", b"MZ")):
                    raise ValueError("实际文件不是纯文本")
                if len(text) > (200000 if suffix == ".csv" else MAX_TEXT_CHARS):
                    raise ValueError("提取文本过长，请拆分材料")
                if suffix == ".csv":
                    return text
            text, spans = read_source(path, max_chars=MAX_TEXT_CHARS, max_pages=300)
            if len(text) > MAX_TEXT_CHARS:
                raise ValueError("提取文本过长，请拆分材料")
            return {"text": text, "spans": [span.__dict__ for span in spans]}
        result = await self.cases.workers.run(document)
        if suffix != ".csv":
            return result, "document"
        # 仅检查工具所需列名以路由，CSV 行解析及计算均复用 MCP。
        if csv_kind is None:
            header = next(csv.reader(io.StringIO(result.lstrip("\ufeff"))), [])
            csv_kind = "payroll" if {"month", "gross_wage"} <= set(header) else "attendance" if "work_date" in header else None
        if csv_kind is None:
            raise ValueError("无法识别 CSV 类型：工资表需 month,gross_wage；考勤表需 work_date 等列")
        parsed = await self.cases.analyzer.mcp_client.acall("worker_rights.parse_" + csv_kind + "_csv", {"csv_text": result})
        expected = hashlib.sha256(result.encode("utf-8")).hexdigest()
        if parsed.get("source_sha256") != expected or not parsed.get("record_count"):
            raise ValueError("CSV 来源哈希或记录数校验失败")
        return {"text": result, "text_sha256": expected, "summary": calculation_model_view(parsed), "spans": []}, csv_kind

    async def download(self, case_id, attachment_id):
        row = await self.record(case_id, attachment_id)
        path = self.path(row.attachment_id, row.suffix)
        await self._verify(row, path)
        return path, row.filename

    async def _verify(self, row, path):
        def check():
            if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != row.source_sha256:
                raise HTTPException(409, "原件丢失或来源哈希不匹配，请重新上传")
        await self.cases.workers.run(check)

    async def delete(self, case_id, attachment_id):
        from .cases import _timestamp
        async with self.cases._case_lock(case_id):
            row = await self.record(case_id, attachment_id)
            async with self.database.session() as session:
                stored = await session.get(AttachmentRecord, attachment_id)
                stored.deleted_at = _timestamp()
            self.path(row.attachment_id, row.suffix).unlink(missing_ok=True)
        return {"attachment_id": attachment_id, "deleted": True}

    async def sources(self, case_id, ids):
        if len(ids) > MAX_ATTACHMENTS or len(set(ids)) != len(ids):
            raise HTTPException(422, "每轮最多选择 10 个不同附件")
        rows = [await self.record(case_id, key) for key in ids]
        sources = []
        per_file = MATERIAL_CONTEXT_CHARS // max(1, len(rows))
        for row in rows:
            if row.status != "ready":
                raise HTTPException(422, "解析失败的附件不能参与分析")
            await self._verify(row, self.path(row.attachment_id, row.suffix))
            source = self.public(row)
            if row.kind in {"payroll", "attendance"}:
                source.update(csv_text=row.parsed["text"], text_sha256=row.parsed["text_sha256"], chunks=[])
            else:
                text, chunks, remaining = row.parsed["text"], [], per_file
                for span in row.parsed["spans"]:
                    if remaining <= 0 or len(chunks) >= 40:
                        break
                    excerpt = text[span["start"]:span["end"]][:remaining]
                    chunks.append({"location": span["location"], "start": span["start"], "end": span["start"] + len(excerpt), "text": excerpt})
                    remaining -= len(excerpt)
                source.update(chunks=chunks, truncated=sum(len(chunk["text"]) for chunk in chunks) < len(text))
            sources.append(source)
        return sources
