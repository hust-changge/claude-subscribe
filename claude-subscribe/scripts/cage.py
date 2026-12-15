"""Reuse the running default Cage instance without changing its configuration."""

import json
import os
import re
import subprocess
import time
from pathlib import Path

from software import installed

CAGE = str((installed("Cage") or Path("/Applications/Cage.app")) / "Contents/Resources/cage")
HOME = "https://claude.ai/"
_PAGE = re.compile(r"https://claude\.ai(?:/(?:new|settings/billing)?)?")


def _agent(name, **fields):
    args = [CAGE, "agent"]
    args += ["capabilities"] if name == "capabilities" else ["call", name]
    if fields:
        args += ["--input", "-"]
    try:
        result = subprocess.run(
            args, input=json.dumps(fields).encode() if fields else b"",
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=12, check=True,
        )
        reply = json.loads(result.stdout)
        if (isinstance(reply, dict) and reply.get("protocol") == 1
                and reply.get("status") == "completed" and isinstance(reply.get("data"), dict)):
            return reply["data"]
    except (OSError, subprocess.SubprocessError, ValueError, RecursionError):
        pass
    raise RuntimeError("Cage 未响应或操作未确认，请检查工作台和解锁状态")


def _inspect(browser=False):
    if os.environ.get("CLAUDE_CAGE_CONFIG"):
        raise RuntimeError("Cage 已指定其他配置，无法确认默认实例")
    ops = _agent("capabilities").get("operations")
    required = {"status": False, "proxy.status": False}
    if browser:
        required.update({"browser.tabs": False, "browser.new": True, "browser.activate": True})
    if not isinstance(ops, list) or not all(
        any(isinstance(op, dict) and op.get("name") == name and op.get("mutates") is mutates
            for op in ops) for name, mutates in required.items()
    ):
        raise RuntimeError("Cage 缺少所需的 Agent 操作")

    # A successful status call confirms a live backend without starting one.
    state = _agent("status")
    locked = state.get("account_locked", False) is not False
    paused = state.get("network_paused") is not False
    running = state.get("vm_running") is True
    network = state.get("network_open") is True
    proxy = {} if locked else _agent("proxy.status")
    hops = proxy.get("route_hops")
    length = len(hops) if isinstance(hops, list) else 0
    ready = (not locked and running and not paused and network and state.get("ready") is True
             and length >= 2 and proxy.get("network_open") is True and not proxy.get("route_error")
             and proxy.get("state") == "ready" and not state.get("network_error"))
    return dict(ready=ready, vm_running=running, network_open=network,
                network_paused=paused, account_locked=locked, chain_length=length)


def inspect_cage():
    return _inspect()


def _tabs():
    data = _agent("browser.tabs")
    tabs, active = data.get("tabs"), data.get("active")
    if not isinstance(tabs, list) or not isinstance(active, str):
        raise RuntimeError("无法核实 Cage 浏览器状态")
    ids, matches = set(), []
    for tab in tabs:
        if not isinstance(tab, dict) or not isinstance(tab.get("url"), str):
            raise RuntimeError("Cage 标签信息不完整")
        key = tab.get("id")
        if not isinstance(key, str) or not key or key in ids:
            raise RuntimeError("Cage 标签无法唯一识别")
        ids.add(key)
        if tab.get("incognito") is not False:
            continue
        if (tab.get("login") or tab.get("resumeAuthorization")
                or re.match(r"https://claude\.ai/(login|oauth|auth)\b", tab["url"])):
            raise RuntimeError("Cage 有待确认的登录或授权页面，请先核对现有会话")
        if _PAGE.fullmatch(tab["url"]):
            matches.append(key)
    return active, ids, matches


def open_claude():
    """Only call for the user's verified Pro account and default Cage browser."""
    summary = _inspect(browser=True)
    if not summary["ready"]:
        raise RuntimeError("Cage 现有链路尚未就绪，请检查工作台")
    active, before, matches = _tabs()
    if active in matches:
        return dict(summary, action="already_active")
    if len(matches) > 1:
        raise RuntimeError("有多个 Claude 标签，请先选中目标标签")
    if matches:
        _agent("browser.activate", id=matches[0])
    else:
        _agent("browser.new", url=HOME)

    # Navigation can lag behind the reply. Retry reads only, never creation.
    for delay in (0.2, 0.6, 1.2):
        time.sleep(delay)
        active, _, now = _tabs()
        if active in now and (active == matches[0] if matches else active not in before):
            return dict(summary, action="activated" if matches else "opened")
    raise RuntimeError("Cage 页面状态未确认，请检查现有标签，勿重复打开")
