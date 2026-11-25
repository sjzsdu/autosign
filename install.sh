#!/bin/bash
## autosign 新电脑一键安装：macOS / Debian / Ubuntu / Fedora / RHEL
## 安装客户端与签到依赖，逐项引导登录，配置定时任务并立即签到一次。
## 用法：./install.sh

set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUN_SH="$SCRIPT_DIR/run.sh"
VENV="$SCRIPT_DIR/.venv"
LOG_DIR="$SCRIPT_DIR/logs"
OS="$(uname -s)"
ARCH="$(uname -m)"
WORK_DIR="$(mktemp -d)"
MOUNT_DIR=""
PKG=""
TOOLS=(trae qoder codebuddy doubao minimax huawei xfyun)
SELECTED_TOOLS=()

# 华为云码道 CodeArts IDE（官方 deb / macOS zip；版本随官网更新，可用环境变量覆盖）
CODEARTS_IDE_MAC_ZIP="${CODEARTS_IDE_MAC_ZIP:-https://cnnorth4-cloudide-marketplace.obs.cn-north-4.myhuaweicloud.com/codearts/ai/latest/codearts-agent-26.11.100.zip}"
CODEARTS_IDE_LINUX_X64_DEB="${CODEARTS_IDE_LINUX_X64_DEB:-https://codearts-agent-obs-cdn.huaweicloud.com/codearts/ai/latest/codearts-agent-linux-x64-26.11.100-39f41d5.deb}"
CODEARTS_IDE_LINUX_ARM64_DEB="${CODEARTS_IDE_LINUX_ARM64_DEB:-https://codearts-agent-obs-cdn.huaweicloud.com/codearts/ai/latest/codearts-agent-linux-arm64-26.11.100-39f41d5.deb}"
# 讯飞 AStudio 只发布 macOS(Apple Silicon) 和 Windows 版，官方下载地址走版本接口
ASTUDIO_RELEASE_API="${ASTUDIO_RELEASE_API:-https://agent.xfyun.cn/xingchen-studio/client/releases/latest}"

say()  { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }
ok()   { printf '\033[1;32m[OK]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[跳过]\033[0m %s\n' "$*" >&2; }
err()  { printf '\033[1;31m[错误]\033[0m %s\n' "$*" >&2; }

cleanup() {
    if [ -n "$MOUNT_DIR" ] && [ "$OS" = "Darwin" ]; then
        hdiutil detach "$MOUNT_DIR" >/dev/null 2>&1 || true
    fi
    rm -rf "$WORK_DIR"
}
trap cleanup EXIT

need_sudo() {
    if ! command -v sudo >/dev/null 2>&1; then
        err "安装系统软件需要 sudo，请先配置管理员权限"
        exit 1
    fi
}

run_root() {
    sudo "$@"
}

tool_label() {
    case "$1" in
        trae) echo "TRAE CN" ;;
        qoder) echo "Qoder CN" ;;
        codebuddy) echo "CodeBuddy" ;;
        doubao) echo "豆包" ;;
        minimax) echo "MiniMax Code" ;;
        huawei) echo "华为码道 CodeArts" ;;
        xfyun) echo "讯飞 AStudio" ;;
    esac
}

