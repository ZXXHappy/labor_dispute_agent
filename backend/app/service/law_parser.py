"""法律名称、条号与标题规范化；不解析或切分用户材料。"""
import re
import unicodedata

NUMERAL = r"[〇零一二三四五六七八九十百千万两0-9０-９]+"
# A heading must begin a line. Inline mentions and a wrapped
# "第三条规定……" citation must not become a new article.
ARTICLE_RE = re.compile(
    rf"(?m)^[ \t\u3000]*第[ \t\u3000]*(?P<main>{NUMERAL})[ \t\u3000]*条"
    rf"(?:[ \t\u3000]*之[ \t\u3000]*(?P<suffix>{NUMERAL}))?"
    r"(?![ \t\u3000]*之)(?!(?:规定|的规定|所述|所列|明确|指出|要求))"
)


def normalize_article_number(value: str) -> str:
    value = unicodedata.normalize("NFKC", value.strip())
    match = re.fullmatch(
        rf"(?:第[ \t\u3000]*)?(?P<main>{NUMERAL})(?:[ \t\u3000]*条)?"
        rf"(?:[ \t\u3000]*之[ \t\u3000]*(?P<suffix>{NUMERAL}))?",
        value,
    )
    if not match:
        return value
    main = match.group("main")
    suffix = match.group("suffix")
    return main + (f"之{suffix}" if suffix else "")


def article_label(number: str) -> str:
    main, _, suffix = number.partition("之")
    return f"第{main}条" + (f"之{suffix}" if suffix else "")


def normalize_law_name(value: str) -> str:
    """Match common short names while keeping different laws and versions distinct."""
    value = unicodedata.normalize("NFKC", value).strip().strip("《》")
    value = re.sub(r"\.(?:pdf|docx|txt)$", "", value, flags=re.IGNORECASE)
    value = re.sub(r"[_-]\d{8}$", "", value)
    return "".join(value.removeprefix("中华人民共和国").split())


def _number_key(value: str) -> str:
    """Compare Arabic and Chinese article numbers without changing stored labels."""
    def integer(text: str) -> str:
        if text.isdigit():
            return str(int(text))
        digits = dict(zip("零〇一二三四五六七八九两", [0, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 2]))
        units = {"十": 10, "百": 100, "千": 1000, "万": 10000}
        total, current = 0, 0
        for char in text:
            if char in digits:
                current = digits[char]
            elif char in units:
                total += (current or 1) * units[char]
                current = 0
            else:
                return text
        return str(total + current)
    return "之".join(integer(part) for part in normalize_article_number(value).split("之"))

