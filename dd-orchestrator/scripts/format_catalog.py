#!/usr/bin/env python3
"""Rewrite catalog.json in its canonical, merge-friendly form.

Nodes are sorted by `key`, so two PRs that each add a skill insert at different
places instead of both appending at the end of the list. Run it after any edit:

    python3 format_catalog.py          # rewrite in place
    python3 format_catalog.py --check  # exit 1 if the file is not canonical
"""
import json
import os
import sys

CATALOG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "catalog.json")


def canonical(catalog):
    catalog["nodes"].sort(key=lambda n: n["key"])
    return json.dumps(catalog, indent=2, ensure_ascii=False) + "\n"


def main():
    with open(CATALOG) as f:
        text = f.read()
    want = canonical(json.loads(text))
    if text == want:
        return 0
    if "--check" in sys.argv:
        print("catalog.json is not canonical; run: python3 dd-orchestrator/scripts/format_catalog.py", file=sys.stderr)
        return 1
    with open(CATALOG, "w") as f:
        f.write(want)
    return 0


if __name__ == "__main__":
    sys.exit(main())