select_tools() {
    if [ ! -t 0 ]; then
        SELECTED_TOOLS=("${TOOLS[@]}")
        return
    fi
    say "选择要安装并登录的平台"
    local i
    for i in "${!TOOLS[@]}"; do
        printf '  %d) %s\n' "$((i + 1))" "$(tool_label "${TOOLS[$i]}")"
    done
    printf '直接回车 = 全部；输入编号（逗号分隔）= 仅安装所选；输入 n = 只装依赖和定时任务\n选择：'
    local reply
    read -r reply || true
    case "$reply" in
        ""|全部|all|ALL)
            SELECTED_TOOLS=("${TOOLS[@]}")
            ;;
        n|N|none)
            SELECTED_TOOLS=()
            ;;
        *)
            SELECTED_TOOLS=()
            local n
            for n in $(printf '%s' "$reply" | tr ',' ' '); do
                case "$n" in
                    1|2|3|4|5|6|7) SELECTED_TOOLS+=("${TOOLS[$((n - 1))]}") ;;
                    *) warn "忽略无效编号：$n" ;;
                esac
            done
            ;;
    esac
    printf '已选择：'
    if [ ${#SELECTED_TOOLS[@]} -eq 0 ]; then
        printf '无\n'
    else
        local t
        for t in "${SELECTED_TOOLS[@]}"; do
            printf '%s ' "$(tool_label "$t")"
        done
        printf '\n'
    fi
}

is_selected() {
    local t
    for t in "${SELECTED_TOOLS[@]}"; do
        [ "$t" = "$1" ] && return 0
    done
    return 1
}

install_homebrew() {
    if command -v brew >/dev/null 2>&1; then
        return
    fi
    say "安装 Homebrew"
    NONINTERACTIVE=1 /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
    if [ -x /opt/homebrew/bin/brew ]; then
        eval "$(/opt/homebrew/bin/brew shellenv)"
    elif [ -x /usr/local/bin/brew ]; then
        eval "$(/usr/local/bin/brew shellenv)"
    else
        err "Homebrew 安装后仍找不到 brew，请按安装输出配置 PATH 后重试"
        exit 1
    fi
}

install_cask() {
    local cask="$1"
    if brew list --cask "$cask" >/dev/null 2>&1; then
        ok "已安装 $cask"
    else
        brew install --cask "$cask"
    fi
}

install_qoder_mac() {
    if [ -d "/Applications/Qoder CN.app" ] || [ -d "/Applications/Qoder.app" ]; then
        ok "已安装 Qoder CN"
        return
    fi

    local image_arch url image app_source
    case "$ARCH" in
        arm64) image_arch="arm64" ;;
        x86_64) image_arch="x64" ;;
        *) err "Qoder CN 不支持当前 Mac 架构：$ARCH"; exit 1 ;;
    esac
    url="https://qoder-ide-cn.oss-cn-hangzhou.aliyuncs.com/qoder/release/lastest/Qoder-CN-IDE-darwin-${image_arch}.dmg"
    image="$WORK_DIR/qoder-cn.dmg"
    MOUNT_DIR="$WORK_DIR/qoder-mount"

    say "下载并安装 Qoder CN"
    curl -fL --retry 3 --progress-bar -o "$image" "$url"
    mkdir -p "$MOUNT_DIR"
    hdiutil attach -nobrowse -readonly -mountpoint "$MOUNT_DIR" "$image" >/dev/null
    app_source="$(find "$MOUNT_DIR" -maxdepth 3 -type d -name 'Qoder*.app' -print -quit)"
    if [ -z "$app_source" ]; then
        err "Qoder 安装镜像中没有找到应用"
        exit 1
    fi
    ditto "$app_source" "/Applications/$(basename "$app_source")"
    hdiutil detach "$MOUNT_DIR" >/dev/null
    MOUNT_DIR=""
}

install_codearts_mac() {
    if [ -d "/Applications/CodeArts.app" ] || [ -d "/Applications/CodeArts Agent.app" ]; then
        ok "已安装华为码道 CodeArts"
        return
    fi
    if [ "$ARCH" != "arm64" ]; then
        warn "华为码道 CodeArts 官方只提供 Apple Silicon 安装包，当前架构 $ARCH 请改用官方 CLI："
        warn "curl -fsSL https://cnnorth4-cloudide-marketplace.obs.cn-north-4.myhuaweicloud.com/codearts/cli_tui/install_script/install.sh | bash"
        return
    fi
    local zip="$WORK_DIR/codearts-ide.zip"
    say "下载并安装华为码道 CodeArts IDE"
    curl -fL --retry 3 --progress-bar -o "$zip" "$CODEARTS_IDE_MAC_ZIP"
    mkdir -p "$WORK_DIR/codearts-mac"
    unzip -q "$zip" -d "$WORK_DIR/codearts-mac"
    local app
    app="$(find "$WORK_DIR/codearts-mac" -maxdepth 3 -type d -name '*.app' -print -quit)"
    if [ -z "$app" ]; then
        err "CodeArts 安装包中没有找到 .app"
        exit 1
    fi
    ditto "$app" "/Applications/$(basename "$app")"
    xattr -dr com.apple.quarantine "/Applications/$(basename "$app")" 2>/dev/null || true
    ok "已安装 $(basename "$app")"
}

