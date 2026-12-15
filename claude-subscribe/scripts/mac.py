"""Local Mac actions for the skill. Never send credentials through this CLI."""

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import software

ORCA = software.orca_cli()
MANAGER = "com.roxybrowser.app"
BROWSER = "org.RoxyChrome.RoxyChrome"
MIRROR = "com.apple.ScreenContinuity"
ROXY_PATH = str(software.installed("RoxyBrowser") or "/Applications/RoxyBrowser.app")
PROFILE = Path.home() / ".config/claude-subscribe/profile"
PAGES = {"mail": "https://mail.proton.me/", "login": "https://claude.ai/login",
         "billing": "https://claude.ai/settings/billing"}


def computer(action, *args):
    cmd = [ORCA, "computer", action, *args, "--environment", "local", "--json"]
    if action in ("get-app-state", "click", "hotkey", "press-key", "set-value"):
        cmd.append("--no-screenshot")
    raw = subprocess.run(cmd, capture_output=True, timeout=30, stdin=subprocess.DEVNULL)
    reply = json.loads(raw.stdout)
    if not reply.get("ok"):
        code = reply.get("error", {}).get("code", "")
        if action == "list-windows" and code == "app_not_found":
            return {"windows": []}
        raise RuntimeError(code if re.fullmatch("[a-z_]+", code) else "computer_error")
    return reply["result"]


def windows(app):
    return [w for w in computer("list-windows", "--app", app)["windows"]
            if w["app"]["bundleId"] == app and w.get("id") not in (None, "none")]


def snapshot(app, wid, *filters):
    state = computer("get-app-state", "--app", app, "--window-id", str(wid), *filters)["snapshot"]
    if state["app"]["bundleId"] != app or str(state["window"]["id"]) != str(wid):
        raise RuntimeError("window_changed")
    return state


def profile_id(override, *, required=True):
    name = override or (PROFILE.read_text().strip() if PROFILE.is_file() else "")
    if not name and not required:
        return None
    if not re.fullmatch(r"[A-Za-z]{1,12}-[0-9]{1,10}", name):
        raise RuntimeError("profile_required")
    return name


def manager_page(state):
    tree = state["treeText"]
    if re.search(r"(?mi)^\s*\d+ (?:button|link|heading|text) \[?(?:创建账号|登录/注册|登录|注册|Sign in|Sign up|Log in|Create account)(?:\]|$)", tree):
        return "login_or_register"
    if re.search(r"(?m)^\s*\d+ link \[窗口管理\]\(https://app\.roxybrowser\.com/browser[/?#)]", tree):
        return "workspace"
    return "inspect_ui"


def proxy_link(state):
    # The sidebar link only navigates. Never match order, purchase or renewal controls.
    links = re.findall(r"(?m)^[ \t]*(\d+) link \[代理 IP(?: 特惠)?\]"
                       r"\(https://app\.roxybrowser\.com/resource/agent(?:[?#][^\s)]*)?\)[ \t]*$",
                       state["treeText"])
    if len(links) == 1 and int(links[0]) not in state.get("disabledElementIndexes", []):
        return links[0]
    return None


def proxy_inventory(state):
    return all("列标题 " + label in state["treeText"]
               for label in ("出口 IP", "到期时间", "已关联窗口"))


def profile_button(state, profile):
    # An AX index is safe only in the matching row of this fresh snapshot.
    if state.get("truncation", {}).get("truncated"):
        raise RuntimeError("filter_profile_first")
    rows = re.split(r"(?m)^[ \t]*\d+ row\b", state["treeText"])[1:]
    targets = [r for r in rows if profile in
               [s.replace(" ", "") for s in re.findall(
                   r"(?m)^[ \t]*\d+ cell ([A-Za-z]+- *\d+)[ \t]*$", r)]]
    if len(targets) != 1:
        raise RuntimeError("profile_not_unique_or_missing")
    buttons = re.findall(r"(?m)^[ \t]*(\d+) button (?:打开窗口|Open Window)[ \t]*$", targets[0])
    if len(buttons) != 1 or int(buttons[0]) in state.get("disabledElementIndexes", []):
        return None
    return buttons[0]


