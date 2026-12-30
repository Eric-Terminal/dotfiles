#!/bin/bash
# 设计灵感是民航客机驾驶舱，安全目标是，即使有人获得了合法的 SSH 凭据，只要我正在使用 Mac，就有机会察觉并阻止他
# 修改了 /etc/ssh/sshd_config 的配置信息
# 文件最末尾这样写
# Match All
#     ForceCommand /Users/Eric/dotfiles/shell/ssh-access-gate.sh

# sudo visudo这样写
# eric ALL=(root) NOPASSWD: /sbin/pfctl -t sshguard -T add *
# eric ALL=(root) NOPASSWD: /sbin/pfctl -t sshguard -T delete *

# 获取客户端 IP 地址
REMOTE_IP=$(echo "${SSH_CLIENT}" | awk '{print $1}')

# 获取当前登录用户名并统一转为小写
CURRENT_USER=$(whoami | tr '[:upper:]' '[:lower:]')

# 非目标用户直接放行
if [[ "$CURRENT_USER" != "eric" ]]; then
    if [ -n "$SSH_ORIGINAL_COMMAND" ]; then
        exec "$SHELL" -c "$SSH_ORIGINAL_COMMAND"
    else
        exec "$SHELL" -l
    fi
    exit 0
fi

# 官方客户端查询远端地址时会在命令前加一段 sh -c。
mosh_command="(^|;[[:space:]]*)(/opt/homebrew/bin/)?mosh-server([[:space:]]+|$)"
mosh_start="${mosh_command}('new'|new)([[:space:]]|$)"

