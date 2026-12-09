from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException, File, Form, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

from ..config import Settings
from ..dependencies import get_analyzer, get_case_service, get_settings
from ..exceptions import CaseNotFoundError
from ..schema.analysis import CaseRequest
from ..schema.case import ArticleResponse, CaseBlockedResponse, CaseClarificationResponse, CaseDetailResponse, CaseSummaryResponse, CaseTurnRequest, CaseTurnResponse, LegacyAnalysisResponse, RecoveryRequest, TurnStatusResponse
from ..service.cases import CaseService
from ..service.workflow import Analyzer
from ..service.attachments import AttachmentService, MAX_FILE_BYTES


router = APIRouter(prefix="/api")


@router.get("/health")
async def health(settings: Settings = Depends(get_settings)) -> dict:
    return {"status": "ok", "chat_model": settings.chat_model,
            "knowledge_collection": settings.milvus_collection,
            "business_database": settings.business_mysql_database, "checkpoint_backend": "sqlite"}


@router.post("/analyze", response_model=LegacyAnalysisResponse | CaseClarificationResponse | CaseBlockedResponse | TurnStatusResponse)
async def analyze(request: CaseRequest, cases: CaseService = Depends(get_case_service)):
    case = request.case.strip()
    if not case:
        raise HTTPException(status_code=422, detail="案情不能为空")
    response = await cases.turn(case, request.case_id, request.request_id, request.clarification_id)
    if response["status"] in {"pending", "running"}:
        return JSONResponse(status_code=202, content=TurnStatusResponse.model_validate(response).model_dump(mode="json"))
    if response["status"] == "succeeded":
        return {**response["result"], **{key: response[key] for key in ("case_id", "turn_id", "request_id", "status")}}
    return response


@router.get("/cases", response_model=list[CaseSummaryResponse])
async def list_cases(cases: CaseService = Depends(get_case_service)) -> list[dict]:
    return [asdict(item) for item in await cases.list_cases()]


@router.post("/case-turns", response_model=CaseTurnResponse | CaseClarificationResponse | CaseBlockedResponse | TurnStatusResponse)
async def case_turn(request: CaseTurnRequest, cases: CaseService = Depends(get_case_service)):
    if not request.message.strip():
        raise HTTPException(status_code=422, detail="消息不能为空")
    result = await cases.turn(request.message.strip(), request.case_id, request.request_id, request.clarification_id, attachment_ids=request.attachment_ids)
    if result["status"] in {"pending", "running"}:
        return JSONResponse(status_code=202, content=TurnStatusResponse.model_validate(result).model_dump(mode="json"))
    return result


@router.get("/turns/{turn_id}", response_model=TurnStatusResponse)
async def get_turn(turn_id: str, cases: CaseService = Depends(get_case_service)) -> dict:
    return await cases.get_turn(turn_id)


@router.post("/turns/{turn_id}/resume", response_model=CaseTurnResponse | CaseBlockedResponse | CaseClarificationResponse | TurnStatusResponse)
async def resume_turn(turn_id: str, request: RecoveryRequest, cases: CaseService = Depends(get_case_service)):
    return await cases.resume_turn(turn_id, request.request_id)


@router.post("/case-turns/stream")
async def stream_case_turn(request: CaseTurnRequest, cases: CaseService = Depends(get_case_service)):
    if not request.message.strip():
        raise HTTPException(status_code=422, detail="消息不能为空")
    turn = await cases.start_turn(request.message.strip(), request.case_id, request.request_id, request.clarification_id, attachment_ids=request.attachment_ids)
    return StreamingResponse(cases.stream_events(turn["turn_id"]), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache", "X-Accel-Buffering": "no", "X-Turn-ID": turn["turn_id"],
    })


@router.get("/cases/{case_id}", response_model=CaseDetailResponse)
async def get_case(case_id: str, cases: CaseService = Depends(get_case_service)) -> dict:
    detail = await cases.get_case(case_id)
    if detail is None:
        raise CaseNotFoundError
    return asdict(detail)


@router.post("/case-attachments", status_code=201, max_body_size=MAX_FILE_BYTES + 65536,
             form_limits={"max_files": 1, "max_fields": 2, "max_part_size": 1024})
async def upload_attachment(file: UploadFile = File(...), case_id: str | None = Form(None),
                            csv_kind: str | None = Form(None), cases: CaseService = Depends(get_case_service)):
    return await AttachmentService(cases).upload(file, case_id, csv_kind)


@router.get("/cases/{case_id}/attachments")
async def list_attachments(case_id: str, cases: CaseService = Depends(get_case_service)):
    if await cases.repository.get_summary(case_id) is None:
        raise CaseNotFoundError
    return await AttachmentService(cases).list(case_id)


@router.get("/cases/{case_id}/attachments/{attachment_id}")
async def download_attachment(case_id: str, attachment_id: str, cases: CaseService = Depends(get_case_service)):
    path, filename = await AttachmentService(cases).download(case_id, attachment_id)
    return FileResponse(path, filename=filename, media_type="application/octet-stream", headers={"X-Content-Type-Options": "nosniff"})


@router.delete("/cases/{case_id}/attachments/{attachment_id}")
async def delete_attachment(case_id: str, attachment_id: str, cases: CaseService = Depends(get_case_service)):
    return await AttachmentService(cases).delete(case_id, attachment_id)


@router.get("/law-provisions/{provision_id}", response_model=ArticleResponse)
async def law_provision(provision_id: str, province: str | None = None, city: str | None = None,
                        analyzer: Analyzer = Depends(get_analyzer)):
    try:
        article = await analyzer.knowledge.aget_article(provision_id=provision_id, province=province, city=city)
    except ValueError as exc:
        raise HTTPException(status_code=422) from exc
    if not article:
        raise HTTPException(status_code=404)
    return article


@router.get("/documents/{filename}")
async def document(filename: str):
    return JSONResponse(status_code=410, content={"detail": "旧版法规来源已退役，历史引用保留；不能自动映射为新版法规。"})
