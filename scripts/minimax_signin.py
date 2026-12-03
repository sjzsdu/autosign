#!/usr/bin/env python3
"""MiniMax Code 每日签到领积分（直接复用 mcode CLI 登录态）。

原理：agent.minimaxi.com 的签到面板走 minimax-cloud 网关：
  GET  /minimax-cloud/api/v1/signin/status   查询 7 天签到面板
  POST /minimax-cloud/api/v1/signin/claim    领取今日积分（body 为 {}）

鉴权：不再需要网页扫码，直接读 mcode CLI 维护的 OAuth 登录态
  ~/.minimax/auth/<buildEnv>/<region>/mcode-public/auth.json
  - 头 `Authorization: Bearer <accessToken>`；
  - 查询参数必须带 user_id，值为账号 realUserID（先用同一 token 请求
    /v1/api/user/info 取得，与 mcode 自己的做法一致）；
  - 头 `x-timestamp`（秒）与 `x-signature` = md5(timestamp + 固定盐 + 请求体原文)；
  - 头 `yy` = md5(encodeURIComponent(path+query) + "_" + 请求体 + md5(nowMs) + "ooui")，
    与 mcode 客户端保持一致。

登录态由 mcode 维护：token 快过期时脚本会用 refreshToken 自动向
  https://account.minimax.cn/oauth2/token 续期并写回 auth.json，
所以不需要每天启动 mcode。只有 refreshToken 本身失效（约 30 天未使用）时
才需要执行 `./run.sh minimax-login`（即 mcode login）重新登录。
日常签到不依赖浏览器，也不需要启动 mcode。

签到面板状态码：1 未开始 / 2 可领取 / 3 已领取 / 4 已停用。
重复执行幂等：先查 status，今日已领取直接返回 ALREADY，不再发 claim。

用法：
  python3 minimax_signin.py auto    # 查状态 → 未签才领（日常用这个）
  python3 minimax_signin.py status  # 仅查状态
  python3 minimax_signin.py claim   # 仅领取（幂等）

输出一行 JSON，人话在 report 字段；任何情况下都不打印 token。
退出码：0 正常（CLAIMED/ALREADY/PENDING）、1 硬失败、2 凭据/用法错误。
"""

import glob
import hashlib
import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

API_BASE = os.environ.get("MINIMAX_API_BASE", "https://agent.minimaxi.com").rstrip("/")
AUTH_GLOB = os.path.expanduser("~/.minimax/auth/*/*/*/auth.json")
VERSION_FILE = os.path.expanduser("~/.minimax-code/current")
REQUEST_TIMEOUT = float(os.environ.get("MINIMAX_TIMEOUT", "15"))

# mcode 客户端签名盐，与前端一致
SIGN_SALT = "I*7Cf%WZ#S&%1RlZJ&C2"

# mcode OAuth（与 CLI 内部一致），用于自动续期
OAUTH_TOKEN_ENDPOINTS = {
    "cn": "https://account.minimax.cn/oauth2/token",
    "en": "https://account.minimax.io/oauth2/token",
}
OAUTH_CLIENT_ID = "mcode-public"
OAUTH_SCOPE = "agent.default"
OAUTH_AUDIENCE = "agent-backend"
# 提前 2 分钟续期，避免 cron 恰好卡在过期点
REFRESH_MARGIN_SEC = 120

USER_INFO_PATH = "/v1/api/user/info"
STATUS_PATH = "/minimax-cloud/api/v1/signin/status"
CLAIM_PATH = "/minimax-cloud/api/v1/signin/claim"

# 面板状态：2 可领取 / 3 已领取
ST_CLAIMABLE = 2
ST_CLAIMED = 3


def emit(out):
    print(json.dumps(out, ensure_ascii=False, default=str), flush=True)


def md5(text):
    return hashlib.md5(text.encode()).hexdigest()


def app_version():
    """mcode 版本号（签到请求的 desktop_version 必须是它）。"""
    try:
        with open(VERSION_FILE, "r", encoding="utf-8") as f:
            version = f.read().strip()
        if version:
            return version
    except OSError:
        pass
    return "0.0.0"


