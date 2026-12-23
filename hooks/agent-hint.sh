#!/bin/sh
# Agent hint hook: one line of advice when a bag command would do the job cheaper.
#
#   hook:   JSON with .tool_input.command on stdin -> JSON with additionalContext, or nothing
#   direct: agent-hint.sh 'cat build.log'          -> the advice as plain text, or nothing
#
# It never blocks and always exits 0. This shell part only looks for words that can
# lead to a hint, so most commands end here without starting Python.
# Setup: bag hooks agent

if [ $# -gt 0 ]; then
  in=$*
else
  in=$(cat)
  cmd=${in#*\"command\"}
  [ "$cmd" = "$in" ] && exit 0
fi

case ${cmd:-$in} in
  *find*|*ls*|*tree*|*grep*|*rg*|*cat*|*less*|*more*|*head*|*tail*|*diff*|*journalctl*|*dmesg*|*logs*) ;;
  *systemctl*|*ss*|*netstat*|*test*|*build*|*make*|*cargo*|*go\ *|*npm*|*yarn*|*mvn*|*gradle*|*tox*) ;;
  *free*|*lscpu*|*nproc*|*uptime*|*df*|*-smi*|*lsblk*) ;;
  *) exit 0 ;;
esac

self=$0
[ -L "$self" ] && self=$(readlink -f -- "$self")
py=$(dirname -- "$self")/../bag_of_tricks/agent_hint.py
[ -f "$py" ] || exit 0
if [ $# -gt 0 ]; then
  python3 -I -S "$py" "$in" 2>/dev/null
else
  printf '%s' "$in" | python3 -I -S "$py" 2>/dev/null
fi
exit 0
