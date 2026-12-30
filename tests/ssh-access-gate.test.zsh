#!/bin/zsh

set -euo pipefail

repo=${0:A:h:h}
temp_dir=$(mktemp -d)
trap 'rm -rf "$temp_dir"' EXIT
mkdir "$temp_dir/bin" "$temp_dir/tmp"
pending="$temp_dir/cache/etos-mosh-login"
gate_log="$temp_dir/.local/state/etos/ssh-access-gate.log"

# 不弹真实窗口、不改防火墙，也不启动实际的 UDP 服务。
cat > "$temp_dir/bin/osascript" <<'EOF'
#!/bin/sh
case "$*" in
  *"System Events"*)
    echo "禁止委托给单例 System Events，以免并发嵌套模态栈错位" >&2
    exit 2
    ;;
esac
if [ -n "${OSASCRIPT_PID_FILE:-}" ]; then
  echo "$$" > "$OSASCRIPT_PID_FILE"
fi
if [ -n "$SSH_TTY" ]; then
  # 门禁里的 sleep 已被替换，让弹窗保持到倒计时输出之后。
  /bin/sleep "${OSASCRIPT_HOLD_SEC:-1}"
  touch "$HOME/answered-$COLUMNS"
fi
echo "$REPLY_FOR_TEST"
EOF
cat > "$temp_dir/bin/mosh-server" <<'EOF'
#!/bin/sh
echo "$PATH" > "$HOME/started"
EOF
printf '#!/bin/sh\necho Eric\n' > "$temp_dir/bin/whoami"
printf '#!/bin/sh\nexit 0\n' > "$temp_dir/bin/sudo"
printf '#!/bin/sh\nexit 0\n' > "$temp_dir/bin/sleep"
cat > "$temp_dir/bin/ioreg" <<'EOF'
#!/bin/sh
if [ "$1" = "-n" ]; then
  if [ "${MOCK_SCREEN_LOCKED:-0}" = "1" ]; then
    echo '  "IOConsoleUsers" = ({"kCGSSessionUserNameKey"="Eric","CGSSessionScreenIsLocked"=Yes})'
  else
    echo '  "IOConsoleUsers" = ({"kCGSSessionUserNameKey"="Eric"})'
  fi
elif [ "$1" = "-r" ]; then
  echo "  \"HIDIdleTime\" = ${MOCK_HID_IDLE_NS:-12000000000}"
