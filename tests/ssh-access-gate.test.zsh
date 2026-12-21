#!/bin/zsh

set -euo pipefail

repo=${0:A:h:h}
temp_dir=$(mktemp -d)
trap 'rm -rf "$temp_dir"' EXIT
mkdir "$temp_dir/bin"
pending="$temp_dir/cache/etos-mosh-login"

# 不弹真实窗口、不改防火墙，也不启动实际的 UDP 服务。
cat > "$temp_dir/bin/osascript" <<'EOF'
#!/bin/sh
if [ -n "$SSH_TTY" ]; then
  # 门禁里的 sleep 已被替换，让弹窗保持到倒计时输出之后。
  /bin/sleep 1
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
chmod +x "$temp_dir"/bin/*

gate() {
  env -i HOME="$temp_dir" XDG_CACHE_HOME="$temp_dir/cache" SHELL=/bin/zsh \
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

print 'SSH 门禁和 Mosh 登录提醒测试通过。'
