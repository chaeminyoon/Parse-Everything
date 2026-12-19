"""Compare local real_corpus JSONL against the paired Korean public PDF baseline."""

import argparse
import csv
import json
from pathlib import Path


def compare(path):
    with (
        Path(__file__)
        .with_name("results")
        .joinpath("mof_accuracy.csv")
        .open(encoding="utf8") as stream
    ):
        expected = {r["sha256"]: r for r in csv.DictReader(stream)}
    errors = []
    with path.open(encoding="utf8") as stream:
        for line in stream:
            row = json.loads(line)
            ref = expected.pop(row["sha256"], None)
            if ref is None:
                errors.append(f"Unknown or duplicate PDF {row['id']}")
                continue
            for field, key in [
                ("pages", "pages"),
                ("tables", "tables"),
                ("output_hash", "output_sha256"),
                ("decision", "decision"),
            ]:
                if str(row.get(field)) != ref[key]:
                    errors.append(f"{ref['id']} {field} changed")
            for field in ("coverage", "score"):
                if row.get(field, -1) < float(ref[field]):
                    errors.append(f"{ref['id']} {field} decreased")
    return errors + [f"Missing {r['id']}" for r in expected.values()]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", type=Path)
    errors = compare(parser.parse_args().results)
    if errors:
        raise SystemExit("\n".join(errors))
    print("All Korean public PDF regression checks passed.")
