from pydantic import BaseModel, Field


class CaseRequest(BaseModel):
    case: str = Field(min_length=10, max_length=12000)