# 记录每次门禁判定时的耗时、本机锁屏与交互空闲状态；
# 将点击/滚轮/按键（input_idle）与纯光标移动（cursor_idle）拆开统计，避免 Amphetamine 等防休眠移鼠工具掩盖真实空闲时长。
# 日志失败不得阻断正常登录，且禁止向标准输出写入内容以免破坏 Mosh/SCP 等非交互协议。
log_gate_event() {
    local decision="$1" elapsed="${2:--}"
    local log_dir="${XDG_STATE_HOME:-$HOME/.local/state}/etos"
    local log_file="$log_dir/ssh-access-gate.log"
    local timestamp mode="command" screen_state="unknown" input_idle="-" cursor_idle="-"
    local console_info idle_pair parsed_input parsed_cursor idle_ns cmd_clean

    timestamp=$(date '+%Y-%m-%dT%H:%M:%S%z')
    if [[ "${SSH_ORIGINAL_COMMAND:-}" =~ $mosh_command ]]; then
        mode="mosh"
    elif [ -n "${SSH_TTY:-}" ]; then
        mode="interactive"
    fi

    if command -v ioreg >/dev/null 2>&1; then
        console_info=$(ioreg -n Root -d1 2>/dev/null)
        if [[ "$console_info" == *'"IOConsoleUsers"'* ]]; then
            if [[ "$console_info" == *'"CGSSessionScreenIsLocked"=Yes'* || "$console_info" == *'"CGSSessionScreenIsLocked" = Yes'* ]]; then
                screen_state="locked"
            else
                screen_state="unlocked"
            fi
        fi
    fi

    if command -v python3 >/dev/null 2>&1; then
        idle_pair=$(python3 -c '
import ctypes
cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
cg.CGEventSourceSecondsSinceLastEventType.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
cg.CGEventSourceSecondsSinceLastEventType.restype = ctypes.c_double
f = lambda t: cg.CGEventSourceSecondsSinceLastEventType(0, t)
inp = min(f(t) for t in (1, 3, 25, 22, 10, 12))
cur = f(5)
if inp >= 0 and cur >= 0:
    print(f"{int(inp)}s {int(cur)}s")
' 2>/dev/null)
        read -r parsed_input parsed_cursor <<< "$idle_pair"
        if [[ "$parsed_input" =~ ^[0-9]+s$ && "$parsed_cursor" =~ ^[0-9]+s$ ]]; then
            input_idle="$parsed_input"
            cursor_idle="$parsed_cursor"
        fi
    fi

    if [[ "$cursor_idle" == "-" ]] && command -v ioreg >/dev/null 2>&1; then
        idle_ns=$(ioreg -r -c IOHIDSystem -d1 2>/dev/null | awk '/"HIDIdleTime"/ {print $NF; exit}')
        if [[ "$idle_ns" =~ ^[0-9]+$ ]]; then
            cursor_idle="$(( idle_ns / 1000000000 ))s"
        fi
    fi

    cmd_clean=$(printf '%s' "${SSH_ORIGINAL_COMMAND:--}" | tr '\r\n\t' '   ')
    (
        umask 077
        mkdir -p "$log_dir" &&
            printf '%s\tdecision=%s\tuser=%s\tip=%s\telapsed=%s\tscreen=%s\tinput_idle=%s\tcursor_idle=%s\tmode=%s\tcmd=%s\n' \
                "$timestamp" "$decision" "$CURRENT_USER" "${REMOTE_IP:--}" "$elapsed" \
                "$screen_state" "$input_idle" "$cursor_idle" "$mode" "$cmd_clean" >> "$log_file"
    ) 2>/dev/null || true
}

start_session() {
    if [[ -z "$SSH_ORIGINAL_COMMAND" ]]; then
        exec "$SHELL" -l
    fi

    # sshd 的非登录 shell 不读 .zprofile。只为 mosh-server 补充 Homebrew 路径。
    if [[ "$SSH_ORIGINAL_COMMAND" =~ $mosh_command ]]; then
        export PATH="$PATH:/opt/homebrew/bin"

        # 无伪终端的 SSH 连接可能不出现在 last 中。只记录最近一次放行的会话启动请求。
        if [[ "$1" == remote && "$SSH_ORIGINAL_COMMAND" =~ $mosh_start ]]; then
            local cache_dir="${XDG_CACHE_HOME:-$HOME/.cache}" pending
            if mkdir -p "$cache_dir" && pending=$(mktemp "$cache_dir/etos-mosh-login.XXXXXX"); then
                printf '%s\n' "$REMOTE_IP" > "$pending" && mv -f "$pending" "$cache_dir/etos-mosh-login"
            fi
        fi
    fi
    exec "$SHELL" -c "$SSH_ORIGINAL_COMMAND"
}

# 回环地址白名单放行
if [[ "$REMOTE_IP" == "127.0.0.1" || "$REMOTE_IP" == "::1" ]]; then
    log_gate_event "LOCAL_ALLOW" "0s"
    start_session local
fi

# 由每次连接独立的 osascript 进程自身承载模态窗口，禁止委托给常驻单例 System Events：
# 避免断线重连或并发连接在单例进程内形成嵌套模态栈，导致旧定时器提前关闭新弹窗并留下永不超时的僵尸窗口。
AS_SCRIPT=$(cat <<EOF
try
    activate
    set dialogResult to display dialog "SSH 登录请求：\n\n身份: $CURRENT_USER\n来源 IP: $REMOTE_IP\n\n是否允许连接？\n(30秒无响应将自动放行)" buttons {"DENY", "ALLOW"} default button "ALLOW" cancel button "DENY" giving up after 30 with title "SSH 访问控制" with icon caution

    if gave up of dialogResult is true then
        return "TIMEOUT_ALLOW"
    else if button returned of dialogResult is "ALLOW" then
        return "MANUAL_ALLOW"
    else
        return "MANUAL_DENY"
    end if
on error errMsg number errNum
    if errNum is -128 then
        return "MANUAL_DENY"
    else
        return "ERROR_ALLOW"
    end if
end try
EOF
)

# 异步执行弹窗逻辑并保存结果到临时文件
GATE_START=$SECONDS
GATE_HANDLED=0
TMP_FILE=$(mktemp "${TMPDIR:-/tmp}/ssh-gate.XXXXXX")

# 客户端在审批完成前断开时，直接终止持有窗口的 osascript 子进程，确保桌面弹窗随连接立即销毁。
cleanup_gate() {
    local exit_code=$?
    if [[ "$GATE_HANDLED" -eq 0 ]]; then
        if [[ -n "${AS_PID:-}" ]] && kill -0 "$AS_PID" 2>/dev/null; then
            kill "$AS_PID" 2>/dev/null
            wait "$AS_PID" 2>/dev/null
        fi
        log_gate_event "CLIENT_ABORT" "$(( SECONDS - GATE_START ))s"
    fi
    [[ -n "${TMP_FILE:-}" ]] && rm -f "$TMP_FILE"
    exit "$exit_code"
}
trap cleanup_gate EXIT HUP INT TERM

osascript -e "$AS_SCRIPT" > "$TMP_FILE" &
AS_PID=$!

# 交互式会话动态倒计时
if [ -n "$SSH_TTY" ]; then
    # 隐藏光标
    tput civis
    redraw=''
    line_end=''
    # Mosh 按行转发 SSH 输出，每秒换行才能在审批期间看到倒计时。
    if [[ "$SSH_ORIGINAL_COMMAND" =~ $mosh_start ]]; then
        line_end=$'\n'
    fi

    for (( i=30; i>0; i-- )); do
        # 检查弹窗进程是否已经结束
        if ! kill -0 $AS_PID 2>/dev/null; then
            break
        fi

        # 留出最后一列，避免终端自动折行后将倒计时滚入历史记录。
        columns=$(tput cols)
        printf -v remaining '%2ds' "$i"
        for countdown in \
            "Authentication successful. Waiting for host authorization (timeout in $remaining)..." \
            "Waiting for host authorization ($remaining)" \
            "Awaiting approval ($remaining)" \
            "Waiting $remaining" "$remaining"; do
            (( ${#countdown} < columns )) && break
        done

        printf '%s\r\033[K%s%s' "$redraw" "$countdown" "$line_end"
        [[ -n "$line_end" ]] && redraw=$'\033[A'
        sleep 1
    done

    # 兜底等待：弥补 osascript 启动延迟带来的时间差
    wait $AS_PID 2>/dev/null

    [[ -n "$redraw" ]] || echo ""
    tput cnorm
else
    # 非交互式环境等待进程结束
    wait $AS_PID
fi

# 获取最终结果并清理临时文件（exec 不会触发 EXIT trap，须在此显式清理并解除 trap）
GATE_ELAPSED="$(( SECONDS - GATE_START ))s"
RESULT=$(cat "$TMP_FILE")
GATE_HANDLED=1
rm -f "$TMP_FILE"
trap - EXIT HUP INT TERM

case "$RESULT" in
    ALLOW|MANUAL_ALLOW)
        DECISION="MANUAL_ALLOW"
        ALLOW_ACCESS=1
        ;;
    TIMEOUT_ALLOW|ERROR_ALLOW)
        DECISION="$RESULT"
        ALLOW_ACCESS=1
        ;;
    DENY|MANUAL_DENY)
        DECISION="MANUAL_DENY"
        ALLOW_ACCESS=0
        ;;
    *)
        DECISION="ABORT_DENY"
        ALLOW_ACCESS=0
        ;;
esac

log_gate_event "$DECISION" "$GATE_ELAPSED"

if [[ "$ALLOW_ACCESS" -eq 1 ]]; then

    # 放行逻辑
    if [ -n "$SSH_TTY" ]; then
        # 清理 TTY 缓冲区残留输入 (兼容 macOS Bash 3.2)
        while read -r -t 1 -n 10000; do :; done
        echo "Access granted."
    fi

    start_session remote
else

    # 拒绝与封禁逻辑
    if [ -n "$SSH_TTY" ]; then
        echo "Access denied by host. Connection closed."
    fi

    if [[ -n "$REMOTE_IP" ]]; then
        # 同步执行拉黑
        sudo /sbin/pfctl -t sshguard -T add "$REMOTE_IP" >/dev/null 2>&1

        # 开启作业控制 (Monitor mode)，强制分配独立的进程组 ID (PGID)
        # 从而避开 sshd 会话退出时对原进程组发送的 SIGKILL
        set -m
        (
            sleep 300
            sudo /sbin/pfctl -t sshguard -T delete "$REMOTE_IP"
        ) </dev/null >/dev/null 2>&1 &
        set +m
        disown
    fi

    exit 1
fi
