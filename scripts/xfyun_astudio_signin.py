#!/usr/bin/env python3
"""讯飞 AStudio 每日登录积分领取（浏览器版）。

讯飞 AStudio 的"每日登录积分"走讯飞 SSO 认证（sso.xfyun.cn），积分
发放逻辑在工作台前端完成，后端 API 未公开。这里用 Playwright 打开
AStudio 网页工作台，确认登录态 → 检查积分状态 → 如有「领取」按钮则点击。

重要说明：
  讯飞 AStudio 的"每日登录积分"官方描述有两种说法——
  一是"每日登录即可免费领取"（自动发放），二是"可领取"（需手动点击）。
  本脚本按"需要点击领取"设计，但也做了自动发放的兼容：如果登录后
  页面上没有「领取」按钮但积分显示正常，视为 PENDING 并提示登录已完成。

流程：
  1. 首次使用：xfyun_astudio_signin.py login
     - 打开可见浏览器 → https://agent.xfyun.cn
     - 用户手动完成讯飞 SSO 登录（手机号/密码/验证码）
     - 登录态写入 ~/.cache/autosign/xfyun_astudio.state.json
  2. 日常：xfyun_astudio_signin.py auto
     - 无头打开工作台 → 检查积分页面/按钮 → 有则点击领取

每日登录积分（限时福利，以官方实时显示为准）：
  体验版 100 / 标准版 200 / 高级版 400；每次领取后 31 天有效。

依赖：Playwright（项目 requirements.txt 已包含）。

用法：
  python3 xfyun_astudio_signin.py login     # 一次性手动登录（有窗口）
  python3 xfyun_astudio_signin.py auto      # 签到（幂等，日常用这个）
  python3 xfyun_astudio_signin.py status    # 只查状态，不领取
  python3 xfyun_astudio_signin.py claim     # 只尝试领取

输出一行 JSON，人话在 report 字段。任何情况下都不打印 Cookie / token。
退出码：0 正常（含 CLAIMED/ALREADY/INACTIVE/PENDING）、1 硬失败、2 凭据/依赖问题。
"""

import json
import os
import re
import sys
import time

HOME_URL = os.environ.get("XFYUN_ASTUDIO_HOME_URL", "https://agent.xfyun.cn")
WORKSPACE_URL = os.environ.get("XFYUN_ASTUDIO_WORKSPACE_URL",
                                "https://agent.xfyun.cn/workspace")
STATE_DIR = os.path.expanduser("~/.cache/autosign")
STATE_FILE = os.environ.get("XFYUN_ASTUDIO_STATE_FILE",
                             os.path.join(STATE_DIR, "xfyun_astudio.state.json"))
ERROR_SHOT = os.path.join(STATE_DIR, "xfyun_astudio-error.png")
PAGE_TIMEOUT = int(os.environ.get("XFYUN_ASTUDIO_TIMEOUT", "60"))
LOGIN_TIMEOUT = int(os.environ.get("XFYUN_ASTUDIO_LOGIN_TIMEOUT", "300"))
SETTLE_MS = int(os.environ.get("XFYUN_ASTUDIO_SETTLE_MS", "5000"))


def emit(out):
    print(json.dumps(out, ensure_ascii=False, default=str), flush=True)


def _readable(path):
    try:
        with open(path, "rb") as f:
            f.read(1)
        return True
    except Exception:
        return False


def _playwright():
    try:
        from playwright.sync_api import sync_playwright  # noqa: F401
        return sync_playwright
    except Exception:
        return None


def _launch(p, headless):
    return p.chromium.launch(
        headless=headless,
        args=["--disable-blink-features=AutomationControlled"],
    )


def _save_state(ctx):
    os.makedirs(os.path.dirname(STATE_FILE) or ".", exist_ok=True)
    ctx.storage_state(path=STATE_FILE)
    try:
        os.chmod(STATE_FILE, 0o600)
    except Exception:
        pass


def _cookie_names(ctx):
    try:
        return {c.get("name") for c in ctx.cookies()}
    except Exception:
        return set()


def diag():
    return {
        "state_file": STATE_FILE,
        "state_exists": _readable(STATE_FILE),
        "headless": not bool(os.environ.get("XFYUN_ASTUDIO_HEADED")),
        "home_url": HOME_URL,
        "workspace_url": WORKSPACE_URL,
    }


# ------------------------------------------------------------------ 登录

