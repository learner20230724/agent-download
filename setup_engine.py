import subprocess

from common import PIN, ROOT, require_engine

if not (ROOT / ".engine").exists():
    subprocess.run(
        [
            "git",
            "clone",
            "--depth",
            "1",
            "--branch",
            "v2.8.1",
            "https://github.com/MoyerZhang-Claude/link-downloader.git",
            str(ROOT / ".engine"),
        ],
        check=True,
    )
require_engine()
print("Link Downloader 2.8.1", PIN)
