"""Preprocess source files listed in a catalog and register them for review."""
import argparse
import json
from pathlib import Path

from regulation_agent.app import register
from regulation_ingest.ingest import ingest


def read_catalog(catalog):
    directory = catalog.resolve().parent
    entries = json.loads(catalog.read_text(encoding="utf-8"))
    manifests = []
    for entry in entries:
        source = (directory / entry["source"]).resolve()
        if source.parent != directory:
            raise ValueError("Source must be in the catalog directory")
        options = {key: value for key, value in entry.items() if key not in {"source", "date_note"}}
        manifest = ingest(source, **options)
        document = manifest["document"]
        if not document["effective_date"] and document["revision_date"]:
            document["effective_date"] = document["revision_date"]
            document["date_note"] = "개정일을 앱의 검색 적용일로 사용"
        if entry.get("date_note"):
            manifest["document"]["date_note"] = entry["date_note"]
        manifests.append(manifest)

    return manifests


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("catalog", type=Path)
    args = parser.parse_args()
    for manifest in read_catalog(args.catalog):
        register(manifest)
        document = manifest["document"]
        print(json.dumps({
            "doc_id": document["doc_id"], "version_id": document["version_id"],
            "chunks": len(manifest["chunks"]), "warnings": manifest["warnings"],
        }, ensure_ascii=False))


if __name__ == "__main__":
    main()