def do_login():
    sync_playwright = _playwright()
    if not sync_playwright:
        return 2, {"result": "NO_AUTH", "diag": diag(),
                   "report": "未安装 Playwright，先执行：pip install playwright"}

    with sync_playwright() as p:
        browser = _launch(p, headless=False)
        ctx = browser.new_context(
            locale="zh-CN", viewport={"width": 1280, "height": 900})
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(HOME_URL, wait_until="domcontentloaded",
                  timeout=PAGE_TIMEOUT * 1000)
        page.wait_for_timeout(3000)
        try:
            page.bring_to_front()
        except Exception:
            pass

        print("已打开讯飞 AStudio 登录页，请在浏览器窗口里完成讯飞账号登录"
              "（手机号/密码/短信验证码），脚本会自动检测登录结果…",
              flush=True)

        deadline = time.time() + LOGIN_TIMEOUT
        logged_in = False
        while time.time() < deadline:
            url = page.url
            names = _cookie_names(ctx)
            # 讯飞 SSO 登录后 URL 应不再停留在 sso.xfyun.cn
            if "sso.xfyun.cn" not in url and names:
                try:
                    body = page.inner_text("body")
                    # 工作台特征文本
                    if any(kw in body for kw in ("工作台", "对话", "积分", "我的", "AStudio")):
                        # 排除官网首页（有「工作台」字样但没登录态）
                        if "overview" not in url or "workspace" in url:
                            logged_in = True
                            break
                        # 在官网首页但有 cookie，进一步检查
                        if len(body) > 2000 and "登录" not in body[:500]:
                            logged_in = True
                            break
                except Exception:
                    pass
            try:
                page.wait_for_timeout(2000)
            except Exception:
                break

        if not logged_in:
            browser.close()
            return 2, {"result": "NO_AUTH", "diag": diag(),
                       "report": "等待 %d 秒仍未检测到登录完成，请重试" % LOGIN_TIMEOUT}

        _save_state(ctx)
        ctx.close()
        browser.close()

    return 0, {"result": "OK", "diag": diag(),
               "report": "讯飞 AStudio 登录成功，登录态已保存，之后可自动签到"}


# ------------------------------------------------------------------ 签到

def _page_text(page):
    try:
        return page.inner_text("body")
    except Exception:
        return ""


def _shot(page):
    try:
        os.makedirs(os.path.dirname(ERROR_SHOT), exist_ok=True)
        page.screenshot(path=ERROR_SHOT)
        return ERROR_SHOT
    except Exception:
        return None


def _find_claim_button(page):
    """尝试找到领取按钮（可能是文字链接或按钮）。"""
    # 可能的按钮文本
    btn_texts = [
        "领取", "领取积分", "立即领取", "每日领取", "签到", "每日签到",
        "领取每日积分", "领取福利",
    ]
    for text in btn_texts:
        try:
            loc = page.get_by_role("button", name=re.compile(text))
            for i in range(loc.count()):
                item = loc.nth(i)
                if item.is_visible():
                    return item
        except Exception:
            pass
        try:
            # 也试试文本链接（非 button）
            loc = page.get_by_text(re.compile(text))
            for i in range(loc.count()):
                item = loc.nth(i)
                if item.is_visible():
                    return item
        except Exception:
            pass
    # 兜底：找带 claim/reward 类名的
    for sel in ("[class*='claim']", "[class*='receive']", "[class*='reward']",
                "[class*='checkin']", "[class*='welfare']", "[class*='daily']"):
        try:
            loc = page.locator(sel)
            for i in range(loc.count()):
                item = loc.nth(i)
                text = ""
                try:
                    text = item.inner_text()
                except Exception:
                    continue
                if item.is_visible() and text.strip():
                    return item
        except Exception:
            continue
    return None


def _parse_credits(text):
    """从页面文本里提取积分数。"""
    pats = [
        r"积分[：:]\s*(\d[\d,]*)",
        r"(\d[\d,]*)\s*积分",
        r"领取\s*(\d[\d,]*)\s*积分",
        r"获得\s*(\d[\d,]*)\s*积分",
        r"\+(\d[\d,]*)",
    ]
    for pat in pats:
        m = re.search(pat, text or "")
        if m:
            try:
                v = int(m.group(1).replace(",", ""))
                if v < 10000000:
                    return v
            except Exception:
                continue
    return None


