from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse, StreamingResponse

from ..config import Settings
from ..dependencies import get_analyzer, get_case_service, get_settings
from ..exceptions import CaseNotFoundError
from ..schema.analysis import CaseRequest
from ..schema.case import ArticleResponse, AnalysisResponse, CaseDetailResponse, CaseSummaryResponse, CaseTurnRequest, CaseTurnResponse, TurnStatusResponse
from ..service.cases import CaseService
from ..service.workflow import Analyzer


router = APIRouter(prefix="/api")


@router.get("/health")
async def health(settings: Settings = Depends(get_settings)) -> dict:
    return {"status": "ok", "chat_model": settings.chat_model,
            "knowledge_collection": settings.milvus_collection,
            "business_database": settings.business_mysql_database, "checkpoint_backend": "sqlite"}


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