install_codearts_linux() {
    if dpkg-query -W -f='${Status}' codearts-agent 2>/dev/null | grep -q "install ok installed"; then
        ok "已安装华为码道 CodeArts"
        return
    fi
    if [ "$PKG" != "apt" ]; then
        warn "华为码道只为 Linux 提供 deb 包，当前包管理器 $PKG 请手动安装或改用官方 CLI"
        return
    fi
    case "$ARCH" in
        x86_64) install_linux_package "codearts-agent.deb" "$CODEARTS_IDE_LINUX_X64_DEB" ;;
        aarch64|arm64) install_linux_package "codearts-agent.deb" "$CODEARTS_IDE_LINUX_ARM64_DEB" ;;
        *) warn "华为码道没有当前架构的 Linux 安装包：$ARCH"; return ;;
    esac
}

astudio_download_url() {
    local platform="$1"
    curl -fsSL --retry 3 "$ASTUDIO_RELEASE_API" | python3 -c '
import json, sys
platform = sys.argv[1]
data = json.load(sys.stdin).get("data") or []
for item in data:
    if item.get("platform") == platform:
        print(item.get("downloadUrl", ""))
        break
' "$platform"
}

install_astudio_mac() {
    if [ -d "/Applications/AStudio.app" ]; then
        ok "已安装讯飞 AStudio"
        return
    fi
    if [ "$ARCH" != "arm64" ]; then
        warn "讯飞 AStudio 客户端只支持 Apple Silicon，当前架构 $ARCH 请改用网页版 https://agent.xfyun.cn"
        return
    fi
    local url image
    url="$(astudio_download_url mac || true)"
    if [ -z "$url" ]; then
        warn "未能获取 AStudio 下载地址，请手动下载：https://agent.xfyun.cn/studio-download"
        return
    fi
    image="$WORK_DIR/astudio.dmg"
    MOUNT_DIR="$WORK_DIR/astudio-mount"
    say "下载并安装讯飞 AStudio"
    curl -fL --retry 3 --progress-bar -o "$image" "$url"
    mkdir -p "$MOUNT_DIR"
    hdiutil attach -nobrowse -readonly -mountpoint "$MOUNT_DIR" "$image" >/dev/null
    local app_source
    app_source="$(find "$MOUNT_DIR" -maxdepth 3 -type d -name 'AStudio.app' -print -quit)"
    if [ -z "$app_source" ]; then
        err "AStudio 安装镜像中没有找到应用"
        exit 1
    fi
    ditto "$app_source" "/Applications/AStudio.app"
    hdiutil detach "$MOUNT_DIR" >/dev/null
    MOUNT_DIR=""
    xattr -dr com.apple.quarantine "/Applications/AStudio.app" 2>/dev/null || true
    ok "已安装 AStudio"
}

install_mac() {
    install_homebrew
    say "安装 Python、OpenSSL 和所选桌面客户端"
    brew install python3 openssl
    if is_selected trae; then install_cask trae-cn; else ok "跳过 TRAE CN"; fi
    if is_selected codebuddy; then install_cask codebuddy-cn; else ok "跳过 CodeBuddy"; fi
    if is_selected doubao; then install_cask doubao; else ok "跳过豆包"; fi
    if is_selected qoder; then install_qoder_mac; else ok "跳过 Qoder CN"; fi
    if is_selected huawei; then install_codearts_mac; else ok "跳过华为码道 CodeArts"; fi
    if is_selected xfyun; then install_astudio_mac; else ok "跳过讯飞 AStudio"; fi
}

install_linux_deps() {
    need_sudo
    say "安装 Python、OpenSSL、libsecret、cron 等系统依赖"
    case "$PKG" in
        apt)
            run_root apt-get update
            run_root apt-get install -y \
                python3 python3-venv python3-pip openssl curl ca-certificates \
                cron util-linux libsecret-1-0 libsecret-tools gnome-keyring
            ;;
        dnf|yum)
            run_root "$PKG" install -y \
                python3 python3-pip openssl curl ca-certificates \
                cronie util-linux libsecret libsecret-tools gnome-keyring
            ;;
    esac
}

