import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "claude-subscribe/scripts"))
import mac
import cage


def row(number, button=131):
    return (f" 117 row\n 120 cell ABC- {number}\n 130 cell 打开窗口\n"
            f" {button} button 打开窗口\n 132 button 购买\n")


class DesktopTests(unittest.TestCase):
    def setUp(self):
        self.manager = {"app": {"bundleId": mac.MANAGER}, "id": 12}
        self.workspace = "11 link [窗口管理](https://app.roxybrowser.com/browser?view=main)\n"
        self.proxy = "14 link [代理 IP 特惠](https://app.roxybrowser.com/resource/agent?source=nav)\n"

    def screen(self, tree):
        return {"snapshot": {"app": self.manager["app"], "window": self.manager, "treeText": tree}}

    @patch("mac.computer")
    def test_first_launch_requires_no_profile_or_login(self, computer):
        computer.side_effect = [{"windows": []}, {"delivery": "background"}, {},
                                {"windows": [self.manager]}, self.screen("4 button 创建账号\n")]
        with patch.object(mac, "PROFILE", Path("/dev/null")):
            result = mac.roxy_setup("roxy-setup", None)
        self.assertIsNone(result["profile"])
        self.assertEqual(result["manager_page"], "login_or_register")
        self.assertIn("--window-title", computer.call_args_list[2].args)
        self.assertNotIn("全部窗口", computer.call_args_list[2].args)

    @patch("mac.computer")
    def test_sign_in_overlay_does_not_open_proxy_store(self, computer):
        computer.side_effect = [{"windows": [self.manager]}, {"windows": [self.manager]},
                                self.screen(self.workspace + self.proxy + "21 button 登录/注册")]
        result = mac.roxy_setup("roxy-ip", "ABC-1")
        self.assertEqual(result["manager_page"], "login_or_register")
        self.assertNotIn("navigation_requested", result)
        self.assertFalse(any(c.args[0] == "click" for c in computer.call_args_list))

    @patch("mac.computer")
    def test_proxy_navigation_only(self, computer):
        tree = self.workspace + self.proxy + "15 button 购买\n16 button 立即支付\n17 button 自动续费"
        inventory = self.workspace + "91 列标题 出口 IP\n92 列标题 到期时间\n93 列标题 已关联窗口"
        computer.side_effect = [{"windows": [self.manager]}, {"windows": [self.manager]},
                                self.screen(tree), {}, {}, self.screen(inventory)]
        result = mac.roxy_setup("roxy-ip", "ABC-1")
        self.assertTrue(result["proxy_inventory_visible"])
        clicks = [c.args for c in computer.call_args_list if c.args[0] == "click"]
        self.assertEqual(clicks, [("click", "--app", mac.MANAGER, "--window-id", "12",
                                   "--element-index", "14")])

    @patch("mac.computer")
    def test_proxy_click_that_does_not_navigate(self, computer):
        screen = self.screen(self.workspace + self.proxy + row(3))
        computer.side_effect = [{"windows": [self.manager]}, {"windows": [self.manager]},
                                screen, {}, RuntimeError("wait_timeout"), screen]
        with self.assertRaisesRegex(RuntimeError, "proxy_navigation_unconfirmed"):
            mac.roxy_setup("roxy-ip", "ABC-3")
        self.assertEqual(sum(c.args[0] == "click" for c in computer.call_args_list), 1)

    @patch("mac.computer")
    def test_ambiguous_or_untrusted_proxy_link(self, computer):
        for link in (self.proxy * 2, self.proxy.replace("roxybrowser.com", "roxybrowser.com.invalid"),
                     self.proxy.replace("/resource/agent", "/resource/agent/payment")):
            computer.side_effect = [{"windows": [self.manager]}, {"windows": [self.manager]},
                                    self.screen(self.workspace + link)]
            with self.assertRaisesRegex(RuntimeError, "inspect_proxy_navigation"):
                mac.roxy_setup("roxy-ip", "ABC-1")
        self.assertFalse(any(c.args[0] == "click" for c in computer.call_args_list))

    def test_exact_profile(self):
        state = {"treeText": row(30, 30) + row(3) + row(2, 159)}
        self.assertEqual(mac.profile_button(state, "ABC-3"), "131")
        for profile in ("ABC-1", "ABC-33"):
            with self.assertRaises(RuntimeError):
                mac.profile_button(state, profile)
        state["disabledElementIndexes"] = [131]
        self.assertIsNone(mac.profile_button(state, "ABC-3"))
        state["treeText"] += row(3)
        with self.assertRaises(RuntimeError):
            mac.profile_button(state, "ABC-3")

    @patch("mac.computer")
    def test_one_launch_click_only(self, computer):
        computer.side_effect = [{"windows": [self.manager]}, {"windows": [self.manager]},
                                {"windows": []}, self.screen(self.workspace + row(3)), {}]
        self.assertTrue(mac.roxy("ABC-3")["open_requested"])
        computer.assert_called_with("click", "--app", mac.MANAGER, "--window-id", "12",
                                    "--element-index", "131")

    @patch("mac.computer")
    def test_session_expired_before_open(self, computer):
        computer.side_effect = [{"windows": [self.manager]}, {"windows": [self.manager]},
                                {"windows": []}, self.screen(self.workspace + row(3) + "26 button 登录")]
        with self.assertRaisesRegex(RuntimeError, "verify_roxy_workspace"):
            mac.roxy("ABC-3")
        self.assertFalse(any(c.args[0] == "click" for c in computer.call_args_list))

    @patch("mac.computer")
    def test_wrong_browser_or_focused_element(self, computer):
        computer.return_value = {"windows": [{"app": {"bundleId": "com.google.Chrome"}, "id": 1}]}
        with self.assertRaises(RuntimeError):
            mac.open_page("1", "mail")
        self.assertEqual(computer.call_count, 1)
        state = {"window": {"id": 1, "title": "新标签页"}, "focusedElementId": "5",
                 "app": {"bundleId": mac.BROWSER}, "treeText": "5 text field 密码"}
        computer.side_effect = [{"windows": [{"app": state["app"], "id": 1}]},
                                {}, {"snapshot": state}, {"snapshot": state}]
        with self.assertRaises(RuntimeError):
            mac.open_page("1", "login")
        self.assertFalse(any(c.args[0] in ("set-value", "press-key") for c in computer.call_args_list))

    @patch("mac.computer")
    def test_tab_scope(self, computer):
        win = {"id": 8, "title": "New Tab", "app": {"bundleId": mac.BROWSER}}
        state = {"window": win, "app": win["app"], "focusedElementId": 7,
                 "treeText": "7 text field Address and search bar"}
        filled = dict(state, treeText=state["treeText"] + ", Value: " + mac.PAGES["billing"]
                      + ", Placeholder: Search or type a URL")
        computer.side_effect = [{"windows": [win]}, {}, {"snapshot": state}, {}, {"snapshot": filled}, {}]
        mac.open_page("8", "billing")
        writes = [c.args for c in computer.call_args_list if c.args[0] == "set-value"]
        self.assertEqual(len(writes), 1)
        self.assertEqual(writes[0][-1], "https://claude.ai/settings/billing")
        self.assertEqual(computer.call_args.args[-1], "Return")

    @patch("mac.computer")
    def test_changed_destination(self, computer):
        win = {"id": 8, "title": "新标签页", "app": {"bundleId": mac.BROWSER}}
        state = {"window": win, "app": win["app"], "focusedElementId": 7,
                 "treeText": "7 text field 地址栏和搜索栏"}
        filled = dict(state, treeText=state["treeText"] + ", Value: " + mac.PAGES["login"]
                      + "?next=other, Placeholder: Search")
        computer.side_effect = [{"windows": [win]}, {}, {"snapshot": state}, {}, {"snapshot": filled}]
        with self.assertRaisesRegex(RuntimeError, "check_address_bar"):
            mac.open_page("8", "login")
        self.assertFalse(any(c.args[0] == "press-key" for c in computer.call_args_list))

    @patch("mac.computer")
    def test_mirror_reuse(self, computer):
        win = {"app": {"bundleId": mac.MIRROR}, "id": 9}
        for text, locked in (("No elements match 已锁定", False), ("3 text iPhone镜像已锁定", True)):
            screen = {"window": win, "app": win["app"], "treeText": text}
            computer.side_effect = [{"windows": [win]}, {"windows": [win]}, {"snapshot": screen}]
            result = mac.run(SimpleNamespace(action="iphone"))
            self.assertEqual(result["mirror_windows"], [9])
            self.assertEqual(result.get("stopped"), "mirror_locked" if locked else None)
            self.assertEqual(bool(result.get("verify_phone_screen")), not locked)
        self.assertTrue(all(c.args[0] in ("list-windows", "get-app-state") for c in computer.call_args_list))


