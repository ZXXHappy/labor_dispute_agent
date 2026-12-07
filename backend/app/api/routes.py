from pathlib import Path
from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse, Response
from fastapi.responses import JSONResponse, StreamingResponse

from ..config import Settings
from ..dependencies import get_analyzer, get_case_service, get_settings
from ..exceptions import CaseNotFoundError
from ..schema.analysis import CaseRequest
from ..schema.case import AnalysisResponse, CaseDetailResponse, CaseSummaryResponse, CaseTurnRequest, CaseTurnResponse, TurnStatusResponse
from ..service.cases import CaseService
from ..service.knowledge import decode_txt
from ..service.workflow import Analyzer


router = APIRouter(prefix="/api")


@router.get("/health")
async def health(settings: Settings = Depends(get_settings)) -> dict:
    return {"status": "ok", "chat_model": settings.chat_model}


@router.post("/analyze", response_model=AnalysisResponse)
async def analyze(request: CaseRequest, analyzer: Analyzer = Depends(get_analyzer)) -> dict:
    case = request.case.strip()
    if not case:
        raise HTTPException(status_code=422, detail="案情不能为空")
    return await analyzer.run(case)


@router.get("/cases", response_model=list[CaseSummaryResponse])
async def list_cases(cases: CaseService = Depends(get_case_service)) -> list[dict]:
    return [asdict(item) for item in await cases.list_cases()]


@router.post("/case-turns", response_model=CaseTurnResponse | TurnStatusResponse)
async def case_turn(request: CaseTurnRequest, cases: CaseService = Depends(get_case_service)):
    if not request.message.strip():
        raise HTTPException(status_code=422, detail="消息不能为空")
    result = await cases.turn(request.message.strip(), request.case_id, request.request_id)
    if result["status"] in {"pending", "running"}:
        return JSONResponse(status_code=202, content=TurnStatusResponse.model_validate(result).model_dump(mode="json"))
    return result


@router.get("/turns/{turn_id}", response_model=TurnStatusResponse)
async def get_turn(turn_id: str, cases: CaseService = Depends(get_case_service)) -> dict:
    return await cases.get_turn(turn_id)


@router.post("/case-turns/stream")
async def stream_case_turn(request: CaseTurnRequest, cases: CaseService = Depends(get_case_service)):
    if not request.message.strip():
        raise HTTPException(status_code=422, detail="消息不能为空")
    turn = await cases.start_turn(request.message.strip(), request.case_id, request.request_id)
    return StreamingResponse(cases.stream_events(turn["turn_id"]), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache", "X-Accel-Buffering": "no", "X-Turn-ID": turn["turn_id"],
    })


@router.get("/cases/{case_id}", response_model=CaseDetailResponse)
async def get_case(case_id: str, cases: CaseService = Depends(get_case_service)) -> dict:
    detail = await cases.get_case(case_id)
    if detail is None:
        raise CaseNotFoundError
    return asdict(detail)


@router.get("/documents/{filename}")
def document(filename: str, settings: Settings = Depends(get_settings)) -> Response:
    if Path(filename).name != filename or "/" in filename or "\\" in filename or "\x00" in filename:
        raise HTTPException(status_code=404)
    suffix = Path(filename).suffix.lower()
    folder = settings.document_dirs.get(suffix)
    if folder is None:
        raise HTTPException(status_code=404)
    root = folder.resolve()
    path = (root / filename).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise HTTPException(status_code=404)
    if suffix == ".txt":
        try:
            return PlainTextResponse(decode_txt(path.read_bytes(), filename))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="文本文件无法解码") from exc
    if suffix == ".docx":
        return FileResponse(
            path,
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            filename=filename,
            content_disposition_type="attachment",
        )
    return FileResponse(path, media_type="application/pdf")
