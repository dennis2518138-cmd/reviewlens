import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.rag import index_reviews     


def load_rows(path: str) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def write_catalog(rows: list[dict], path: Path) -> dict:
    """把 product_id → category 落成一张表，避免业务代码靠 ID 前缀猜品类。"""
    cat = {}
    for r in rows:
        pid, c = r.get("product_id"), r.get("category")
        if pid and c:
            cat[pid] = c
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cat, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    return cat


def main() -> None:
    ap = argparse.ArgumentParser(description="把评论写入向量库")
    ap.add_argument("--input", default=str(ROOT / "data" / "reviews_raw.jsonl"))
    ap.add_argument("--keep", action="store_true", help="增量模式：不删旧集合")
    ap.add_argument("--catalog-only", action="store_true", help="只重建 data/catalog.json，不动向量库")
    args = ap.parse_args()

    rows = load_rows(args.input)
    cat = write_catalog(rows, ROOT / "data" / "catalog.json")
    print(json.dumps({"catalog": cat}, ensure_ascii=False))

    if args.catalog_only:
        return

    stats = index_reviews(rows, reset=not args.keep)
    # 索引变了，BM25 里缓存的旧文档必须失效，否则混合召回会用到上一版语料
    try:
        from app.rag import reset_bm25
        reset_bm25()
    except Exception:
        pass
    print(json.dumps(stats, ensure_ascii=False))
    if stats["indexed"] == 0:
        raise SystemExit("没有可入库的评论，检查输入文件")


if __name__ == "__main__":
    main()
