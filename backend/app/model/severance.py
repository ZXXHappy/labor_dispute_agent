"""Typed facts and the arguments accepted by the discovered shebao MCP tool."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, HttpUrl, StrictInt


Scenario = Literal["N", "N+1", "2N", "N+2"]
Money = Annotated[FiniteFloat, Field(strict=True, ge=0)]
PositiveMoney = Annotated[FiniteFloat, Field(strict=True, gt=0)]


class SeveranceInputs(BaseModel):
    """A full snapshot from explicit user facts; unknown/withdrawn values are null."""

    model_config = ConfigDict(extra="forbid")
    type: Scenario | None = Field(default=None, description="用户明确选择的试算方案；不等于法律性质认定；取消/改问其他问题时可为null")
    monthlySalary: Money | None = Field(default=None, description="平均应得月工资（元，含奖金津贴等）；不足12个月按实际工作月数平均；不是实发或底薪")
    workMonths: Annotated[StrictInt, Field(ge=0)] | None = Field(default=None, description="确认计入工龄的总整月数；三年=36，两年五个月=29；不是补偿月数N，不做半年进位")
    remainderDays: Annotated[StrictInt, Field(ge=0, le=30)] | None = Field(default=None, description="整月外剩余天数；明确整年整月时为0；不能舍弃用户提及的余天")
    city: str | None = Field(default=None, max_length=80, description="用户提供的适用城市；仅标注，不用于推算标准")
    noticeSalary: Money | None = Field(default=None, description="用户提供的上一个月实际工资，N+1、N+2需要；不得默认等于平均工资")
    avgWage: PositiveMoney | None = Field(default=None, description="用户提供的适用年度当地职工月平均工资；不得从社保缴费上限或常识推算")
    taxFreeLimit: Money | None = Field(default=None, description="用户单独提供的当地税务公告免税额度；不得用avgWage乘36或城市名推算，明确的0允许")
    minimumWage: PositiveMoney | None = Field(default=None, description="用户提供的适用最低月工资，仅在本地核对适用范围，不传远程、不用于补算")
    standardContext: str | None = Field(default=None, max_length=240, description="用户提供的标准适用地区/年度/来源说明，或明确标注的固定测试标准")
    requiresSpecialRules: bool = Field(default=False, description="用户提及跨2008年分段、特殊工龄认定等当前工具无法处理的情况时为true")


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
