#!/bin/zsh

set -euo pipefail

home=$(mktemp -d)
trap 'rm -r "$home"' EXIT
ln -s "${0:A:h:h}/.zprofile" "$home/.zprofile"

# 用独立主目录测试登录流程，避免读取真实的本机私有配置。
shell=(env -i HOME="$home" PATH=/usr/bin:/bin:/usr/sbin:/sbin /bin/zsh)
"${shell[@]}" -lc '[[ -z "${LOCAL_TOOL_HOME:-}" ]]'

print -r -- 'export LOCAL_TOOL_HOME="$HOME/tools"' > "$home/.zprofile.local"
"${shell[@]}" -lc '[[ "$LOCAL_TOOL_HOME" == "$HOME/tools" ]]' || {
  print -u2 '非交互式登录未加载 .zprofile.local。'
  exit 1
}
"${shell[@]}" -c '[[ -z "${LOCAL_TOOL_HOME:-}" ]]' || {
  print -u2 '非登录 shell 不应加载 .zprofile.local。'
  exit 1
}

print '本机登录配置测试通过。'