APP_VERSION = app_version()


def oauth_token_endpoint(path):
    """按 auth.json 路径里的 region（cn/en）选 OAuth 端点。"""
    override = os.environ.get("MINIMAX_OAUTH_TOKEN_ENDPOINT")
    if override:
        return override
    parts = os.path.abspath(path).split(os.sep)
    region = parts[-3] if len(parts) >= 4 else "cn"
    return OAUTH_TOKEN_ENDPOINTS.get(region, OAUTH_TOKEN_ENDPOINTS["cn"])


def write_auth(path, state):
    """原子写回 auth.json，权限保持 0600。"""
    directory = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(prefix=".auth.", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def refresh_auth(best):
    """用 refreshToken 换新 accessToken 并写回，返回新的 best 或错误。"""
    record = best["state"]["records"].get(best["key"]) or {}
    refresh_token = (record.get("refreshToken") or "").strip()
    if not refresh_token:
        return None, "NO_SESSION", (
            "mcode 登录态里没有 refreshToken，执行 ./run.sh minimax-login 重新登录")

    body = urllib.parse.urlencode({
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": OAUTH_CLIENT_ID,
        "scope": OAUTH_SCOPE,
        "audience": OAUTH_AUDIENCE,
    }).encode()
    req = urllib.request.Request(
        oauth_token_endpoint(best["file"]), data=body, method="POST",
        headers={"Accept": "application/json",
                 "Content-Type": "application/x-www-form-urlencoded",
                 "User-Agent": "MiniMaxCode"})
    try:
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read().decode("utf-8"))
        except Exception:
            err = {}
        return None, "NO_SESSION", (
            "mcode 登录态自动续期失败（HTTP %s %s），执行 ./run.sh minimax-login 重新登录"
            % (e.code, err.get("error") or ""))
    except Exception as e:
        return None, "NO_SESSION", (
            "mcode 登录态自动续期失败（%s），下次重试" % type(e).__name__)

    token = (data.get("access_token") or "").strip()
    expires_in = data.get("expires_in")
    if not token or not isinstance(expires_in, (int, float)) or expires_in <= 0:
        return None, "NO_SESSION", (
            "mcode 登录态自动续期失败（响应缺少 access_token/expires_in）")

    new_record = dict(record)
    new_record["accessToken"] = token
    new_record["refreshToken"] = (
        (data.get("refresh_token") or "").strip() or refresh_token)
    if str(data.get("token_type") or "Bearer").lower() == "bearer":
        new_record["tokenType"] = "Bearer"
    new_record["expiresAtMs"] = int(time.time() * 1000) + int(expires_in * 1000)
    # generation / loginEpoch 保持不变，避免与 mcode 的 auth-state.json 不一致
    new_state = dict(best["state"])
    new_state["records"] = dict(best["state"]["records"])
    new_state["records"][best["key"]] = new_record
    write_auth(best["file"], new_state)
    return {"token": token, "expires_at": new_record["expiresAtMs"],
            "file": best["file"]}, None, None


def load_auth():
    """从 mcode 的 auth.json 里取 accessToken（多 region 时取最晚过期的）。

    token 已过期或即将过期时自动用 refreshToken 续期并写回。
    """
    files = [os.environ["MINIMAX_AUTH_FILE"]] if os.environ.get(
        "MINIMAX_AUTH_FILE") else sorted(glob.glob(AUTH_GLOB))
    if not files:
        return None, "NO_AUTH", (
            "未找到 mcode 登录态，先执行 ./run.sh minimax-login（即 mcode login）"
            "完成一次登录")

    best = None
    for path in files:
        try:
            with open(path, "r", encoding="utf-8") as f:
                state = json.load(f)
        except Exception:
            continue
        for key, rec in (state.get("records") or {}).items():
            token = (rec.get("accessToken") or "").strip()
            if not token:
                continue
            expires = rec.get("expiresAtMs") or 0
            if best is None or expires >= best["expires_at"]:
                best = {"token": token, "expires_at": expires, "file": path,
                        "key": key, "state": state}

    if not best:
        return None, "NO_AUTH", "mcode 登录态里没有 accessToken，请重新执行 ./run.sh minimax-login"
    now_ms = time.time() * 1000
    if best["expires_at"] and best["expires_at"] <= now_ms + REFRESH_MARGIN_SEC * 1000:
        refreshed, err_code, err_msg = refresh_auth(best)
        if err_code:
            return None, err_code, err_msg
        return refreshed, None, None
    return best, None, None