def start(app, path):
    delivery = "already_running"
    if not windows(app):
        delivery = computer("launch-app", path).get("delivery", "unknown")
        # Both the sign-in screen and the workspace have a window, only one has a profile list.
        title = "Roxy" if app == MANAGER else "iPhone"
        computer("wait", "--app", app, "--window-title", title, "--timeout", "12000")
    return delivery


def roxy_setup(action, override):
    profile = profile_id(override, required=False)
    result = {"profile": profile}
    if action != "check":
        result["delivery"] = start(MANAGER, ROXY_PATH)
    managers = windows(MANAGER)
    result["manager_visible"] = bool(managers)
    if len(managers) != 1:
        result["manager_page"] = "select_window" if managers else "not_visible"
        return result
    wid = managers[0]["id"]
    state = snapshot(MANAGER, wid)
    page = manager_page(state)
    result.update(manager_window=wid, manager_page=page)
    if page != "workspace":
        return result
    link = proxy_link(state)
    result["proxy_link"] = bool(link)
    if action == "roxy-ip":
        if proxy_inventory(state):
            return dict(result, proxy_inventory_visible=True)
        if not link or state.get("truncation", {}).get("truncated"):
            raise RuntimeError("inspect_proxy_navigation")
        computer("click", "--app", MANAGER, "--window-id", str(wid), "--element-index", link)
        try:
            computer("wait", "--app", MANAGER, "--window-id", str(wid),
                     "--text", "已关联窗口", "--timeout", "4000")
        except RuntimeError as exc:
            if str(exc) != "wait_timeout":
                raise
        if not proxy_inventory(snapshot(MANAGER, wid)):
            raise RuntimeError("proxy_navigation_unconfirmed")
        result["proxy_inventory_visible"] = True
    elif profile:
        try:
            result["open_button"] = bool(profile_button(state, profile))
        except RuntimeError as exc:
            result["manager_check"] = str(exc)
    return result


def roxy(profile):
    delivery = start(MANAGER, ROXY_PATH)
    managers = windows(MANAGER)
    if len(managers) != 1:
        raise RuntimeError("select_manager_window")
    before = windows(BROWSER)
    pattern = r"(?<!\w)" + re.escape(profile).replace(r"\-", r"- *") + r"(?!\w)"
    matching = [w for w in before if re.search(pattern, w["title"])]
    wid = managers[0]["id"]
    state = snapshot(MANAGER, wid)
    if manager_page(state) != "workspace":
        raise RuntimeError("verify_roxy_workspace")
    button = profile_button(state, profile)
    if not button:
        return {"delivery": delivery, "verify_existing_profile": True,
                "window": matching[0]["id"] if len(matching) == 1 else None}
    if matching:
        raise RuntimeError("conflicting_window_state")
    computer("click", "--app", MANAGER, "--window-id", str(wid), "--element-index", button)
    return {"delivery": delivery, "open_requested": True,
            "previous_windows": [w["id"] for w in before],
            "next": "核对新 RoxyChrome 窗口与目标编号，未确认前不要再次点击"}


def new_address(wid):
    for label in ("地址", "Address and search bar"):
        state = snapshot(BROWSER, wid, "--query", label)
        if not re.match(r"^(新标签页|New Tab|新建标签页)(?:\s|$)", state["window"]["title"], re.I):
            break
        focus = str(state.get("focusedElementId"))
        for line in state["treeText"].splitlines():
            if (focus.isdigit() and line.strip().startswith(focus + " text field ")
                    and re.search(r"address and search bar|地址栏与搜索栏|地址栏和搜索栏|地址和搜索栏", line, re.I)):
                return focus, line
    raise RuntimeError("inspect_new_tab")


