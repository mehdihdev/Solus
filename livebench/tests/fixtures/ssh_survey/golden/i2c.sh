END=$(( $(date +%s) + 48 ))
run() {
  R=$((END - $(date +%s)))
  [ "$R" -gt 0 ] || return 0
  if [ "$R" -lt "$1" ]; then T=$R; else T=$1; fi
  timeout -k 1 "$T" /bin/sh -c "$2" </dev/null 2>/dev/null | head -c 65536 | sed 's/^@@SOLUS/@@ SOLUS/'
  echo
}
echo "@@SOLUS i2c@@"
run 5 'ls -1 /dev | grep -E "^i2c-[0-9]{1,3}$"'
