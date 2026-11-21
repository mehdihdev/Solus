END=$(( $(date +%s) + 48 ))
run() {
  R=$((END - $(date +%s)))
  [ "$R" -gt 0 ] || return 0
  if [ "$R" -lt "$1" ]; then T=$R; else T=$1; fi
  timeout -k 1 "$T" /bin/sh -c "$2" </dev/null 2>/dev/null | head -c 65536 | sed 's/^@@SOLUS/@@ SOLUS/'
  echo
}
unset ROS_LOG_DIR
L=
trap '[ -z "$L" ] || rm -rf "$L"' EXIT
trap 'exit 1' HUP INT PIPE TERM
L=$(mktemp -d 2>/dev/null) && ROS_LOG_DIR=$L && export ROS_LOG_DIR
echo "@@SOLUS ros_node_info@@"
run 30 '[ -n "$ROS_LOG_DIR" ] || exit 0
ROS_DOMAIN_ID=7; export ROS_DOMAIN_ID
ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST; export ROS_AUTOMATIC_DISCOVERY_RANGE
ROS_LOCALHOST_ONLY=1; export ROS_LOCALHOST_ONLY
RMW_IMPLEMENTATION=rmw_cyclonedds_cpp; export RMW_IMPLEMENTATION
[ -f /opt/ros/jazzy/setup.sh ] || exit 0
. /opt/ros/jazzy/setup.sh
echo "DOMAIN=${ROS_DOMAIN_ID:-0}"
ros2 node list --no-daemon | head -n 8 | while IFS= read -r n; do
  case "$n" in *\\*) continue ;; /*) ;; *) continue ;; esac
  printf "@@NODE %s\n" "$n"
  timeout 8 ros2 node info "$n" --no-daemon </dev/null | sed "s/^@@/@ @/"
done'
