"""Measure map response sizes with synthetic screens only. Requires the optional benchmark dependency."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from desktop_core.map_library import MapLibrary
from desktop_core.models import digest


def populate(library, pages):
    """Three programs. Every page has twelve structural fields and no business values."""
    for name in ("Orders.exe", "Stock.exe", "Notes.exe"):
        atlas = library.register(digest(["synthetic", name]), name, enabled=False)
        for index in range(pages):
            fields = [(("Button", "next", "下一页"), 1), (("Button", "return", "返回目录"), 1),
                      (("Button", f"open{index}", f"查看项目 {index+1}"), 1)]
            fields.extend((("Edit", f"input{n}", ""), 1) for n in range(9))
            atlas.update("Example", False, sorted(fields), ("pointer_observed", ("Button", "next", "下一页")))


def measure(encoder, pages):
    def size(items):
        byte_count = token_count = calls = 0
        for item in items:
            data = json.dumps(item, ensure_ascii=False, separators=(",", ":"))
            byte_count += len(data.encode("utf-8"))
            token_count += len(encoder.encode_ordinary(data))
            calls += 1
        return {"calls": calls, "bytes": byte_count, "tokens": token_count}

    with TemporaryDirectory(prefix="Delta-MapSize-") as folder:
        # The non-persistent list and explicit directory keep user maps out of this test.
        library = MapLibrary(folder, observe=False)
        try:
            populate(library, pages)
            index = library.list_page_maps()
            scopes = [{"app_id": a["app_id"], "map_id": a["map_id"]} for a in index["applications"]]
            scope = scopes[0]
            first = library.read_page_map(**scope)
            chosen = first["pages"][1]["page_id"]
            details = library.read_page_map(page_id=chosen, **scope)

            def catalog_entries(app):
                offset = 0
                while offset is not None:
                    result = library.read_page_map(**app, offset=offset)
                    yield result
                    offset = result["next_offset"]

            def all_details():
                for app in scopes:
                    for batch in catalog_entries(app):
                        yield batch
                        for row in batch["pages"]:
                            yield library.read_page_map(**app, page_id=row["page_id"])

            return {
                "format": "Compact UTF-8 JSON, tool results only, o200k_base",
                "synthetic": True, "apps": len(scopes), "pages_per_app": pages, "fields_per_page": 12,
                "app_list": size([index]),
                "first_page_batch": size([first]),
                "first_page_batch_with_review_labels": size([library.read_page_map(
                    **scope, include_labels=True, review=True)]),
                "one_page_detail": size([details]),
                "list_batch_detail": size([index, first, details]),
                "complete_index_one_app": size(catalog_entries(scope)),
                "list_all_indices_and_details": size([index, *all_details()]),
            }
        finally:
            library.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pages", type=int, default=224)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not 2 <= args.pages <= 1024:
        parser.error("Choose 2 to 1024 pages")
    import tiktoken
    result = measure(tiktoken.get_encoding("o200k_base"), args.pages)
    data = json.dumps(result, indent=2)
    if args.output:
        args.output.write_text(data + "\n", encoding="utf-8")
    print(data)


if __name__ == "__main__":
    main()
