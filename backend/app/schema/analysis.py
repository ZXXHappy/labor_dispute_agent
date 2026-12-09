from pydantic import BaseModel, Field


class CaseRequest(BaseModel):
    case: str = Field(min_length=10, max_length=12000)
    case_id: str | None = None
    request_id: str | None = Field(default=None, min_length=1, max_length=200, pattern=r"\S")
    clarification_id: str | None = Field(default=None, min_length=1, max_length=200)
