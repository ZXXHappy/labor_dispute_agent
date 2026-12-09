"""模型只能引用服务端提供的材料片段，来源身份和哈希由程序填写。"""

from pydantic import BaseModel, ConfigDict, Field


class MaterialFact(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fact_key: str = Field(min_length=1, max_length=120)
    value: str = Field(min_length=1, max_length=1200)
    attachment_id: str
    location: str = Field(min_length=1, max_length=120)
    quote: str = Field(min_length=1, max_length=600)
    conflicts_with_user: bool = False
    calculation_fields: list[str] = Field(default_factory=list, max_length=12, description="由此材料事实提供的计算参数字段；不确定或冲突时不填写")