trae_release_version() {
    if [ -n "${TRAE_RELEASE_VERSION:-}" ]; then
        printf '%s\n' "$TRAE_RELEASE_VERSION"
        return
    fi
    curl -fsSL --retry 3 https://formulae.brew.sh/api/cask/trae-cn.json |
        python3 -c 'import json,sys; print(json.load(sys.stdin)["version"])'
}

install_linux_package() {
    local name="$1" url="$2" file="$WORK_DIR/$1"
    say "下载并安装 $name"
    curl -fL --retry 3 --progress-bar -o "$file" "$url"
    case "$PKG" in
        apt) run_root apt-get install -y "$file" ;;
        dnf|yum) run_root "$PKG" install -y "$file" ;;
    esac
}

install_linux_clients() {
    if is_selected trae; then
        install_trae_linux
    else
        ok "跳过 TRAE CN"
    fi

    if is_selected qoder; then
        install_qoder_linux
    else
        ok "跳过 Qoder CN"
    fi
}

install_trae_linux() {
    local version trae_arch
    case "$ARCH" in
        x86_64) trae_arch="x64" ;;
        aarch64|arm64) trae_arch="arm64" ;;
        *) err "TRAE CN 不支持当前 Linux 架构：$ARCH"; exit 1 ;;
    esac

    if command -v trae-cn >/dev/null 2>&1 || [ -f /usr/share/trae-cn/resources/app/product.json ]; then
        ok "已安装 TRAE CN"
        return
    fi
    version="$(trae_release_version)"
    install_linux_package "trae-cn.$([ "$PKG" = apt ] && printf deb || printf rpm)" \
        "https://lf-cdn.trae.com.cn/obj/trae-com-cn/pkg/app/releases/stable/${version}/linux/TRAE_CN-linux-${trae_arch}.$([ "$PKG" = apt ] && printf deb || printf rpm)"
}

install_qoder_linux() {
    local qoder_url
    if command -v qoder-cn >/dev/null 2>&1 || command -v qoder >/dev/null 2>&1; then
        ok "已安装 Qoder CN"
        return
    fi
    if [ "$PKG" = "apt" ]; then
        case "$ARCH" in
            x86_64) qoder_url="https://qoder-app.oss-cn-beijing.aliyuncs.com/qoder-app/releases/latest/Qoder-CN-linux-amd64.deb" ;;
            aarch64|arm64) qoder_url="https://static.qoder.com.cn/qoder-app/releases/latest/Qoder-CN-linux-arm64.deb" ;;
            loongarch64) qoder_url="https://static.qoder.com.cn/qoder-app/releases/latest/Qoder-CN-linux-loongarch64.deb" ;;
            *) err "Qoder CN 不支持当前 Linux 架构：$ARCH"; exit 1 ;;
        esac
    else
        case "$ARCH" in
            x86_64) qoder_url="https://qoder-app.oss-cn-beijing.aliyuncs.com/qoder-app/releases/latest/Qoder-CN-linux-x86_64.rpm" ;;
            aarch64|arm64) qoder_url="https://static.qoder.com.cn/qoder-app/releases/latest/Qoder-CN-linux-aarch64.rpm" ;;
            *) err "Qoder CN 没有当前架构的 RPM 包：$ARCH"; exit 1 ;;
        esac
    fi
    install_linux_package "qoder-cn.$([ "$PKG" = apt ] && printf deb || printf rpm)" "$qoder_url"
}

