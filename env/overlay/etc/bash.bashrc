# shellcheck shell=bash

if [ -z "${PREFIX:-}" ] || [ -z "${LD_LIBRARY_PATH:-}" ]; then
	if [ -z "${PREFIX:-}" ]; then
		_tlx_rc="${BASH_SOURCE[0]:-/data/user/0/com.agy/files/usr/etc/bash.bashrc}"
		PREFIX="$(cd -P "$(dirname "$_tlx_rc")/.." 2>/dev/null && pwd -P)"
		unset _tlx_rc
		export PREFIX
	fi
	[ -r "$PREFIX/etc/profile.d/00-env.sh" ] && . "$PREFIX/etc/profile.d/00-env.sh"
fi

# Command history tweaks:
# - Append history instead of overwriting
#   when shell exits.
# - When using history substitution, do not
#   exec command immediately.
# - Do not save to history commands starting
#   with space.
# - Do not save duplicated commands.
shopt -s histappend
shopt -s histverify
export HISTCONTROL=ignoreboth

# Default command line prompt.
PROMPT_DIRTRIM=2
# Test if PS1 is set to the upstream default value, and if so overwrite it with our default.
# This allows users to override $PS1 by passing it to the invocation of bash as an environment variable
[[ "$PS1" == '\s-\v\$ ' ]] && PS1='\[\e[0;32m\]\w\[\e[0m\] \[\e[0;97m\]\$\[\e[0m\] '

# Handles nonexistent commands.
# If user has entered command which invokes non-available
# utility, command-not-found will give a package suggestions.
if [[ -x "$PREFIX/libexec/termux/command-not-found" ]]; then
	command_not_found_handle() {
		"$PREFIX/libexec/termux/command-not-found" "$1"
	}
fi

if [[ -r "$PREFIX/share/bash-completion/bash_completion" ]]; then
	# shellcheck source=/dev/null
	. "$PREFIX/share/bash-completion/bash_completion"
fi
# vim: set noet ft=bash tw=4 sw=4 ff=unix
