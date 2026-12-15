"""Ask before downloading a missing macOS application. Never launch an installer."""

import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tempfile
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


APPLICATIONS = (Path("/Applications"), Path.home() / "Applications")
DOWNLOADS = Path.home() / "Downloads"
MIRROR_PATH = Path("/System/Applications/iPhone Mirroring.app")
REPOS = {"Cage": "Lee-xeo/Claude-Cage", "Orca": "stablyai/orca"}
SOURCES = {"RoxyBrowser": "https://roxybrowser.com/download",
           **{name: "https://github.com/" + repo + "/releases/latest" for name, repo in REPOS.items()}}

DIALOG = Path(__file__).with_name("confirm.applescript")


def confirm(message):
    result = subprocess.run(["/usr/bin/osascript", str(DIALOG), message],
                            capture_output=True, timeout=195)
    if result.returncode != 0:
        raise RuntimeError("无法显示下载对话框，未下载")
    return result.stdout.strip() == b"yes"


def installed(name):
    for root in APPLICATIONS:
        app = root / (name + ".app")
        if (app / "Contents/MacOS" / name).is_file():
            return app
    return None


def apple_silicon():
    if platform.machine() == "arm64":
        return True
    # Python may be running under Rosetta on an Apple Silicon Mac.
    return subprocess.run(["/usr/sbin/sysctl", "-n", "hw.optional.arm64"],
                          capture_output=True).stdout.strip() == b"1"


class OfficialRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlsplit(newurl)
        if target.scheme != "https" or target.netloc not in (
                "github.com", "release-assets.githubusercontent.com",
                "dl.roxybrowser.com", "sgp1.vultrobjects.com"):
            raise RuntimeError("下载地址发生变化，已停止")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def request(url):
    req = Request(url, headers={"User-Agent": "claude-subscribe/1"})
    client = build_opener(OfficialRedirects())
    try:
        return client.open(req, timeout=45)
    except HTTPError:
        raise
    except (URLError, ConnectionError, TimeoutError):
        # Retry a dropped connection once, not a server rejection or a partial file.
        return client.open(req, timeout=45)


def release(name, chip):
    if name == "RoxyBrowser":
        return f"https://dl.roxybrowser.com/app-download/macOS-{chip}-latest", None, None
    repo = REPOS[name]
    with request(f"https://api.github.com/repos/{repo}/releases/latest") as response:
        data = json.load(response)
    tag = data["tag_name"]
    if data["draft"] or data["prerelease"] or not re.fullmatch(r"v?\d+(?:\.\d+)+", tag):
        raise RuntimeError("无法确认稳定版本")
    filename = (f"Cage-{tag.lstrip('v')}-macos-{chip}.dmg" if name == "Cage"
                else f"orca-macos-{chip}.dmg")
    asset, = [a for a in data["assets"] if a["name"] == filename]
    digest = asset["digest"]
    if not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise RuntimeError("官方安装包缺少 SHA-256 校验值")
    return f"https://github.com/{repo}/releases/download/{tag}/{filename}", asset["size"], digest[7:]


def valid_pkg(path):
    check = subprocess.run(["/usr/sbin/pkgutil", "--check-signature", str(path)],
                           capture_output=True, timeout=60)
    return check.returncode == 0 and b"(GLM223L5MF)" in check.stdout


def usable_file(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size < 512:
        return False
    if path.suffix == ".pkg":
        return valid_pkg(path)
    return subprocess.run(["/usr/bin/hdiutil", "verify", "-quiet", str(path)],
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=90).returncode == 0


def download(name, chip):
    url, size, digest = release(name, chip)
    DOWNLOADS.mkdir(exist_ok=True)
    with request(url) as response:
        if name == "RoxyBrowser" and "application/json" in response.headers.get("Content-Type", ""):
            payload = json.loads(response.read(4096))
            if isinstance(payload, dict) and payload.get("code") == 101:
                raise RuntimeError("RoxyBrowser 限制了下载次数，请稍后再试")
            raise RuntimeError("RoxyBrowser 未返回安装包")
        filename = Path(urlsplit(response.geturl() if name == "RoxyBrowser" else url).path).name
        if name == "RoxyBrowser" and not re.fullmatch(rf"RoxyBrowser_{chip}_\d+(\.\d+)+\.pkg", filename):
            raise RuntimeError("RoxyBrowser 安装包型号不匹配")
        if response.status != 200:
            raise RuntimeError("下载响应不完整")
        expected = size or int(response.headers.get("Content-Length", 0))
        sha = hashlib.sha256()
        with tempfile.NamedTemporaryFile(dir=DOWNLOADS, prefix=".claude-", suffix=Path(filename).suffix) as tmp:
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                tmp.write(chunk)
                sha.update(chunk)
                if tmp.tell() > 1024**3:
                    raise RuntimeError("安装包大小异常")
            tmp.flush()
            if not tmp.tell() or (expected and tmp.tell() != expected):
                raise RuntimeError("下载不完整")
            if digest and sha.hexdigest() != digest:
                raise RuntimeError("安装包 SHA-256 校验失败")
            if name == "RoxyBrowser" and not valid_pkg(tmp.name):
                raise RuntimeError("RoxyBrowser 安装包签名不匹配")
            # Keep broken or older files intact. Never publish the partial download.
            for n in range(100):
                target = DOWNLOADS / filename
                if n:
                    target = target.with_name(f"{target.stem} ({n}){target.suffix}")
                try:
                    os.link(tmp.name, target)
                    break
                except FileExistsError:
                    continue
            else:
                raise RuntimeError("下载目录中已有过多同名文件")
    return target


def missing(name, inspect_only=False):
    """Return a stop reason until the app is installed, or None when ready."""
    if installed(name):
        return None
    arm = apple_silicon()
    chip = {"RoxyBrowser": "apple" if arm else "intel", "Cage": "arm64" if arm else "amd64",
            "Orca": "arm64" if arm else "x64"}[name]
    pattern = {"RoxyBrowser": f"RoxyBrowser_{chip}_*.pkg", "Cage": f"Cage-*-macos-{chip}.dmg",
               "Orca": f"orca-macos-{chip}.dmg"}[name]
    result = {"software": name, "source": SOURCES[name], "stopped": "not_installed"}
    candidates = list(DOWNLOADS.glob(pattern))
    candidates.extend(DOWNLOADS.glob(pattern[:-4] + " (*)" + pattern[-4:]))
    for package in sorted(set(candidates), key=lambda p: p.lstat().st_mtime, reverse=True):
        if usable_file(package):
            return dict(result, stopped="installer_found", installer=str(package))
    if inspect_only:
        return result
    if not confirm(f"未安装 {name}。是否下载适合这台 Mac 的安装包？\n\n{SOURCES[name]}\n"
                   "保存到「下载」文件夹，不会自动安装。"):
        return dict(result, stopped="declined")
    try:
        package = download(name, chip)
    except (OSError, HTTPException, ValueError, KeyError, TypeError, RuntimeError, subprocess.TimeoutExpired) as exc:
        reason = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
        return dict(result, stopped="download_failed", reason=reason)
    return dict(result, stopped="downloaded", installer=str(package))


def orca_cli():
    if os.environ.get("ORCA_CLI_COMMAND"):
        return os.environ["ORCA_CLI_COMMAND"]
    if shutil.which("orca"):
        return "orca"
    app = installed("Orca")
    return str(app / "Contents/Resources/bin/orca") if app else "orca"