class CageTests(unittest.TestCase):
    def test_no_pro(self):
        with patch("cage.open_claude") as enter, self.assertRaises(RuntimeError):
            mac.run(SimpleNamespace(action="cage", pro_verified=False))
        enter.assert_not_called()

    @patch("cage._agent")
    def test_paused_chain(self, agent):
        capabilities = {"operations": [{"name": n, "mutates": n in ("browser.new", "browser.activate")}
                                       for n in ("status", "proxy.status", "browser.tabs",
                                                 "browser.new", "browser.activate")]}
        agent.side_effect = [capabilities, {"ready": True, "vm_running": True, "network_open": True,
                                            "network_paused": True},
                             {"state": "ready", "network_open": True, "route_hops": [{}, {}]}]
        with self.assertRaises(RuntimeError):
            cage.open_claude()
        self.assertEqual(agent.call_count, 3)

    @patch("cage._inspect", return_value={"ready": True})
    @patch("cage._agent")
    def test_only_normal_claude_tab(self, agent, _):
        tabs = [{"id": str(i), "incognito": False, "url": u} for i, u in enumerate(
                ["https://claude.ai.example.org/", "https://claude.ai/chat/old",
                 "https://claude.ai/new"])]
        agent.return_value = {"tabs": tabs, "active": "2"}
        self.assertEqual(cage.open_claude()["action"], "already_active")
        agent.assert_called_once_with("browser.tabs")
        self.assertEqual(cage._tabs()[2], ["2"])
        tabs[2]["url"] = "https://claude.ai/login?token=x"
        with self.assertRaises(RuntimeError):
            cage.open_claude()
        self.assertTrue(all(c.args[0] == "browser.tabs" for c in agent.call_args_list))

    @patch("cage.time.sleep")
    @patch("cage._inspect", return_value={"ready": True})
    @patch("cage._agent", return_value={"tabs": [], "active": ""})
    def test_timeout_never_creates_twice(self, agent, *_):
        with self.assertRaises(RuntimeError):
            cage.open_claude()
        self.assertEqual(sum(c.args[0] == "browser.new" for c in agent.call_args_list), 1)
