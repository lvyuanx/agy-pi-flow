#!/usr/bin/env python3
"""Build a deterministic GitHub Release archive (.zip + .zip.sha256) for Agy Pi Flow."""

from __future__ import annotations

import hashlib
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from updater import EXECUTABLE_PLUGIN_FILES, MANAGED_PLUGIN_FILES, get_current_version  # noqa: E402


def build_release(out_dir: Path) -> dict[str, object]:
    version = get_current_version(ROOT)
    if version == "0.0.0":
        raise SystemExit("Invalid or missing version in plugin.json")

    for rel in MANAGED_PLUGIN_FILES:
        if not (ROOT / rel).is_file():
            raise SystemExit(f"Missing required release file: {rel}")

    out_dir.mkdir(parents=True, exist_ok=True)
    archive_name = f"agy-pi-flow-v{version}.zip"
    zip_path = out_dir / archive_name
    sha_path = out_dir / f"{archive_name}.sha256"
    prefix = f"agy-pi-flow-v{version}"

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for rel in MANAGED_PLUGIN_FILES:
            src = ROOT / rel
            data = src.read_bytes()
            zi = zipfile.ZipInfo(filename=f"{prefix}/{rel}", date_time=(2026, 1, 1, 0, 0, 0))
            mode = 0o755 if rel in EXECUTABLE_PLUGIN_FILES else 0o644
            zi.external_attr = (0o100000 | mode) << 16
            zi.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(zi, data)

    digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    sha_path.write_text(f"{digest}  {archive_name}\n", encoding="utf-8")

    return {
        "ok": True,
        "version": version,
        "files": len(MANAGED_PLUGIN_FILES),
        "archive": str(zip_path),
        "sha256_file": str(sha_path),
        "sha256": digest,
    }


def main() -> int:
    out_dir = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else (ROOT / "dist")
    summary = build_release(out_dir)
    sys.stdout.write(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
