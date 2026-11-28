#!/bin/bash
# Run one command in a clean ROS 2 jazzy environment (SOLUSDEV-330 P6-10).
#
# usage: BENCH_FIXTURES_WORK=<a temporary directory> rosenv.sh <command> [args...]
#
# - nothing of the caller's environment is kept: `env -i` with HOME, PATH=/usr/bin:/bin and LANG;
# - a bash without profile or rc files sources /opt/ros/jazzy/setup.bash and nothing else;
# - a private domain (231) on this machine only (ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST);
# - HOME, ROS_HOME and ROS_LOG_DIR are under the temporary directory, so ~/.ros is never touched.
# The command replaces the shell (`exec`), so its PID is the PID of this script's last exec.
set -euo pipefail

ROS_SETUP=/opt/ros/jazzy/setup.bash
DOMAIN=231

work=${BENCH_FIXTURES_WORK:?set BENCH_FIXTURES_WORK to a temporary directory}
if [[ ! -d "$work" || -L "$work" ]]; then
  echo "rosenv.sh: $work is not a directory" >&2
  exit 2
fi
case "$work" in
  "$HOME" | "$HOME/.ros" | "$HOME/.ros/"*)
    echo "rosenv.sh: $work is not a temporary directory" >&2
    exit 2
    ;;
esac
if [[ ! -f "$ROS_SETUP" ]]; then
  echo "rosenv.sh: $ROS_SETUP not found (ROS 2 jazzy is needed to make the fixtures)" >&2
  exit 2
fi
mkdir -p "$work/home" "$work/ros_home/log"

exec env -i HOME="$work/home" PATH=/usr/bin:/bin LANG="${LANG:-C.UTF-8}" \
  ROS_DOMAIN_ID="$DOMAIN" ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST \
  ROS_HOME="$work/ros_home" ROS_LOG_DIR="$work/ros_home/log" \
  /bin/bash --noprofile --norc -c 'source "$0" && exec "$@"' "$ROS_SETUP" "$@"
