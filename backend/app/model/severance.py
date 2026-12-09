"""仅用于读取历史 shebao 结果的参数/金额契约；不会注册或执行旧工具。"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, HttpUrl, StrictInt


Scenario = Literal["N", "N+1", "2N", "N+2"]
Money = Annotated[FiniteFloat, Field(strict=True, ge=0)]
PositiveMoney = Annotated[FiniteFloat, Field(strict=True, gt=0)]


class SeveranceArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    monthlySalary: Money
    workMonths: Annotated[StrictInt, Field(gt=0)]
    type: Scenario
    avgWage: PositiveMoney
    taxFreeLimit: Money
    city: str | None = Field(default=None, max_length=80)
    noticeSalary: Money | None = None


class SeveranceData(BaseModel):
    """The five required output fields and optional, actually observed details."""

    model_config = ConfigDict(extra="allow")
    grossSeverance: Money
    netSeverance: Money
    tax: Money
    taxFreeLimit: Money
    canonicalUrl: HttpUrl
    type: Scenario | None = None
    nMultiplier: FiniteFloat | None = None
    severanceBase: Money | None = None
    applicableMonths: FiniteFloat | None = None
    isBaseCapped: bool | None = None
    isYearsCapped: bool | None = None
    nPay: Money | None = None
    plusMonths: FiniteFloat | None = None
    plusPay: Money | None = None
