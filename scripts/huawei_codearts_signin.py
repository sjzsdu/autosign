#!/usr/bin/env python3
"""华为云码道 CodeArts Agent 每日签到（浏览器版）。

为什么用 Playwright 而不是纯 HTTP：码道签到走华为云 IAM 登录
（auth.huaweicloud.com），签到接口在控制台前端，后端 API 未公开、
且签到入口通过前端组件驱动（左下角头像 → 活动福利 → 每日领取）。
直接 HTTP 调用需要先逆向 API，且 IAM token 有多层 cookie + csrf。
用 Playwright 驱动真实浏览器，页面自己鉴权、自己发请求，脚本只负责点按钮。

流程：
  1. 首次使用：huawei_codearts_signin.py login
     - 打开可见浏览器 → https://codearts.huaweicloud.com/portal
     - 用户手动完成华为云账号登录（可能需要密码、短信、二次验证）
     - 登录态（Cookie + localStorage）写入 ~/.cache/autosign/huawei_codearts.state.json
  2. 日常：huawei_codearts_signin.py auto
     - 无头打开控制台 → 定位左下角头像 → 活动福利 → 每日领取 → 点击
     - 已领取直接返回 ALREADY，幂等

活动有效期：2026-12-31 23:59:59（官方文档），积分当日有效，逾期失效。
不同套餐版本领取积分：体验版 100 / 标准版 150 / 高级&旗舰 200。

依赖：Playwright（项目 requirements.txt 已包含），首次 login 需可见浏览器。

用法：
  python3 huawei_codearts_signin.py login     # 一次性手动登录（有窗口）
  python3 huawei_codearts_signin.py auto      # 签到（幂等，日常用这个）
  python3 huawei_codearts_signin.py status    # 只查状态，不领取
  python3 huawei_codearts_signin.py claim     # 只尝试领取

输出一行 JSON，人话在 report 字段。任何情况下都不打印 Cookie / token。
退出码：0 正常（含 CLAIMED/ALREADY/INACTIVE/PENDING）、1 硬失败、2 凭据/依赖问题。
"""

import json
import os
import re
import sys
import time

PORTAL_URL = os.environ.get("HW_CODEARTS_PORTAL_URL", "https://codearts.huaweicloud.com/portal")
STATE_DIR = os.path.expanduser("~/.cache/autosign")
STATE_FILE = os.environ.get("HW_CODEARTS_STATE_FILE",
                             os.path.join(STATE_DIR, "huawei_codearts.state.json"))
ERROR_SHOT = os.path.join(STATE_DIR, "huawei_codearts-error.png")
PAGE_TIMEOUT = int(os.environ.get("HW_CODEARTS_TIMEOUT", "60"))
LOGIN_TIMEOUT = int(os.environ.get("HW_CODEARTS_LOGIN_TIMEOUT", "300"))
SETTLE_MS = int(os.environ.get("HW_CODEARTS_SETTLE_MS", "5000"))
# 活动截止时间（UTC+8）；到期后签到脚本不再尝试领取
ACTIVITY_DEADLINE = "2026-12-31 23:59:59"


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
    """优先 Playwright 自带 Chromium（华为云 SSO 对浏览器不敏感）。"""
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
        "headless": not bool(os.environ.get("HW_CODEARTS_HEADED")),
        "portal_url": PORTAL_URL,
        "activity_deadline": ACTIVITY_DEADLINE,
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
        page.goto(PORTAL_URL, wait_until="domcontentloaded",
                  timeout=PAGE_TIMEOUT * 1000)
        page.wait_for_timeout(3000)
        try:
            page.bring_to_front()
        except Exception:
            pass

        print("已打开华为云码道控制台登录页，请在浏览器窗口里完成华为云账号登录"
              "（可能需要密码、短信验证码、二次验证等），脚本会自动检测登录结果…",
              flush=True)

        deadline = time.time() + LOGIN_TIMEOUT
        logged_in = False
        while time.time() < deadline:
            url = page.url
            names = _cookie_names(ctx)
            # 华为云 SSO: 登录后 cookie 里会有 .session、iam 相关
            # 并且 URL 不再停留在 auth.huaweicloud.com
            if "auth.huaweicloud.com" not in url and names:
                # 进一步验证：页面里出现活动福利或签到相关文本
                try:
                    body = page.inner_text("body")
                    if "活动福利" in body or "每日领取" in body or "积分" in body:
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
               "report": "华为云码道登录成功，登录态已保存，之后可自动签到"}


