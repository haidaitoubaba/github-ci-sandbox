"""Run the exact sandbox RC launchers on standard macOS and Windows runners."""

import hashlib
import io
import json
import os
import platform
import stat
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from urllib.request import Request, urlopen
from zipfile import ZipFile

REPO = "haidaitoubaba/github-ci-sandbox"
ARTIFACT = 15330852600
ARTIFACT_SHA = "ab053bee74c0a757536f41d5b862fd3681961673e67e4993779e586e18035008"
COMMIT = "ac29a1fef85139a816ea7a18fc5b94b5294c471e"
LABEL = "v0.0.1-rc1"
MAC_FILE = f"demo-{LABEL}-mac.tar.gz"
WINDOWS_FILE = f"demo-{LABEL}-windows.zip"
PACKAGES = {
    MAC_FILE: "1bd79185d82cf52dca02be52fadc267b4f3e7a16faf18ca260eab183c9485f63",
    WINDOWS_FILE: "96885e2377e396c973ef6a2888ecc7f7705e948da9add2c619a1a79a21296a3f",
}


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def download_package(name):
    request = Request(f"https://api.github.com/repos/{REPO}/actions/artifacts/{ARTIFACT}/zip")
    # Authentication applies only to the GitHub API request and is dropped on redirect.
    token = os.environ.pop("ARTIFACT_TOKEN")
    request.add_unredirected_header("Authorization", f"Bearer {token}")
    request.add_header("Accept", "application/vnd.github+json")
    with urlopen(request, timeout=30) as response:
        archive = response.read(1024 * 1024)
    require(digest(archive) == ARTIFACT_SHA, "GitHub artifact SHA-256 mismatch")
    with ZipFile(io.BytesIO(archive)) as provider:
        package = provider.read(name)
    require(digest(package) == PACKAGES[name], f"Approved package SHA-256 mismatch: {name}")
    return package


def unpack_macos(data, target):
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        entries = archive.getmembers()
        require(len(entries) == 3 and {entry.name for entry in entries} ==
                {"BUILD_INFO.json", "demo.py", "run.command"}, "Unexpected macOS package inventory")
        for entry in entries:
            require(entry.isfile(), f"Non-file in the macOS package: {entry.name}")
            path = target / entry.name
            with archive.extractfile(entry) as file:
                path.write_bytes(file.read())
            path.chmod(entry.mode & 0o777)
    return [str(target / "run.command")]


def unpack_windows(data, target):
    with ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        require(len(entries) == 3 and {entry.filename for entry in entries} ==
                {"BUILD_INFO.json", "demo.py", "run.bat"}, "Unexpected Windows package inventory")
        for entry in entries:
            require(not stat.S_ISLNK(entry.external_attr >> 16),
                    f"Symbolic link in the Windows package: {entry.filename}")
            (target / entry.filename).write_bytes(archive.read(entry))
    return ["cmd.exe", "/d", "/c", "run.bat"]


def main():
    host = platform.system()
    platforms = {"Darwin": (MAC_FILE, unpack_macos), "Windows": (WINDOWS_FILE, unpack_windows)}
    require(host in platforms, f"Unexpected native runner: {host}")
    name, unpack = platforms[host]
    with tempfile.TemporaryDirectory(prefix="RC package smoke ") as directory:
        target = Path(directory).resolve()
        launcher = unpack(download_package(name), target)
        info = json.loads((target / "BUILD_INFO.json").read_text(encoding="utf-8"))
        require(info == {"commit": COMMIT, "label": LABEL}, "Embedded RC provenance mismatch")
        subprocess.run(launcher, cwd=target, check=True, timeout=20)
        subprocess.run([
            sys.executable, "-c",
            "from demo import total; assert total([2, -1, 4]) == 5",
        ], cwd=target, check=True, timeout=20)
    print(f"{host} {platform.machine()}: {name} launcher and calculation passed.")


if __name__ == "__main__":
    main()
