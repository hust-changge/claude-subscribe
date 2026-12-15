import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "claude-subscribe/scripts"))
import mac
import software as sw


class Response(io.BytesIO):
    def __init__(self, data, url="", content_type="application/octet-stream"):
        super().__init__(data)
        self.status = 200
        self.headers = {"Content-Length": str(len(data)), "Content-Type": content_type}
        self.url = url

    def geturl(self):
        return self.url


class SoftwareTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.downloads = self.root / "Downloads"
        self.downloads.mkdir()
        settings = patch.multiple(sw, APPLICATIONS=(self.root / "Applications",),
                                  DOWNLOADS=self.downloads, apple_silicon=lambda: True)
        settings.start()
        self.addCleanup(settings.stop)
        for name in ("request", "confirm"):
            mock = patch.object(sw, name)
            setattr(self, name, mock.start())
            self.addCleanup(mock.stop)

    def test_installed_app_does_not_prompt(self):
        binary = self.root / "Applications/RoxyBrowser.app/Contents/MacOS/RoxyBrowser"
        binary.parent.mkdir(parents=True)
        binary.touch()
        self.assertIsNone(sw.missing("RoxyBrowser"))
        self.confirm.assert_not_called()
        self.request.assert_not_called()

    def test_existing_installer_or_inspection(self):
        pkg = self.downloads / "RoxyBrowser_apple_1.0.pkg"
        pkg.write_bytes(b"x" * 512)
        with patch.object(sw, "valid_pkg", return_value=True):
            self.assertEqual(sw.missing("RoxyBrowser")["installer"], str(pkg))
        self.assertEqual(sw.missing("Cage", inspect_only=True)["stopped"], "not_installed")
        self.confirm.assert_not_called()
        self.request.assert_not_called()

    def test_decline_stops_before_network_and_ui(self):
        self.confirm.return_value = False
        with patch("mac.run") as run, patch("mac.shutil.which", return_value="orca"):
            result = mac.dispatch(SimpleNamespace(action="roxy-setup", inspect_only=False))
            self.assertEqual(result["stopped"], "declined")
            run.assert_not_called()
        self.confirm.assert_called_once()
        self.request.assert_not_called()

    def test_yes_downloads_official_package_and_preserves_broken_copy(self):
        filename = "RoxyBrowser_apple_4.1.5.pkg"
        stale = self.downloads / filename
        stale.write_bytes(b"bad")
        data = b"xar!" + bytes(512)
        self.confirm.return_value = True
        self.request.return_value = Response(data, "https://sgp1.vultrobjects.com/" + filename)
        with patch.object(sw, "valid_pkg", return_value=True):
            result = sw.missing("RoxyBrowser")
            self.assertEqual(result["stopped"], "downloaded")
            self.assertEqual(Path(result["installer"]).read_bytes(), data)
            self.assertEqual(stale.read_bytes(), b"bad")
            self.assertEqual(sw.missing("RoxyBrowser")["stopped"], "installer_found")
        self.request.assert_called_once_with("https://dl.roxybrowser.com/app-download/macOS-apple-latest")
        self.confirm.assert_called_once()

    def test_server_limit_and_bad_signature_leave_no_installer(self):
        self.confirm.return_value = True
        self.request.side_effect = [
            Response(b'{"code":101}', content_type="application/json"),
            Response(b"not a pkg", "https://sgp1.vultrobjects.com/RoxyBrowser_apple_4.1.5.pkg")]
        with patch.object(sw, "valid_pkg", return_value=False):
            for expected in ("下载次数", "签名"):
                result = sw.missing("RoxyBrowser")
                self.assertEqual(result["stopped"], "download_failed")
                self.assertIn(expected, result["reason"])
                self.assertEqual(list(self.downloads.iterdir()), [])

    def test_github_arch_and_checksum(self):
        self.confirm.return_value = True
        data = b"example dmg"
        for name, arm, filename in [("Cage", False, "Cage-1.0-macos-amd64.dmg"),
                                    ("Orca", True, "orca-macos-arm64.dmg")]:
            asset = {"name": filename, "size": len(data), "digest": "sha256:" + hashlib.sha256(data).hexdigest()}
            meta = json.dumps(dict(tag_name="v1.0", draft=False, prerelease=False, assets=[asset])).encode()
            self.request.side_effect = [Response(meta), Response(bytes(len(data))), Response(meta), Response(data)]
            with patch.object(sw, "apple_silicon", return_value=arm):
                self.assertEqual(sw.missing(name)["stopped"], "download_failed")
                self.assertFalse((self.downloads / filename).exists())
                self.assertEqual(sw.missing(name)["stopped"], "downloaded")
            self.assertEqual((self.downloads / filename).read_bytes(), data)
        self.assertEqual(len(list(self.downloads.iterdir())), 2)

    def test_redirect_outside_official_hosts_rejected(self):
        for url in ("http://github.com/pkg", "https://github.com.evil.invalid/pkg"):
            with self.assertRaises(RuntimeError):
                sw.OfficialRedirects().redirect_request(None, None, 302, "", {}, url)

    def test_ios_get_consent_does_not_download_to_mac(self):
        args = SimpleNamespace(action="ios-download", inspect_only=False)
        self.confirm.side_effect = [False, True]
        self.assertEqual(mac.dispatch(args), {"stopped": "declined"})
        self.assertEqual(mac.dispatch(args), {"allow_free_app_store_get": True})
        self.request.assert_not_called()

    def test_shadowrocket_consent_only_allows_redownload(self):
        args = SimpleNamespace(action="shadowrocket-redownload", inspect_only=True)
        self.assertEqual(mac.dispatch(args), {"stopped": "declined"})
        self.confirm.assert_not_called()
        args.inspect_only = False
        self.confirm.side_effect = [False, True]
        self.assertEqual(mac.dispatch(args), {"stopped": "declined"})
        self.assertEqual(mac.dispatch(args), {"allow_shadowrocket_redownload": True})
        self.assertIn("已购的 Shadowrocket", self.confirm.call_args.args[0])
        self.request.assert_not_called()