# ------------------------------------------------------------------ 签到

def _is_activity_expired():
    """检查活动是否已过期（只在活动有效期内执行）。"""
    try:
        deadline = time.strptime(ACTIVITY_DEADLINE, "%Y-%m-%d %H:%M:%S")
        now = time.localtime()
        return now > deadline
    except Exception:
        return False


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


def _open_avatar_menu(page):
    """点击左下角头像按钮，展开包含「活动福利」的菜单。"""
    candidates = [
        # 左下角个人头像/用户区域的按钮
        "button:has(svg)",
        "[class*='avatar']",
        "[class*='user'] button",
        "[class*='profile']",
        "[class*='sidebar'] button",
        "button[aria-label*='用户'], button[aria-label*='头像'], button[aria-label*='profile']",
    ]
    for sel in candidates:
        try:
            loc = page.locator(sel)
            for i in range(loc.count()):
                item = loc.nth(i)
                try:
                    if item.is_visible():
                        item.click(timeout=3000)
                        page.wait_for_timeout(800)
                        # 检查菜单是否展开了「活动福利」
                        body = _page_text(page)
                        if "活动福利" in body:
                            return True
                        # 点击可能点错了，继续试
                        page.wait_for_timeout(300)
                except Exception:
                    continue
        except Exception:
            continue
    return False


def _click_activity_welfare(page):
    """点击菜单里的「活动福利」项。"""
    try:
        # 先用 text selector 直接找
        loc = page.get_by_text("活动福利")
        for i in range(loc.count()):
            item = loc.nth(i)
            if item.is_visible():
                item.click(timeout=3000)
                page.wait_for_timeout(SETTLE_MS)
                return True
    except Exception:
        pass
    # 兜底：用通用 selector
    for sel in ("[class*='welfare']", "[class*='activity']"):
        try:
            loc = page.locator(sel)
            for i in range(loc.count()):
                item = loc.nth(i)
                if item.is_visible():
                    item.click(timeout=3000)
                    page.wait_for_timeout(SETTLE_MS)
                    return True
        except Exception:
            continue
    return False


def _click_daily_claim(page):
    """在活动福利面板里找到「每日领取」按钮并点击。"""
    try:
        # 按钮文本可能是「每日领取」「立即领取」「去领取」等
        for btn_text in ("每日领取", "每日签到", "立即领取", "去领取", "领取"):
            loc = page.get_by_role("button", name=re.compile(btn_text))
            for i in range(loc.count()):
                item = loc.nth(i)
                if item.is_visible():
                    item.click(timeout=3000)
                    page.wait_for_timeout(SETTLE_MS)
                    return True
    except Exception:
        pass
    # 兜底
    for sel in ("button:has-text('领取')", "[class*='claim']", "[class*='receive']"):
        try:
            loc = page.locator(sel)
            for i in range(loc.count()):
                item = loc.nth(i)
                if item.is_visible():
                    text = item.inner_text()
                    if "领" in text or "receive" in text.lower():
                        item.click(timeout=3000)
                        page.wait_for_timeout(SETTLE_MS)
                        return True
        except Exception:
            continue
    return False


def _parse_earned(text):
    """从页面文本里提取已领取的积分数。"""
    pats = [
        r"领取\s*(\d+)\s*积分",
        r"获得\s*(\d+)\s*积分",
        r"(\d+)\s*积分",
        r"\+(\d+)",
    ]
    for pat in pats:
        m = re.search(pat, text or "")
        if m:
            try:
                v = int(m.group(1))
                if v < 100000:  # 合理范围过滤
                    return v
            except Exception:
                continue
    return None


