"""Bumps the patch component of VERSION by 0.1 (i.e. 1.2 -> 1.3, or 1.2.0 -> 1.2.1 style).
Adjust the increment logic to whatever scheme you actually want (semver patch, etc).
"""
from pathlib import Path

VERSION_FILE = Path(__file__).resolve().parent / "VERSION"

current = VERSION_FILE.read_text().strip() if VERSION_FILE.exists() else "0.1.0"
parts = current.split(".")
while len(parts) < 3:
    parts.append("0")

major, minor, patch = (int(p) for p in parts[:3])
patch += 1

new_version = f"{major}.{minor}.{patch}"
VERSION_FILE.write_text(new_version + "\n")
print(f"[version] {current} -> {new_version}")