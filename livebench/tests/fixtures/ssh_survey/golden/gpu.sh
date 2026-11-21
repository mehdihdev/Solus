END=$(( $(date +%s) + 48 ))
run() {
  R=$((END - $(date +%s)))
  [ "$R" -gt 0 ] || return 0
  if [ "$R" -lt "$1" ]; then T=$R; else T=$1; fi
  timeout -k 1 "$T" /bin/sh -c "$2" </dev/null 2>/dev/null | head -c 65536 | sed 's/^@@SOLUS/@@ SOLUS/'
  echo
}
echo "@@SOLUS gpu@@"
run 5 'for d in /sys/class/drm/card*; do
  case "${d##*/}" in card[0-9]|card[0-9][0-9]) ;; *) continue ;; esac
  [ -e "$d/device" ] || continue
  echo "card ${d##*/} driver=$(basename "$(readlink "$d/device/driver")") vendor=$(cat "$d/device/vendor") device=$(cat "$d/device/device")"
done
for f in /dev/dri/*; do [ -e "$f" ] && echo "node $f"; done'
