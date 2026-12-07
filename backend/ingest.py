import argparse
from pathlib import Path
import shutil
import sys

from backend.app.config import Settings
from backend.app.exceptions import EmbeddingServiceError, KnowledgeServiceError
from backend.app.service.knowledge import KnowledgeBase, SUPPORTED_SUFFIXES


def main() -> None:
    parser = argparse.ArgumentParser(description="将 PDF、DOCX、TXT 法规按条入库")
    parser.add_argument("paths", nargs="*", type=Path, help="文件路径；留空则扫描 data/pdfs、data/docxs、data/txts")
    args = parser.parse_args()
    settings = Settings()
    settings.validate()
    paths = args.paths or sorted(
        path
        for folder in settings.document_dirs.values()
        if folder.is_dir()
        for path in folder.iterdir()
        if path.is_file() and path.suffix.lower() in SUPPORTED_SUFFIXES
    )
    if not paths:
        parser.error("未找到 .pdf、.docx 或 .txt 文件；请放入对应的 data 子目录或指定文件路径")
    knowledge = KnowledgeBase(settings)
    failures = 0
    for path in paths:
        try:
            suffix = path.suffix.lower()
            if suffix not in SUPPORTED_SUFFIXES or not path.is_file():
                raise ValueError(f"{path}: 不是存在的受支持法规文件")
            folder = settings.document_dirs[suffix]
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / path.name
            if path.resolve() != target.resolve():
                shutil.copy2(path, target)
            count = knowledge.ingest_file(target)
            print(f"{target.name}: {count} 个检索块已入库")
        except (OSError, ValueError, EmbeddingServiceError, KnowledgeServiceError) as exc:
            failures += 1
            print(f"失败：{exc}", file=sys.stderr)
    knowledge.close()
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