def do_checkin(claim=True):
    sync_playwright = _playwright()
    if not sync_playwright:
        return 2, {"result": "NO_AUTH", "diag": diag(),
                   "report": "未安装 Playwright，先执行：pip install playwright；"
                             "首次使用还需 python3 huawei_codearts_signin.py login 登录"}

    if _is_activity_expired():
        return 0, {"result": "INACTIVE", "diag": diag(),
                   "report": "华为码道每日签到活动已于 %s 到期，不再执行" % ACTIVITY_DEADLINE}

    if not _readable(STATE_FILE):
        return 2, {"result": "NO_AUTH", "diag": diag(),
                   "report": "还没有华为云码道登录态，先运行 python3 huawei_codearts_signin.py login 登录一次"}

    base = diag()
    with sync_playwright() as p:
        browser = _launch(p, headless=not os.environ.get("HW_CODEARTS_HEADED"))
        ctx = browser.new_context(
            storage_state=STATE_FILE,
            locale="zh-CN", viewport={"width": 1280, "height": 900})
        page = ctx.new_page()
        try:
            page.goto(PORTAL_URL, wait_until="domcontentloaded",
                      timeout=PAGE_TIMEOUT * 1000)
            page.wait_for_timeout(SETTLE_MS)

            url = page.url
            body = _page_text(page)
            base["url"] = url

            # 登录态失效 → 被重定向到 SSO
            if "auth.huaweicloud.com" in url or not _cookie_names(ctx):
                return 1, {"result": "NO_SESSION", "diag": base,
                           "report": "华为云码道登录态已失效，请重新运行 login 命令"}

            # 检查活动是否在页面里可见
            if "活动福利" not in body and "每日领取" not in body \
                    and "签到" not in body and "积分" not in body:
                shot = _shot(page)
                base["screenshot"] = shot
                base["page_hint"] = re.sub(r"\s+", " ", body)[:200]
                return 1, {"result": "ERROR", "diag": base,
                           "report": "页面未找到活动福利/签到入口，页面结构可能已改版或活动未开放"}

            # 尝试定位今日状态
            # 先看页面上直接有没有「已领取」或「已签到」
            if "已领取" in body or "已签到" in body or "今日已" in body:
                return 0, {"result": "ALREADY", "diag": base,
                           "report": "华为码道今日已签到，无需重复领取"}

            if not claim:
                # status 模式：只查，不领
                if "每日领取" in body or "立即领取" in body:
                    return 0, {"result": "PENDING", "diag": base,
                               "report": "华为码道今日未签到，可领取积分"}
                return 0, {"result": "PENDING", "diag": base,
                           "report": "华为码道今日未签到（未识别到按钮文本，建议 HEADED=1 排查）"}

            # claim 模式：打开头像 → 活动福利 → 每日领取
            if not _open_avatar_menu(page):
                shot = _shot(page)
                base["screenshot"] = shot
                return 1, {"result": "ERROR", "diag": base,
                           "report": "未能定位到左下角头像按钮，页面结构可能已改版"}

            if not _click_activity_welfare(page):
                shot = _shot(page)
                base["screenshot"] = shot
                return 1, {"result": "ERROR", "diag": base,
                           "report": "未能点击到「活动福利」菜单"}

            body2 = _page_text(page)
            base["after_welfare_text"] = re.sub(r"\s+", " ", body2)[:200]

            if "已领取" in body2 or "已签到" in body2:
                return 0, {"result": "ALREADY", "diag": base,
                           "report": "华为码道今日已签到"}

            if not _click_daily_claim(page):
                shot = _shot(page)
                base["screenshot"] = shot
                return 1, {"result": "ERROR", "diag": base,
                           "report": "未能找到「每日领取」按钮"}

            body3 = _page_text(page)
            base["after_click_text"] = re.sub(r"\s+", " ", body3)[:200]

            # 保存更新后的登录态（页面可能刷新了 cookie）
            _save_state(ctx)

            if "成功" in body3 or "领取成功" in body3 or "已领取" in body3 \
                    or "已签到" in body3:
                earned = _parse_earned(body3) or _parse_earned(body2)
                return 0, {"result": "CLAIMED", "diag": base, "credits": earned,
                           "report": ("成功领取 %s 积分" % earned if earned else "签到成功")}

            # 没检测到明确成功信号，但页面上不再有「每日领取」→ 视为成功
            if "每日领取" not in body3 and "立即领取" not in body3:
                earned = _parse_earned(body3) or _parse_earned(body2)
                return 0, {"result": "CLAIMED", "diag": base, "credits": earned,
                           "report": "签到完成（未检测到显式成功反馈）"}

            shot = _shot(page)
            base["screenshot"] = shot
            return 1, {"result": "ERROR", "diag": base,
                       "report": "点击后未检测到签到成功或已领取状态，已截图"}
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
