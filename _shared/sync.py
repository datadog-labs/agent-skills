#!/usr/bin/env python3
"""Copy _shared/** into each consuming skill, or verify the copies match.

Shared files are vendored rather than fetched at run time because
ai-setup-cli's fetchAgentSkill builds every URL as
`<base>/<skill-name>/<file>` and rejects a skill name containing a slash
(ai-setup-cli src/lib/ProductConfig.ts:1261), so a top-level directory is
unreachable. Vendoring also keeps `pup setup` and a bare agent working
offline.

Sync never deletes a copy dropped from the manifest; remove those by hand.

Usage:
  sync.py                  # write the copies
  sync.py --check          # exit 1 if any copy differs from its source
  sync.py --root PATH      # repository root (default: parent of this file)
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BANNER = (
    "# GENERATED FROM _shared/{rel} - DO NOT EDIT HERE.\n"
    "# Edit the shared copy and run `python3 _shared/sync.py`.\n"
)


def _banner_for(rel: str) -> str:
    if rel.endswith((".py", ".sh")):
        return BANNER.format(rel=rel)
    if rel.endswith(".md"):
        return (
            f"<!-- GENERATED FROM _shared/{rel} - DO NOT EDIT HERE. "
            "Edit the shared copy and run `python3 _shared/sync.py`. -->\n\n"
        )
    return ""


def _rendered(shared: Path, rel: str) -> str:
    return _banner_for(rel) + (shared / rel).read_text(encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    parser.add_argument(
        "--root", type=Path, default=Path(__file__).resolve().parent.parent
    )
    args = parser.parse_args(argv)

    root: Path = args.root.resolve()
    shared = root / "_shared"
    manifest = json.loads((shared / "manifest.json").read_text(encoding="utf-8"))

    drift: list[str] = []
    for skill, files in sorted(manifest.items()):
        for rel in files:
            source_text = _rendered(shared, rel)
            target = root / skill / rel
            if args.check:
                actual = target.read_text(encoding="utf-8") if target.is_file() else None
                if actual != source_text:
                    drift.append(f"{skill}/{rel}")
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(source_text, encoding="utf-8")
            if rel.endswith(".sh"):
                target.chmod(0o755)

    if drift:
        print("Vendored copies differ from _shared/:", file=sys.stderr)
        for item in drift:
            print(f"  {item}", file=sys.stderr)
        print("\nRun `python3 _shared/sync.py` to regenerate.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