install_codebuddy_linux() {
    if ! is_selected codebuddy; then
        ok "跳过 CodeBuddy"
        return
    fi
    local cli
    cli="$(command -v trae-cn 2>/dev/null || true)"
    if [ -z "$cli" ] && [ -x /usr/share/trae-cn/bin/trae-cn ]; then
        cli="/usr/share/trae-cn/bin/trae-cn"
    fi
    if [ -z "$cli" ]; then
        warn "找不到 trae-cn CLI，请在 TRAE 扩展市场手动安装 Tencent-Cloud.coding-copilot"
        return
    fi
    say "在 TRAE 中安装 CodeBuddy 插件"
    if ! "$cli" --install-extension Tencent-Cloud.coding-copilot --force; then
        warn "插件自动安装失败，请在 TRAE 扩展市场手动安装 CodeBuddy（Tencent-Cloud.coding-copilot）"
    fi
}

install_linux() {
    if [ -r /etc/os-release ]; then
        # shellcheck disable=SC1091
        . /etc/os-release
    fi
    local ids="${ID:-} ${ID_LIKE:-}"
    if command -v apt-get >/dev/null 2>&1 && [[ "$ids" =~ (debian|ubuntu) ]]; then
        PKG="apt"
    elif command -v dnf >/dev/null 2>&1 && [[ "$ids" =~ (fedora|rhel|centos) ]]; then
        PKG="dnf"
    elif command -v yum >/dev/null 2>&1 && [[ "$ids" =~ (fedora|rhel|centos) ]]; then
        PKG="yum"
    else
        err "暂支持 Debian/Ubuntu（apt）和 Fedora/RHEL（dnf/yum），当前系统：${PRETTY_NAME:-未知}"
        exit 1
    fi
    install_linux_deps
    install_linux_clients
    install_codebuddy_linux
    if is_selected huawei; then
        install_codearts_linux
    else
        ok "跳过华为码道 CodeArts"
    fi
    if is_selected xfyun; then
        warn "讯飞 AStudio 只提供 macOS(Apple Silicon) 和 Windows 客户端，Linux 请直接用网页版 https://agent.xfyun.cn 登录签到"
    else
        ok "跳过讯飞 AStudio"
    fi
    if is_selected doubao; then
        say "豆包签到使用 Playwright Chromium，无需 Linux 豆包桌面端"
    else
        ok "跳过豆包"
    fi
}

install_minimax() {
    if ! is_selected minimax; then
        ok "跳过 MiniMax Code"
        return
    fi
    if command -v mcode >/dev/null 2>&1 || [ -x "$HOME/.minimax-code/bin/mcode" ]; then
        ok "已安装 MiniMax Code CLI"
    else
        say "安装 MiniMax Code CLI"
        curl -fsSL --retry 3 https://filecdn.minimax.chat/public/install.sh | bash
    fi
    export PATH="$HOME/.minimax-code/bin:$PATH"
}

playwright_needed() {
    is_selected doubao || is_selected huawei || is_selected xfyun
}

install_python_deps() {
    if ! playwright_needed; then
        ok "所选平台都不需要浏览器自动化，跳过 Playwright 环境"
        return
    fi
    say "配置 Playwright 虚拟环境和 Chromium"
    python3 -m venv "$VENV"
    "$VENV/bin/python" -m pip install --upgrade pip
    "$VENV/bin/python" -m pip install -r "$SCRIPT_DIR/requirements.txt"
    if [ "$OS" = "Linux" ]; then
        if ! "$VENV/bin/python" -m playwright install --with-deps chromium; then
            warn "Playwright 系统依赖自动安装失败，尝试仅安装 Chromium"
            "$VENV/bin/python" -m playwright install chromium
        fi
    else
        "$VENV/bin/python" -m playwright install chromium
    fi
}

trae_logged_in() {
    local f
    for f in \
        "$HOME/.config/Trae CN/User/globalStorage/storage.json" \
        "$HOME/.config/TRAE SOLO CN/User/globalStorage/storage.json" \
        "$HOME/Library/Application Support/Trae CN/User/globalStorage/storage.json" \
        "$HOME/Library/Application Support/TRAE SOLO CN/User/globalStorage/storage.json"; do
        [ -f "$f" ] && grep -q 'iCubeAuthInfo://icube.cloudide' "$f" && return 0
    done
    return 1
}

qoder_logged_in() {
    [ -s "$HOME/.config/com.qodercn.app.stable/auth.v1.dat" ] ||
        [ -s "$HOME/Library/Application Support/com.qodercn.app.stable/auth.v1.dat" ]
}

