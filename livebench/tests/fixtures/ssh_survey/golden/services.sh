END=$(( $(date +%s) + 48 ))
run() {
  R=$((END - $(date +%s)))
  [ "$R" -gt 0 ] || return 0
  if [ "$R" -lt "$1" ]; then T=$R; else T=$1; fi
  timeout -k 1 "$T" /bin/sh -c "$2" </dev/null 2>/dev/null | head -c 65536 | sed 's/^@@SOLUS/@@ SOLUS/'
  echo
}
echo "@@SOLUS services@@"
run 10 'export XDG_RUNTIME_DIR="/run/user/$(id -u)"
systemctl --user list-units --type=service --all --plain --no-legend --no-pager | grep -E "^[^ ]+ +loaded " | head -n 200 | sed "s/^/user /"
systemctl list-units --type=service --all --plain --no-legend --no-pager | grep -E "^[^ ]+ +loaded " | head -n 200 | sed "s/^/system /"'