def open_page(wid, page):
    # Only create a new tab in the selected RoxyChrome window. No default browser.
    selected = [w for w in windows(BROWSER) if str(w["id"]) == wid]
    if not wid or len(selected) != 1:
        raise RuntimeError("select_roxychrome_window")
    target = ["--app", BROWSER, "--window-id", wid]
    if selected[0].get("isMinimized") or selected[0].get("isOffscreen"):
        raise RuntimeError("show_window_first")
    computer("hotkey", *target, "--key", "CmdOrCtrl+T")
    focus, line = new_address(wid)
    if "://" in line:
        raise RuntimeError("inspect_new_tab")
    computer("set-value", *target, "--element-index", focus, "--value", PAGES[page])
    current, line = new_address(wid)
    # Orca appends the Chromium placeholder after the address value.
    value = line.partition(", Value: ")[2].partition(", Placeholder: ")[0]
    if current != focus or value != PAGES[page]:
        raise RuntimeError("check_address_bar")
    computer("press-key", *target, "--key", "Return")
    return {"navigation_requested": page, "window": wid, "verify_loaded_origin": True}


def dispatch(args):
    if args.action == "shadowrocket-redownload":
        if args.inspect_only or not software.confirm(
                "是否在 iPhone 上从 App Store 重新下载已购的 Shadowrocket？\n仅限无额外费用的云下载，不会付款或授权 VPN。"):
            return {"stopped": "declined"}
        return {"allow_shadowrocket_redownload": True}
    if args.action == "ios-download":
        if args.inspect_only or not software.confirm(
                "这台 iPhone 未安装 Claude。是否从 App Store 获取 Anthropic 的免费 Claude App？\n不会订阅或付款。"):
            return {"stopped": "declined"}
        return {"allow_free_app_store_get": True}
    if args.action in ("cage", "cage-check"):
        if args.action == "cage" and not args.pro_verified:
            raise RuntimeError("verify_pro_first")
        pending = software.missing("Cage", args.inspect_only)
    else:
        if not shutil.which(ORCA):
            return software.missing("Orca", args.inspect_only) or {"stopped": "orca_cli_unavailable"}
        if args.action == "iphone":
            if not software.MIRROR_PATH.is_dir():
                return {"stopped": "system_mirroring_unavailable"}
            return run(args)
        pending = software.missing("RoxyBrowser", args.inspect_only)
    return pending or run(args)


def run(args):
    if args.action in ("check", "roxy-setup", "roxy-ip"):
        result = roxy_setup(args.action, args.profile)
        if args.action == "check":
            perms = computer("permissions")["permissions"]
            result["permissions"] = {p["id"]: p["status"] for p in perms}
            result["mirror_installed"] = software.MIRROR_PATH.is_dir()
        return result
    if args.action == "roxy":
        return roxy(profile_id(args.profile))
    if args.action in PAGES:
        return open_page(args.window, args.action)
    if args.action == "iphone":
        delivery = start(MIRROR, str(software.MIRROR_PATH))
        ids = [w["id"] for w in windows(MIRROR)]
        result = {"delivery": delivery, "mirror_windows": ids}
        if len(ids) == 1:
            tree = snapshot(MIRROR, ids[0], "--query", "已锁定")["treeText"]
            if re.search(r"(?m)^\s*\d+ text iPhone\s*镜像\s*已锁定\s*$", tree):
                return dict(result, stopped="mirror_locked")
        return dict(result, verify_phone_screen=True)
    from cage import inspect_cage, open_claude
    if args.action == "cage-check":
        return inspect_cage()
    if args.action == "cage" and args.pro_verified:
        return open_claude()
    raise RuntimeError("verify_pro_first")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["check", "roxy-setup", "roxy-ip", "roxy", *PAGES,
                                           "iphone", "ios-download", "shadowrocket-redownload",
                                           "cage-check", "cage"])
    parser.add_argument("--inspect-only", action="store_true", help="仅检查环境，不提示下载")
    parser.add_argument("--profile")
    parser.add_argument("--window")
    parser.add_argument("--pro-verified", action="store_true")
    try:
        args = parser.parse_args()
        if args.inspect_only and args.action not in ("check", "cage-check"):
            parser.error("--inspect-only 仅用于 check 和 cage-check")
        result = dispatch(args)
        print(json.dumps(result, ensure_ascii=False))
        if "stopped" in result:
            sys.exit(1)
    except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired, KeyError, TypeError) as exc:
        # Never print raw browser output, page contents or subprocess arguments.
        print(json.dumps({"stopped": str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__}))
        sys.exit(1)