codebuddy_logged_in() {
    local f
    for f in \
        "$HOME/.config/CodeBuddyExtension/Data/Public/auth/Tencent-Cloud.coding-copilot.info" \
        "$HOME/Library/Application Support/CodeBuddyExtension/Data/Public/auth/Tencent-Cloud.coding-copilot.info"; do
        [ -f "$f" ] && grep -q 'accessToken' "$f" && return 0
    done
    return 1
}

launch_app() {
    case "$1" in
        trae)
            if [ "$OS" = "Darwin" ]; then open -a "Trae CN"; else nohup trae-cn >"$LOG_DIR/trae-login.out" 2>&1 & fi
            ;;
        qoder)
            if [ "$OS" = "Darwin" ]; then
                open -a "Qoder CN" 2>/dev/null || open -a "Qoder"
            else
                if command -v qoder-cn >/dev/null 2>&1; then
                    nohup qoder-cn >"$LOG_DIR/qoder-login.out" 2>&1 &
                else
                    nohup qoder >"$LOG_DIR/qoder-login.out" 2>&1 &
                fi
            fi
            ;;
        codebuddy)
            if [ "$OS" = "Darwin" ]; then
                open -a "CodeBuddy CN" 2>/dev/null || open -a "CodeBuddy"
            else
                nohup trae-cn >"$LOG_DIR/codebuddy-login.out" 2>&1 &
            fi
            ;;
    esac
}

confirm_login() {
    local reply
    printf '现在打开并登录 %s？[Y/n] ' "$1"
    read -r reply
    [[ ! "$reply" =~ ^([nN]|[nN][oO])$ ]]
}

desktop_login() {
    local key="$1" name="$2" check="$3" hint="$4"
    if "$check"; then
        ok "$name 已有登录态"
        return
    fi
    confirm_login "$name" || { warn "$name 未登录，之后可重新运行 install.sh"; return; }
    say "$hint"
    if ! launch_app "$key"; then
        warn "$name 启动失败，请手动打开客户端"
    fi
    printf '\n登录完成后回到终端按回车继续（直接回车会检查登录态）…'
    read -r _
    if "$check"; then
        ok "$name 登录态已就绪"
    else
        warn "仍未检测到 $name 登录态；可重新运行 install.sh 继续"
    fi
}

