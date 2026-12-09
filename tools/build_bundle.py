#!/usr/bin/env python3
"""Package the desktop plugin as a downloadable zip.

    python tools/build_bundle.py [--out platform/dist/dsh-peer-link.zip]

The zip contains the bundle directory itself (`dsh-peer-link/`), so a user can
unzip it anywhere and install it as a local bundle.
"""

from __future__ import annotations

import argparse
import os
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUNDLE = os.path.join(ROOT, "dsh-peer-link")
SKIP_DIRS = {"node_modules", ".git"}
SKIP_FILES = {".DS_Store"}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=os.path.join(ROOT, "platform", "dist", "dsh-peer-link.zip"))
    args = parser.parse_args()

    if not os.path.isdir(BUNDLE):
        print(f"bundle directory missing: {BUNDLE}", file=sys.stderr)
        return 1

    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    count = 0
    with zipfile.ZipFile(args.out, "w", zipfile.ZIP_DEFLATED) as archive:
        for base, dirs, files in os.walk(BUNDLE):
            dirs[:] = [name for name in dirs if name not in SKIP_DIRS]
            for name in files:
                if name in SKIP_FILES:
                    continue
                full = os.path.join(base, name)
                relative = os.path.relpath(full, ROOT).replace(os.sep, "/")
                archive.write(full, relative)
                count += 1
    size = os.path.getsize(args.out)
    print(f"wrote {args.out} ({count} files, {size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