def signed_headers(auth, path, query, raw_body, now_ms):
    sec = now_ms // 1000
    path_query = urllib.parse.quote(
        "%s?%s" % (path, query), safe="-_.!~*'()")
    return {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": "MiniMaxCode",
        "Authorization": "Bearer " + auth["token"],
        "yy": md5("%s_%s%s%s" % (path_query, raw_body or "{}",
                                md5(str(now_ms)), "ooui")),
        "x-timestamp": str(sec),
        "x-signature": md5("%s%s%s" % (sec, SIGN_SALT, raw_body)),
    }


def call(auth, path, body=None, user_id="0", desktop=False, platform_name="web"):
    """签名后调用网关；body 为 None 表示 GET，否则 POST JSON。"""
    now_ms = int(time.time() * 1000)
    params = [
        ("device_platform", platform_name), ("biz_id", "3"), ("app_id", "3001"),
        ("version_code", "22201"),
    ]
    if desktop:
        params += [("is_desktop", "1"), ("desktop_version", APP_VERSION)]
    params += [
        ("unix", str(now_ms)),
        ("timezone_offset", str(int(time.localtime().tm_gmtoff))),
        ("sys_language", "zh"), ("lang", "zh"), ("device_id", "0"),
        ("os_name", sys.platform), ("browser_name", "mcode"),
        ("user_id", user_id), ("client", "mcode"),
    ]
    query = urllib.parse.urlencode(params)
    raw_body = "" if body is None else json.dumps(body, separators=(",", ":"))
    headers = signed_headers(auth, path, query, raw_body, now_ms)
    data = raw_body.encode() if body is not None else None
    req = urllib.request.Request("%s%s?%s" % (API_BASE, path, query), data=data,
                                 headers=headers,
                                 method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, {"raw": raw[:200]}
    except Exception as e:
        return -1, {"error": str(e)}


def fetch_user_id(auth):
    """用 accessToken 换 realUserID（签到请求的 user_id）。"""
    code, body = call(auth, USER_INFO_PATH, user_id="0", platform_name="mcode")
    if code == -1:
        return None, "NETWORK", "网络不可达，签到跳过（%s）" % (body.get("error") or "")
    if code in (401, 403):
        return None, "NO_SESSION", (
            "mcode 登录态已失效（HTTP %s），执行 ./run.sh minimax-login 重新登录" % code)
    if code != 200:
        return None, "ERROR", "账号信息接口异常（HTTP %s）" % code
    info = ((body or {}).get("data") or {}).get("userInfo") or {}
    user_id = str(info.get("realUserID") or "")
    if not user_id:
        return None, "ERROR", "账号信息接口没有返回 realUserID"
    return user_id, None, None


def panel_summary(data, day=None):
    """从面板数据里挑出今天/指定天，返回 (状态, 分数) 与整体描述。"""
    days = (data or {}).get("days") or []
    if not days:
        return None, None, ""
    target = day or next((d for d in days if d.get("is_today")), days[0])
    pts = target.get("points")
    if target.get("bonus_points"):
        pts = "%s(+%s)" % (pts, target["bonus_points"])
    streak = sum(1 for d in days if d.get("status") == ST_CLAIMED)
    return target.get("status"), pts, "连续 %s 天" % streak if streak else ""


def checkin(claim=False):
    auth, err_code, err_msg = load_auth()
    if err_code:
        return (2 if err_code == "NO_AUTH" else 1), {
            "result": err_code, "report": err_msg,
            "diag": {"auth_glob": AUTH_GLOB}}

    diag = {"auth_file": auth["file"], "user_id_set": False}
    user_id, err_code, err_msg = fetch_user_id(auth)
    if err_code:
        return (1 if err_code != "NO_AUTH" else 2), {
            "result": err_code, "report": err_msg, "diag": diag}
    diag["user_id_set"] = True

    scode, sbody = call(auth, STATUS_PATH, user_id=user_id, desktop=True)
    if scode == -1:
        return 1, {"result": "NETWORK", "diag": diag,
                   "report": "网络不可达，签到跳过（%s）" % (sbody.get("error") or "")}
    if scode in (401, 403):
        return 1, {"result": "NO_SESSION", "diag": diag,
                   "report": "mcode 登录态已失效（HTTP %s），执行 ./run.sh minimax-login "
                             "重新登录" % scode}
    if scode != 200 or (sbody.get("base_resp") or {}).get("status_code") != 0:
        msg = (sbody.get("base_resp") or {}).get("status_msg") or json.dumps(
            sbody, ensure_ascii=False)[:160]
        return 1, {"result": "ERROR", "diag": diag,
                   "report": "签到状态接口异常：%s（HTTP %s）" % (msg, scode)}

    data = sbody.get("data") or {}
    st, pts, streak = panel_summary(data)
    diag["today_status"] = st

    if st == ST_CLAIMED:
        return 0, {"result": "ALREADY", "diag": diag, "credits": pts,
                   "report": "今日已签到%s" % (("（%s）" % streak) if streak else "")}
    if st is None:
        return 0, {"result": "INACTIVE", "diag": diag, "report": "MiniMax 签到面板不可用"}
    if st != ST_CLAIMABLE:
        return 0, {"result": "PENDING", "diag": diag, "credits": pts,
                   "report": "今日暂不可领取（面板状态 %s）" % st}
    if not claim:
        return 0, {"result": "PENDING", "diag": diag, "credits": pts,
                   "report": "今日未签到，可领 %s 积分%s" % (pts, ("（%s）" % streak) if streak else "")}

    ccode, cbody = call(auth, CLAIM_PATH, body={}, user_id=user_id, desktop=True)
    if ccode == -1:
        return 1, {"result": "NETWORK", "diag": diag,
                   "report": "领取请求未能送达，下次自动重试"}
    if ccode in (401, 403):
        return 1, {"result": "NO_SESSION", "diag": diag,
                   "report": "mcode 登录态已失效（HTTP %s），执行 ./run.sh minimax-login "
                             "重新登录" % ccode}
    if ccode == 200 and (cbody.get("base_resp") or {}).get("status_code") == 0:
        cdata = cbody.get("data") or {}
        got = cdata.get("points") or cdata.get("claim_points") or pts
        out = {"result": "CLAIMED", "diag": diag,
               "report": "签到成功，领取 %s 积分" % got}
        try:
            out["credits"] = int(str(got).split("(")[0])
        except (TypeError, ValueError):
            pass
        return 0, out

    msg = (cbody.get("base_resp") or {}).get("status_msg") or json.dumps(
        cbody, ensure_ascii=False)[:160]
    if "已签到" in msg or "已领取" in msg or "already" in msg.lower():
        return 0, {"result": "ALREADY", "diag": diag, "report": "今日已签到"}
    return 1, {"result": "ERROR", "diag": diag,
               "report": "领取失败：%s（HTTP %s）" % (msg, ccode)}


def main():
    action = sys.argv[1] if len(sys.argv) > 1 else "auto"
    try:
        if action == "login":
            code, out = 2, {"result": "ERROR",
                            "report": "登录由 mcode CLI 管理，请执行 ./run.sh minimax-login"
                                      "（即 mcode login）"}
        elif action in ("auto", "claim"):
            code, out = checkin(claim=True)
        elif action == "status":
            code, out = checkin(claim=False)
        else:
            code, out = 2, {"result": "ERROR",
                            "report": "未知命令：%s（可用：auto / status / claim）" % action}
    except Exception as e:
        code, out = 2, {"result": "ERROR",
                        "report": "脚本运行异常（%s: %s）" % (type(e).__name__, e)}
    emit(out)
    return code


if __name__ == "__main__":
    sys.exit(main())