fi
EOF
cat > "$temp_dir/bin/python3" <<'EOF'
#!/bin/sh
echo "${MOCK_INPUT_IDLE_SEC:-3600}s ${MOCK_CURSOR_IDLE_SEC:-12}s"
EOF
chmod +x "$temp_dir"/bin/*

gate() {
  env -i HOME="$temp_dir" XDG_CACHE_HOME="$temp_dir/cache" TMPDIR="$temp_dir/tmp" SHELL=/bin/zsh \
    MOCK_SCREEN_LOCKED="${MOCK_SCREEN_LOCKED:-0}" MOCK_HID_IDLE_NS="${MOCK_HID_IDLE_NS:-12000000000}" \
    MOCK_INPUT_IDLE_SEC="${MOCK_INPUT_IDLE_SEC:-3600}" MOCK_CURSOR_IDLE_SEC="${MOCK_CURSOR_IDLE_SEC:-12}" \
    PATH="$temp_dir/bin:/usr/bin:/bin:/usr/sbin:/sbin" SSH_CLIENT="$1 54321 22" \
    REPLY_FOR_TEST="$2" SSH_ORIGINAL_COMMAND="$3" SSH_TTY="${4:-}" TERM=xterm-256color COLUMNS="${5:-80}" \
    "$repo/shell/ssh-access-gate.sh"
}

profile_alert() {
  env -i HOME="$temp_dir" USER=Eric XDG_CACHE_HOME="$temp_dir/cache" \
    PATH=/usr/bin:/bin:/usr/sbin:/sbin LAST_RECORD="$1" SSH_CLIENT="${2:-}" \
    /bin/zsh -fic '
      last() { print -r -- "$LAST_RECORD" }
      osascript() { print -r -- "${argv[-1]}" >> "$HOME/alerts" }
      source "$1"
    ' zsh "$repo/.zprofile" >/dev/null
}

ip=192.0.2.12
command_line="mosh-server 'new' '-c' '256' '-s'"
if gate "$ip" DENY "$command_line"; then
  print -u2 '拒绝请求后不应放行 Mosh。'
  exit 1
fi
[[ ! -e "$temp_dir/started" && ! -e "$pending" ]]

gate 127.0.0.1 DENY "$command_line"
[[ "$(<"$temp_dir/started")" == *:/opt/homebrew/bin && ! -e "$pending" ]]
gate "$ip" ALLOW 'mosh-server --version'
[[ "$(<"$temp_dir/started")" == *:/opt/homebrew/bin && ! -e "$pending" ]]
rm "$temp_dir/started"
[[ "$(gate "$ip" ALLOW 'echo "$PATH"')" != *:/opt/homebrew/bin* && ! -e "$pending" ]]

gate "$ip" ALLOW "$command_line"
[[ -f "$temp_dir/started" && "$(<"$pending")" == "$ip" ]]
# 远端 shell 不应消费本机提醒。即使 last 没有记录，下次本机登录仍要提示一次。
profile_alert '' "$ip 54321 22"
[[ -f "$pending" && ! -e "$temp_dir/alerts" ]]
profile_alert ''
profile_alert ''
[[ ! -e "$pending" && "$(<"$temp_dir/alerts")" == "$ip" ]]

# last 和门禁同时记录同一来源时去重，之后的普通 SSH 登录仍能触发提醒。
gate "$ip" ALLOW 'mosh-server new -s'
record="Eric ttys001 $ip Mon Dec 21 13:00 - 13:00 (00:00)"
profile_alert "$record"
profile_alert "$record"
profile_alert "${record/$ip/192.0.2.34}"
[[ "$(<"$temp_dir/alerts")" == $'192.0.2.12\n192.0.2.12\n192.0.2.34' ]]

gate "$ip" ALLOW "sh -c 'true' ; $command_line"
profile_alert "${record/$ip/192.0.2.56}"
[[ "$(tail -1 "$temp_dir/alerts")" == "192.0.2.56、$ip" ]]

# Mosh 按行读取 SSH 输出。每次更新都应覆盖上一行，提示本身不能折行。
for width in 80 40 32 20 10; do
  case "$width" in
    80) expected='Authentication successful. Waiting for host authorization (timeout in 30s)...' ;;
    40) expected='Waiting for host authorization (30s)' ;;
    32) expected='Awaiting approval (30s)' ;;
    20) expected='Waiting 30s' ;;
    10) expected='30s' ;;
  esac
  gate "$ip" ALLOW "$command_line" /dev/ttys001 "$width" </dev/null | {
    IFS= read -r first
    IFS= read -r second
    if [[ ! -e "$temp_dir/answered-$width" && ${#expected} -lt width &&
          "$first" == *$'\r\033[K'"$expected" && "$second" == $'\033[A\r\033[K'"${expected/30s/29s}" ]]; then
      touch "$temp_dir/refreshed-$width"
    fi
    # 等门禁退出再清理临时目录，避免提前移除模拟命令。
    cat >/dev/null
  }
  [[ -e "$temp_dir/refreshed-$width" ]] || {
    print -u2 "Mosh 未在 ${width} 列终端中正确刷新英文倒计时。"
    exit 1
  }
done

# 普通 SSH 用回车原地刷新，不能向上移动光标或在两次更新之间换行。
ssh_output=$(gate "$ip" ALLOW true /dev/ttys001 32 </dev/null)
[[ "$ssh_output" == *$'\r\033[KAwaiting approval (30s)\r\033[KAwaiting approval (29s)'* ]] || {
  print -u2 '普通 SSH 在窄屏上未能原地刷新倒计时。'
  exit 1
}

# 审计日志应区分无人超时与本机人工点击，拆分真实键鼠点击（input_idle）与防休眠移鼠（cursor_idle）。
MOCK_SCREEN_LOCKED=1 MOCK_INPUT_IDLE_SEC=7200 MOCK_CURSOR_IDLE_SEC=900 gate "$ip" TIMEOUT_ALLOW 'true'
MOCK_SCREEN_LOCKED=0 MOCK_INPUT_IDLE_SEC=10800 MOCK_CURSOR_IDLE_SEC=24 gate "$ip" MANUAL_ALLOW 'true'

[[ -f "$gate_log" && "$(stat -f '%Lp' "$gate_log")" == "600" ]] || {
  print -u2 '门禁审计日志未创建或权限不是 600。'
  exit 1
}
log_contents=$(<"$gate_log")
[[ "$log_contents" == *$'decision=MANUAL_DENY\tuser=eric\tip=192.0.2.12'* &&
   "$log_contents" == *$'decision=LOCAL_ALLOW\tuser=eric\tip=127.0.0.1\telapsed=0s'* &&
   "$log_contents" == *$'decision=TIMEOUT_ALLOW\tuser=eric\tip=192.0.2.12'*$'\tscreen=locked\tinput_idle=7200s\tcursor_idle=900s\tmode=command\tcmd=true'* &&
   "$log_contents" == *$'decision=MANUAL_ALLOW\tuser=eric\tip=192.0.2.12'*$'\tscreen=unlocked\tinput_idle=10800s\tcursor_idle=24s\tmode=command\tcmd=true'* ]] || {
  print -u2 '门禁审计日志字段不符合预期。'
  exit 1
}

# 客户端在审批中途断开时应同步销毁独立弹窗子进程、清理临时文件并记录 CLIENT_ABORT。
dialog_pid_file="$temp_dir/dialog.pid"
(
  exec env -i HOME="$temp_dir" XDG_CACHE_HOME="$temp_dir/cache" TMPDIR="$temp_dir/tmp" SHELL=/bin/zsh \
    OSASCRIPT_PID_FILE="$dialog_pid_file" OSASCRIPT_HOLD_SEC=10 \
    PATH="$temp_dir/bin:/usr/bin:/bin:/usr/sbin:/sbin" SSH_CLIENT="$ip 54321 22" \
    REPLY_FOR_TEST="ALLOW" SSH_ORIGINAL_COMMAND="true" SSH_TTY="/dev/ttys001" TERM=xterm-256color COLUMNS=80 \
    "$repo/shell/ssh-access-gate.sh" </dev/null >/dev/null 2>&1
) &
abort_pid=$!
/bin/sleep 0.2
dialog_pid=$(<"$dialog_pid_file")
kill -TERM "$abort_pid" 2>/dev/null || true
wait "$abort_pid" 2>/dev/null || true

if kill -0 "$dialog_pid" 2>/dev/null; then
  kill -9 "$dialog_pid" 2>/dev/null || true
  print -u2 '客户端断开后独立弹窗子进程仍残留未退出。'
  exit 1
fi
[[ "$(<"$gate_log")" == *'decision=CLIENT_ABORT'* ]] || {
  print -u2 '客户端中途断开未记录 CLIENT_ABORT。'
  exit 1
}
remaining_tmp=("$temp_dir"/tmp/ssh-gate.*(N))
(( ${#remaining_tmp} == 0 )) || {
  print -u2 '门禁临时文件未清理干净。'
  exit 1
}

print 'SSH 门禁和 Mosh 登录提醒测试通过。'
