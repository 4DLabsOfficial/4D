#!/usr/bin/env python3
"""Fail on Han characters in first-party source, not in locale catalogs."""
import re
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
EXTENSIONS = set(".py .kt .java .swift .ts .tsx .js .mjs .cjs .sh .xml .json .toml .c .h .html .css .gradle .kts .plist .yml .yaml .pbxproj .rs .cpp .hpp .cc .bat .ps1 .cmake .sql .xcconfig .xcscheme .properties .xcprivacy".split())
SOURCE_NAMES = {"Dockerfile", "Makefile", "CMakeLists.txt"}
LOCALIZATION_DATA = {
    "3dgs/services/backend/src/gsplat_service/public_phase_labels.zh-CN.json",
}
HAN = re.compile(r"[\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF\U00020000-\U000323AF]")


def main() -> int:
    names = subprocess.check_output(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=ROOT)
    failures = []
    checked = 0
    for name in sorted(set(names.decode().split("\0")) - LOCALIZATION_DATA):
        path = ROOT / name
        if not name or not path.is_file() or (path.suffix not in EXTENSIONS and path.name not in SOURCE_NAMES):
            continue
        lines = path.read_text(encoding="utf-8").splitlines()
        checked += 1
        failures.extend(f"{name}:{i}" for i, line in enumerate(lines, 1) if HAN.search(line))
    if failures:
        print("Chinese characters are not allowed in source. Use English or a dedicated locale catalog:")
        print("\n".join(failures))
        return 1
    print(f"English-source check passed ({checked} code files; locale catalogs excluded).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
