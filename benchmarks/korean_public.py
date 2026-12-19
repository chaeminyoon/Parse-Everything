"""Build a held-out Korean page manifest from pinned public PDFs. No source text is saved."""

import argparse
import hashlib
import json
import re
from contextlib import ExitStack
from pathlib import Path

import fitz

REVISION = "097804d1b96d8640fbdc15671b8084aa337dc894"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def pages(root, count=500):
    with ExitStack() as stack:
        docs = {}
        hashes = {}
        for path in sorted(root.glob("*.pdf")):
            if path.name.startswith("web"):
                continue
            hashes[path.name] = digest(path.read_bytes())
            docs[path.name] = stack.enter_context(fitz.open(path))
        if len(docs) != 27:
            raise ValueError("Expected the 27 non-web PDFs in kordoc-ocr-bench")
        queues = {
            name: iter(
                sorted(range(len(doc)), key=lambda i: digest(f"{name}/{i}".encode()))
            )
            for name, doc in docs.items()
        }
        seen = set()
        selected = []
        while len(selected) < count:
            before = len(selected)
            for name, doc in docs.items():
                for i in queues[name]:
                    page = doc[i]
                    text = "".join(page.get_text().split())
                    if (
                        len(re.findall("[가-힣]", text)) < 25
                        or digest(text.encode()) in seen
                    ):
                        continue
                    if len(page.get_drawings()) < 3:
                        continue
                    tables = page.find_tables(strategy="lines_strict").tables
                    if not tables:
                        continue
                    table = max(tables, key=lambda t: t.row_count * t.col_count)
                    if (
                        min(table.row_count, table.col_count) < 3
                        or table.row_count * table.col_count > 1000
                    ):
                        continue
                    values = [
                        v for row in table.extract() for v in row if v and v.strip()
                    ]
                    numbers = sum(
                        bool(re.fullmatch(r"[-+△(]?[0-9][0-9,.]*[%)]?", v.strip()))
                        for v in values
                    )
                    if numbers < 4 or not any(re.search("[가-힣]", v) for v in values):
                        continue
                    seen.add(digest(text.encode()))
                    selected.append(
                        [
                            name,
                            i + 1,
                            table.row_count,
                            table.col_count,
                            len(values),
                            numbers,
                        ]
                    )
                    break
                if len(selected) == count:
                    break
            if len(selected) == before:
                raise ValueError(f"Only {len(selected)} eligible pages")
    return {
        "revision": REVISION,
        "sha256": hashes,
        "columns": ["file", "page", "rows", "columns", "nonempty", "numeric"],
        "pages": selected,
    }


def validate(root, manifest):
    """Check source integrity, distinct text and nonblank grayscale rendering."""
    warnings = []
    seen = set()
    with ExitStack() as stack:
        docs = {}
        fitz.TOOLS.mupdf_warnings()
        for name, number, *_ in manifest["pages"]:
            if name not in docs:
                path = root / name
                if digest(path.read_bytes()) != manifest["sha256"][name]:
                    raise ValueError(f"Source mismatch: {name}")
                docs[name] = stack.enter_context(fitz.open(path))
            page = docs[name][number - 1]
            key = digest("".join(page.get_text().split()).encode())
            if (
                key in seen
                or min(page.get_pixmap(colorspace=fitz.csGRAY, alpha=False).samples)
                >= 180
            ):
                raise ValueError((name, number))
            seen.add(key)
            if fitz.TOOLS.mupdf_warnings():
                warnings.append([name, number])
    return warnings


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("root", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("--manifest", type=Path, help="Reuse a previously selected set")
    args = cli.parse_args()
    data = json.loads(args.manifest.read_text()) if args.manifest else pages(args.root)
    data["render_warnings"] = validate(args.root, data)
    args.output.write_text(json.dumps(data, ensure_ascii=False) + "\n")
