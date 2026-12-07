"""只读获取官方效力证据；不运行上游采集器、不修改上游文件。"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import hashlib
import json
from pathlib import Path
import time
import subprocess

import httpx

COMMIT = "751786201059a55816177936c358f6419e6801a6"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=Path("data/legal_v4/evidence"))
    parser.add_argument("--retry-failed", action="store_true", help="仅重试未取得官方 JSON 的记录")
    args = parser.parse_args()
    actual = subprocess.check_output(["git", "-C", str(args.source), "rev-parse", "HEAD"], text=True).strip()
    if actual != COMMIT:
        parser.error(f"上游提交不匹配：{actual}")
    args.output.mkdir(parents=True, exist_ok=True)
    records = json.loads((args.source / "data/index.json").read_text("utf-8"))["documents"]
    candidates = [r for r in records if r["status"] == "有效" and r["id"].startswith("flk-")]

    def fetch(record):
        target = args.output / (record["id"] + ".json")
        if target.exists():
            cached = json.loads(target.read_text("utf-8"))
            if not args.retry_failed or "response" in cached:
                return "cached"
        url = "https://flk.npc.gov.cn/law-search/search/flfgDetails?bbbs=" + record["id"][4:]
        result = {"url": url, "checked_on": date.today().isoformat(), "upstream_commit": COMMIT}
        for attempt in range(3):
            try:
                response = httpx.get(url, timeout=20, trust_env=False)
                response.raise_for_status()
                data = response.json()
                if data.get("code") != 200 or not data.get("data"):
                    raise ValueError("官方接口未返回法规详情")
                result.update(response=data, response_sha256=hashlib.sha256(response.content).hexdigest())
                break
            except (httpx.HTTPError, ValueError) as exc:
                result["error"] = f"{type(exc).__name__}: {exc}"
                if attempt < 2:
                    time.sleep(1 + attempt)
        if "response" in result:
            result.pop("error", None)
        target.write_text(json.dumps(result, ensure_ascii=False, indent=2), "utf-8")
        return "ok" if "response" in result else "error"

    counts = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for n, status in enumerate(pool.map(fetch, candidates), 1):
            counts[status] = counts.get(status, 0) + 1
            if n % 25 == 0:
                print(n, len(candidates), counts, flush=True)
    print(counts)


if __name__ == "__main__":
    main()
