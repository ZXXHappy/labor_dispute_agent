from typing import Annotated, Literal

from pydantic import BaseModel, Field

from ..model.severance import SeveranceArguments, SeveranceData


class ArticleResponse(BaseModel):
    id: str
    law_name: str
    article_number: str
    article_label: str
    text: str
    source_file: str
    source_type: str
    pages: list[int]
    start_page: int | None = None
    end_page: int | None = None
    law_id: str | None = None
    provision_id: str | None = None
    source_url: str | None = None
    region_level: str | None = None
    province: str | None = None
    city: str | None = None
    unit_kind: str | None = None


class ArticleSourceResponse(BaseModel):
    law_name: str
    article_number: str
    source_file: str


class LookupSuccess(BaseModel):
    status: Literal["ok"]
    article: ArticleResponse


class LookupNotFound(BaseModel):
    status: Literal["not_found"]
    law_name: str
    article_number: str


class LookupAmbiguous(BaseModel):
    status: Literal["ambiguous"]
    candidates: list[ArticleSourceResponse]


class CompensationParameters(BaseModel):
    service_years: int
    service_months: int
    service_days: int
    average_wage: str
    minimum_wage: str
    local_average_wage: str


class CompensationSuccess(BaseModel):
    status: Literal["ok"]
    scenario: Literal["经济补偿N"]
    currency: Literal["CNY"]
    parameters: CompensationParameters
    compensation_months: str
    wage_base: str
    amount: str
    high_wage_cap_applied: bool
    steps: list[str]
    basis: list[str]
    provided_facts: dict[str, str]
    standard_context: str


class CompensationNeedsInput(BaseModel):
    status: Literal["needs_input"]
    missing_fields: list[str]
    provided_facts: dict[str, str]
    basis: list[str]


class LookupToolResponse(BaseModel):
    name: Literal["lookup_law_article"]
    tool_call_id: str
    result: Annotated[LookupSuccess | LookupNotFound | LookupAmbiguous, Field(discriminator="status")]


class CompensationToolResponse(BaseModel):
    """Read-only compatibility for stored local-calculator results; never executed."""

    name: Literal["estimate_compensation"]
    tool_call_id: str
    result: Annotated[CompensationSuccess | CompensationNeedsInput, Field(discriminator="status")]


class SeveranceSuccess(BaseModel):
    status: Literal["ok"]
    source: Literal["china-shebao-mcp"]
    arguments: SeveranceArguments
    data: SeveranceData
    content: list[str]
    minimum_wage: float
    standard_context: str
    limitations: list[str]


class SeveranceNeedsInput(BaseModel):
    status: Literal["needs_input"]
    message: str
    missing_fields: list[str]


class SeveranceUnsupported(BaseModel):
    status: Literal["unsupported"]
    message: str


class SeveranceServiceError(BaseModel):
    status: Literal["service_error"]
    code: str
    message: str


class SeveranceToolResponse(BaseModel):
    name: Literal["calculate_severance_pay"]
    tool_call_id: str
    result: Annotated[SeveranceSuccess | SeveranceNeedsInput | SeveranceUnsupported | SeveranceServiceError, Field(discriminator="status")]


class AnalysisResponse(BaseModel):
    facts: list[str]
    issues: list[str]
    articles: list[ArticleResponse]
    analysis: str
    missing_information: list[str]
    suggestions: list[str] = []
    tool_results: list[Annotated[LookupToolResponse | SeveranceToolResponse | CompensationToolResponse, Field(discriminator="name")]] = Field(default_factory=list)


class MessageRequest(BaseModel):
    message: str = Field(min_length=1, max_length=12000)


class CaseTurnRequest(MessageRequest):
    case_id: str | None = None
    request_id: str | None = Field(default=None, min_length=1, max_length=200, pattern=r"\S")


class CaseSummaryResponse(BaseModel):
    id: str
    title: str
    created_at: str
    updated_at: str


class CaseMessageResponse(BaseModel):
    id: int
    role: Literal["user", "assistant"]
    content: str
    created_at: str
    result: AnalysisResponse | None = None


class CaseDetailResponse(BaseModel):
    summary: CaseSummaryResponse
    messages: list[CaseMessageResponse]
    facts: dict[str, str]
    question: str
    result: AnalysisResponse | None


class CaseTurnResponse(BaseModel):
    case_id: str
    messages: list[CaseMessageResponse]
    facts: dict[str, str]
    question: str
    result: AnalysisResponse
    analysis: str
    articles: list[ArticleResponse]
    suggestions: list[str]
    turn_id: str | None = None
    request_id: str | None = None
    status: Literal["succeeded"] = "succeeded"


class TurnStatusResponse(BaseModel):
    turn_id: str
    request_id: str
    case_id: str
    status: Literal["pending", "running", "succeeded", "failed"]
    last_stage: str
    checkpoint_id: str | None
    facts_version: str | None
    error_code: str | None
    created_at: str
    updated_at: str
    response: CaseTurnResponse | None = None
