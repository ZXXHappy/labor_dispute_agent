"""仅从案件履行事实确定已知地域；冲突或未识别时收窄到全国。"""

from .legal_corpus import MUNICIPALITIES, PROVINCES

LOCATION_KEYS = {
    "工作地点",
    "工作城市",
    "劳动合同履行地",
    "合同履行地",
    "履行地",
    "工作省份",
    "工作地区",
}


def case_region(facts, city_provinces):
    values = [v for k, v in facts.items() if k in LOCATION_KEYS and v.strip()]
    provinces, cities = set(), set()
    aliases = {p.removesuffix("省").removesuffix("市"): p for p in PROVINCES}
    aliases.update(
        {
            "广西": "广西壮族自治区",
            "宁夏": "宁夏回族自治区",
            "新疆": "新疆维吾尔自治区",
            "内蒙古": "内蒙古自治区",
            "西藏": "西藏自治区",
        }
    )
    unresolved = False
    for value in values:
        found = False
        for alias, province in aliases.items():
            if alias in value:
                provinces.add(province)
                found = True
        for city, province in city_provinces.items():
            if city.removesuffix("市") in value:
                cities.add(city)
                provinces.add(province)
                found = True
        if not found and value not in {"未知", "不明确", "待确认"}:
            unresolved = True
        # 已知省份而城市未识别可仅使用省级；不猜测未收录城市的名称。
    if len(provinces) > 1 or len(cities) > 1 or unresolved:
        return {"province": None, "city": None, "needs_clarification": True}
    province = next(iter(provinces), None)
    city = next(iter(cities), None)
    if province in MUNICIPALITIES:
        city = None
    return {
        "province": province,
        "city": city,
        "needs_clarification": not bool(province),
    }