def do_checkin(claim=True):
    sync_playwright = _playwright()
    if not sync_playwright:
        return 2, {"result": "NO_AUTH", "diag": diag(),
                   "report": "未安装 Playwright，先执行：pip install playwright；"
                             "首次使用还需 python3 xfyun_astudio_signin.py login 登录"}

    if not _readable(STATE_FILE):
        return 2, {"result": "NO_AUTH", "diag": diag(),
                   "report": "还没有讯飞 AStudio 登录态，先运行 python3 xfyun_astudio_signin.py login 登录一次"}

    base = diag()
    with sync_playwright() as p:
        browser = _launch(p, headless=not os.environ.get("XFYUN_ASTUDIO_HEADED"))
        ctx = browser.new_context(
            storage_state=STATE_FILE,
            locale="zh-CN", viewport={"width": 1280, "height": 900})
        page = ctx.new_page()
        try:
            # 先尝试打开工作台，如果 404 再退回首页
            try:
                page.goto(WORKSPACE_URL, wait_until="domcontentloaded",
                          timeout=PAGE_TIMEOUT * 1000)
            except Exception:
                page.goto(HOME_URL, wait_until="domcontentloaded",
                          timeout=PAGE_TIMEOUT * 1000)
            page.wait_for_timeout(SETTLE_MS)

            url = page.url
            body = _page_text(page)
            base["url"] = url

            # 登录态失效
            if "sso.xfyun.cn" in url or not _cookie_names(ctx):
                return 1, {"result": "NO_SESSION", "diag": base,
                           "report": "讯飞 AStudio 登录态已失效，请重新运行 login 命令"}

            # 检查是否需要签到/领取
            # 关键词：领取、签到、每日、每日福利、已领取、已签到
            keywords_found = [k for k in ("领取", "每日", "签到", "每日福利") if k in body]
            if not keywords_found:
                # 可能讯飞这边确实是自动发放（登录即到账）
                # 检查有没有"已领取""已签到"等状态
                if any(k in body for k in ("已领取", "已签到", "已完成")):
                    return 0, {"result": "ALREADY", "diag": base,
                               "report": "讯飞 AStudio 今日积分已领取（自动发放模式）"}
                # 没找到任何关键词，但登录成功 → 可能已自动发放
                credits = _parse_credits(body)
                if credits is not None:
                    return 0, {"result": "ALREADY", "diag": base, "credits": credits,
                               "report": "讯飞 AStudio 今日积分已到账（自动发放模式）"}
                # 兜底：提示可能是自动发放
                return 0, {"result": "INACTIVE", "diag": base,
                           "report": "讯飞 AStudio 页面未找到签到/领取入口，"
                                     "可能是登录即自动发放；如页面改版可设 HEADED=1 排查"}

            # 状态检查
            if "已领取" in body or "已签到" in body or "今日已" in body:
                credits = _parse_credits(body)
                return 0, {"result": "ALREADY", "diag": base, "credits": credits,
                           "report": "讯飞 AStudio 今日已签到，无需重复领取"}

            if not claim:
                credits = _parse_credits(body)
                return 0, {"result": "PENDING", "diag": base, "credits": credits,
                           "report": "讯飞 AStudio 今日未签到，可领取积分"}

            # claim 模式：尝试找按钮并点击
            button = _find_claim_button(page)
            if button is None:
                shot = _shot(page)
                base["screenshot"] = shot
                credits = _parse_credits(body)
                # 没找到按钮但也没"已领取"——可能是自动发放
                if credits is not None:
                    return 0, {"result": "CLAIMED", "diag": base, "credits": credits,
                               "report": "讯飞 AStudio 登录即触发积分发放，无需手动领取"}
                return 1, {"result": "ERROR", "diag": base,
                           "report": "未能定位到签到/领取按钮，已截图"}

            button.click(timeout=10000)
            page.wait_for_timeout(SETTLE_MS)

            body2 = _page_text(page)
            _save_state(ctx)

            credits = _parse_credits(body2) or _parse_credits(body)

            if any(k in body2 for k in ("成功", "领取成功", "已领取", "已签到")):
                return 0, {"result": "CLAIMED", "diag": base, "credits": credits,
                           "report": ("成功领取 %s 积分" % credits if credits else "签到成功")}

            # 按钮点了之后消失了
            if "领取" not in body2 and "签到" not in body2:
                return 0, {"result": "CLAIMED", "diag": base, "credits": credits,
                           "report": "讯飞 AStudio 签到完成"}

            shot = _shot(page)
            base["screenshot"] = shot
            base["after_click_text"] = re.sub(r"\s+", " ", body2)[:200]
            return 1, {"result": "ERROR", "diag": base,
                       "report": "点击后未检测到签到成功反馈，已截图"}
        finally:
            try:
                ctx.close()
            except Exception:
                pass
            try:
                browser.close()
            except Exception:
                pass


def main():
    action = sys.argv[1] if len(sys.argv) > 1 else "auto"
    try:
        if action == "login":
            code, out = do_login()
        elif action in ("auto", "claim"):
            code, out = do_checkin(claim=True)
        elif action == "status":
            code, out = do_checkin(claim=False)
        else:
            code, out = 2, {"result": "ERROR",
                            "report": "未知命令：%s（可用：login / auto / status / claim）" % action}
    except Exception as e:
        code, out = 2, {"result": "ERROR",
                        "report": "脚本运行异常（%s: %s）" % (type(e).__name__, e)}
    emit(out)
    return code


if __name__ == "__main__":
    sys.exit(main())
