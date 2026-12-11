"""Fetch the pinned dump978 decoder files, check their SHA-256, and build the uat_oracle test program.

    python verification/oracles/dump978/build.py      # prints the path of the built oracle

dump978 (https://github.com/mutability/dump978, Oliver Jowett, GPL-2.0-or-later) is used only as an
independent test oracle. Its files are fetched at test time into the cache directory and never committed or
shipped. A hash mismatch is an error, never a reason to skip.
"""
import hashlib
import os
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
COMMIT = "c7c4ad2f953692eadc5702aa8f059ea93fba2934"
FILES = {
    "uat_decode.c": "26625977060dd0b481e6e367bb98064ad0118d05f8602f5e15ccc529ab481973",
    "uat_decode.h": "848b019b1b093dc5da41b3626bb1803cf3f3560f42f4171c86e009ae222f291e",
    "uat.h": "580eb3d6884d563a849cb36f1d2337e4ea04b9b5808a7cce6354ab235d027596",
    "sample-data.txt.gz": "86248797f4334a134ccf4349dabf800a7054d698828b88838dc7950a99f9ae24",
    "LICENSE": "a45d0bb572ed792ed34627a72621834b3ba92aab6e2cc4e04301dee7a728d753",
}
CACHE = Path(os.environ.get("SB_ORACLE_CACHE", ROOT / "build" / "oracles")) / f"dump978-{COMMIT[:12]}"


def fetch():
    CACHE.mkdir(parents=True, exist_ok=True)
    for name, digest in FILES.items():
        path = CACHE / name
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            url = f"https://raw.githubusercontent.com/mutability/dump978/{COMMIT}/{name}"
            with urllib.request.urlopen(url, timeout=60) as response:
                data = response.read()
            got = hashlib.sha256(data).hexdigest()
            if got != digest:
                raise RuntimeError(f"{name}: SHA-256 {got} does not match the pinned {digest}")
            path.write_bytes(data)
    return CACHE


def build():
    src = fetch()
    out = src / ("uat_oracle.exe" if os.name == "nt" else "uat_oracle")
    stamp = src / "uat_oracle.c.sha256"
    adapter = HERE / "uat_oracle.c"
    digest = hashlib.sha256(adapter.read_bytes()).hexdigest()
    if out.is_file() and stamp.is_file() and stamp.read_text() == digest:
        return out
    cc = os.environ.get("CC") or shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")
    if not cc:
        raise RuntimeError("A C compiler is required to build the dump978 oracle")
    subprocess.run([cc, "-O1", "-std=gnu99", f"-I{src}", str(adapter), str(src / "uat_decode.c"), "-lm",
                    "-o", str(out)], check=True)
    stamp.write_text(digest)
    return out


if __name__ == "__main__":
    try:
        print(build())
    except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
        sys.exit(f"dump978 oracle: {error}")