interactive_logins() {
    if [ ! -t 0 ]; then
        warn "当前不是交互终端，跳过登录；请在桌面终端重新运行 ./install.sh"
        return
    fi
    if [ "$OS" = "Linux" ] && [ -z "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then
        warn "未检测到图形桌面，跳过客户端登录；签到定时任务仍会安装"
        return
    fi

    if is_selected trae; then desktop_login trae "TRAE CN" trae_logged_in "请在 TRAE 窗口中完成账号登录"; fi
    if is_selected qoder; then desktop_login qoder "Qoder CN" qoder_logged_in "请在 Qoder 窗口中完成账号登录，并解锁系统钥匙串"; fi
    if is_selected codebuddy; then
        desktop_login codebuddy "CodeBuddy" codebuddy_logged_in \
            "$([ "$OS" = "Darwin" ] && printf '请在 CodeBuddy IDE 中完成账号登录' || printf '请在 TRAE 的 CodeBuddy 插件中完成账号登录')"
    fi

    if is_selected doubao; then
        if [ -s "$HOME/.cache/autosign/doubao.state.json" ]; then
            ok "豆包已有登录态"
        elif confirm_login "豆包（浏览器扫码）"; then
            if ! "$RUN_SH" doubao-login; then
                warn "豆包登录未完成，之后运行 ./run.sh doubao-login 重试"
            fi
        fi
    fi

    if is_selected minimax; then
        if compgen -G "$HOME/.minimax/auth/*/*/*/auth.json" >/dev/null; then
            ok "MiniMax Code 已有登录态"
        elif confirm_login "MiniMax Code"; then
            if ! "$RUN_SH" minimax-login; then
                warn "MiniMax 登录未完成，之后运行 ./run.sh minimax-login 重试"
            fi
        fi
    fi

    if is_selected huawei; then
        if [ -s "$HOME/.cache/autosign/huawei_codearts.state.json" ]; then
            ok "华为码道已有登录态"
        elif confirm_login "华为码道（浏览器登录华为云账号）"; then
            if ! "$RUN_SH" huawei-login; then
                warn "华为码道登录未完成，之后运行 ./run.sh huawei-login 重试"
            fi
        fi
    fi

    if is_selected xfyun; then
        if [ -s "$HOME/.cache/autosign/xfyun_astudio.state.json" ]; then
            ok "讯飞 AStudio 已有登录态"
        elif confirm_login "讯飞 AStudio（浏览器登录讯飞账号）"; then
            if ! "$RUN_SH" xfyun-login; then
                warn "讯飞 AStudio 登录未完成，之后运行 ./run.sh xfyun-login 重试"
            fi
        fi
    fi
}

install_launch_agent() {
    local plist="$HOME/Library/LaunchAgents/com.juzhongsun.autosign.plist"
    mkdir -p "$(dirname "$plist")" "$LOG_DIR"
    python3 - "$plist" "$RUN_SH" "$LOG_DIR" <<'PY'
import plistlib
import sys

plist, run_sh, log_dir = sys.argv[1:]
data = {
    "Label": "com.juzhongsun.autosign",
    "ProgramArguments": ["/bin/bash", run_sh, "run"],
    "EnvironmentVariables": {
        "QODER_ALLOW_OFFLINE": "1",
        "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
    },
    "StartCalendarInterval": [
        {"Hour": 9, "Minute": 7},
        {"Hour": 15, "Minute": 7},
        {"Hour": 21, "Minute": 7},
    ],
    "StandardOutPath": log_dir + "/launchd.out",
    "StandardErrorPath": log_dir + "/launchd.err",
}
with open(plist, "wb") as f:
    plistlib.dump(data, f)
PY
    launchctl bootout "gui/$(id -u)/com.juzhongsun.autosign" >/dev/null 2>&1 || true
    launchctl bootstrap "gui/$(id -u)" "$plist"
    ok "已启用 macOS LaunchAgent：每天 09:07 / 15:07 / 21:07"
}

install_scheduler() {
    say "安装每日自动签到任务"
    if [ "$OS" = "Darwin" ]; then
        install_launch_agent
    else
        if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
            if [ "$PKG" = "apt" ]; then
                run_root systemctl enable --now cron
            else
                run_root systemctl enable --now crond
            fi
        fi
        "$RUN_SH" install-cron
    fi
}

main() {
    if [ "${EUID:-$(id -u)}" -eq 0 ]; then
        err "请用日常账号运行，不要用 root；登录态需要保存在你的用户目录"
        exit 1
    fi
    if [ ! -x "$RUN_SH" ]; then
        chmod +x "$RUN_SH"
    fi
    mkdir -p "$LOG_DIR"

    say "检测到系统：$OS $ARCH"
    say "支持平台：macOS、Debian/Ubuntu、Fedora/RHEL；Windows 需要带图形桌面的 WSL2 Ubuntu；其它 Linux 发行版可先按官方包手动安装客户端"
    select_tools
    case "$OS" in
        Darwin) install_mac ;;
        Linux) install_linux ;;
        *) err "暂不支持 $OS；Windows 请在带图形桌面的 WSL2 Ubuntu 中运行"; exit 1 ;;
    esac

    install_minimax
    install_python_deps
    interactive_logins
    install_scheduler

    say "立即执行一次签到"
    if QODER_ALLOW_OFFLINE=1 "$RUN_SH" run; then
        ok "安装、登录和首次签到均已完成"
    else
        warn "安装与定时任务已完成，但仍有签到项失败；查看 ./run.sh log 50 检查登录态或网络"
    fi

    say "各平台当前积分"
    "$RUN_SH" credits || true

    printf '\n以后手动签到：%s/run.sh\n查看积分：%s/run.sh credits\n查看状态：%s/run.sh status\n' "$SCRIPT_DIR" "$SCRIPT_DIR" "$SCRIPT_DIR"
}

main "$@"
