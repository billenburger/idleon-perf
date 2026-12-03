"""Print the release notes for a tag: its CHANGELOG.md entry plus how to check the download.

    python .github/release_notes.py v0.12.0

Used by .github/workflows/release.yml. Fails if CHANGELOG.md has no entry for the version, so a
release can't go out without one.
"""
import os
import re
import sys
from pathlib import Path

tag = sys.argv[1]
version = tag.removeprefix("v")
changelog = (Path(__file__).parent.parent / "CHANGELOG.md").read_text(encoding="utf-8")
m = re.search(rf"^## {re.escape(version)}\b[^\n]*\n(.*?)(?=^## |\Z)", changelog, re.M | re.S)
if not m or not m.group(1).strip():
    sys.exit(f"CHANGELOG.md has no entry for {version}")

repo = os.environ.get("GITHUB_REPOSITORY", "OWNER/idleon-perf")
zip_name = f"idleon-perf-{version}.zip"
print(f"""{m.group(1).strip()}

## Download

Download **{zip_name}** below, unzip it anywhere and double-click `idleon-perf.bat`.
You need [Python 3.10 or newer](https://www.python.org/downloads/); the README has the details.

## Checking the download (optional)

This zip was built and uploaded by GitHub Actions from the `{tag}` tag, not on anyone's PC.
To check that the file you have is that one, run this in PowerShell in the folder with the zip:

```powershell
(Get-FileHash .\\{zip_name}).Hash
```

It should match the line for `{zip_name}` in `SHA256SUMS.txt`. With the
[GitHub CLI](https://cli.github.com/) you can also check the signed build record:

```powershell
gh attestation verify .\\{zip_name} --repo {repo}
```
""")
