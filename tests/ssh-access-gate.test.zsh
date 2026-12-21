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
    REPLY_FOR_TEST="$2" SSH_ORIGINAL_COMMAND="$3" "$repo/shell/ssh-access-gate.sh"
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

print 'SSH 门禁和 Mosh 登录提醒测试通过。'
