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
    start_session local
fi

# AppleScript 弹窗认证逻辑
AS_SCRIPT=$(cat <<EOF
try
    tell application "System Events"
        activate
        set dialogResult to display dialog "SSH 登录请求：\n\n身份: $CURRENT_USER\n来源 IP: $REMOTE_IP\n\n是否允许连接？\n(30秒无响应将自动放行)" buttons {"DENY", "ALLOW"} default button "ALLOW" cancel button "DENY" giving up after 30 with title "SSH 访问控制" with icon caution

        if gave up of dialogResult is true then
            return "ALLOW"
        else
            return button returned of dialogResult
        end if
    end tell
on error errMsg number errNum
    if errNum is -128 then
        return "DENY"
    else
        return "ALLOW"
    end if
end try
EOF
)

# 异步执行弹窗逻辑并保存结果到临时文件
TMP_FILE=$(mktemp /tmp/ssh-gate.XXXXXX)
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

# 获取最终结果并清理临时文件
RESULT=$(cat "$TMP_FILE")
rm -f "$TMP_FILE"

if [[ "$RESULT" == "ALLOW" ]]; then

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
