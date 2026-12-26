[[ -f "$HOME/.zprofile.local" ]] && source "$HOME/.zprofile.local"

[[ -x /opt/homebrew/bin/brew ]] && eval "$(/opt/homebrew/bin/brew shellenv)"

# Created by `pipx` on 2025-04-15 17:46:49
export PATH="$PATH:$HOME/.local/bin"

command -v fnm >/dev/null 2>&1 && eval "$(fnm env --shell zsh --use-on-cd --version-file-strategy recursive --log-level quiet)"
export PATH="$HOME/.npm-global/bin:$PATH"

# 检测最近是否有非本机 SSH 登录，只在本机交互式登录 shell 中执行。
if [[ "$OSTYPE" == darwin* && -o interactive && -z "${SSH_CONNECTION:-}" && -z "${SSH_CLIENT:-}" && -z "${SSH_TTY:-}" ]]; then
  ssh_remote_login=$(
    LC_ALL=C last -20 "$USER" | awk '
      /^wtmp begins/ { exit }
      $3 ~ /^(Mon|Tue|Wed|Thu|Fri|Sat|Sun|一|二|三|四|五|六|日)$/ { next }
      $3 ~ /^(localhost|127\.0\.0\.1|::1)$/ { next }
      { print; exit }
    '
  )

  ssh_alert_dir="${XDG_CACHE_HOME:-$HOME/.cache}"
  ssh_alert_state="$ssh_alert_dir/etos-ssh-login-alert"
  mosh_pending="$ssh_alert_dir/etos-mosh-login"
  # 同一次连接也可能出现在 last 中，按来源合并后只提醒一次。
  typeset -aU ssh_sources=()
  if [[ -n "$ssh_remote_login" && ( ! -r "$ssh_alert_state" || "$(<"$ssh_alert_state")" != "$ssh_remote_login" ) ]]; then
    ssh_sources+=("$(awk '{ print $3 }' <<< "$ssh_remote_login")")
  fi
  # 同时打开多个窗口时只由一个窗口取走提醒，避免误删随后到达的新记录。
  if [[ -f "$mosh_pending" ]] && mv "$mosh_pending" "$mosh_pending.$$" 2>/dev/null; then
    ssh_sources+=("$(<"$mosh_pending.$$")")
    rm -f "$mosh_pending.$$"
  fi

  if (( ${#ssh_sources} )); then
    ssh_remote_from="${(j:、:)ssh_sources}"
    print -P "%F{red}%B警报：SSH 检测到非本机登录。来源：$ssh_remote_from%b%f"
    osascript \
      -e 'on run argv' \
      -e 'display alert "SSH 检测到非本机登录" message ("来源：" & item 1 of argv) as critical' \
      -e 'end run' \
      "$ssh_remote_from" >/dev/null
    if [[ -n "$ssh_remote_login" ]]; then
      mkdir -p "$ssh_alert_dir"
      print -r -- "$ssh_remote_login" > "$ssh_alert_state"
    fi
  fi

  unset ssh_remote_login ssh_remote_from ssh_alert_dir ssh_alert_state ssh_sources mosh_pending
fi
