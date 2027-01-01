"""Download AI4I 2020 from UCI and verify it against data/ai4i.manifest.json."""

from __future__ import annotations

import hashlib
import io
import json
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = json.loads((ROOT / "data" / "ai4i.manifest.json").read_text())
OUT = ROOT / "data" / "raw" / MANIFEST["csv_member"]


def main() -> int:
    if OUT.exists() and hashlib.sha256(OUT.read_bytes()).hexdigest() == MANIFEST["csv_sha256"]:
        print(f"{OUT} already present and verified")
        return 0
    with urllib.request.urlopen(MANIFEST["download_url"], timeout=60) as r:
        blob = r.read()
    if hashlib.sha256(blob).hexdigest() != MANIFEST["zip_sha256"]:
        print("zip SHA-256 mismatch; refusing to use the download", file=sys.stderr)
        return 1
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        csv = z.read(MANIFEST["csv_member"])
    if hashlib.sha256(csv).hexdigest() != MANIFEST["csv_sha256"]:
        print("CSV SHA-256 mismatch", file=sys.stderr)
        return 1
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_bytes(csv)
    print(f"wrote {OUT} ({len(csv)} bytes, sha256 verified). License: {MANIFEST['license']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
