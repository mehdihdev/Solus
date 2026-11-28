#!/bin/bash
# Make the four committed bench fixture bags again (SOLUSDEV-330 P6-10).
#
# usage: bash scripts/bench-fixtures/record_bags.sh
#
# Needs ROS 2 jazzy at /opt/ros/jazzy. CI never runs this: the bags it makes are committed under
# packages/api/tests/fixtures/recordings/ and the tests read only those. Every ROS process runs
# through rosenv.sh (a clean environment, a private domain on localhost, everything ROS writes
# under one temporary directory). Each bag is one recorder and one publisher run:
#   - the recorder records the publisher's eight topics, named explicitly (never `-a`);
#   - every process is started here, its PID written to <temp>/pids.txt, bounded by `timeout`,
#     and ended by that PID (the recorder by `kill -INT`, as a person's Ctrl-C), never by name;
#   - only the bag file is copied into the fixtures (not its folder, not its metadata.yaml).
# The bytes differ each run (times, channel ids); the structure and the counts do not.
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
DEST=$REPO/packages/api/tests/fixtures/recordings
TOPICS=(/joint_states /imu/data /battery/voltage /cmd_vel /scan
  /camera/image_raw /camera/image/compressed /diagnostics)
RECORDER_BOUND_S=40  # the recorder is sent SIGINT after this at the latest, SIGKILL 10 s later
PUBLISHER_BOUND_S=45 # the publisher waits up to 20 s for subscribers, then publishes 12 s
SETTLE_S=1.5         # after the publisher ends, before the recorder is stopped

work=$(mktemp -d "${TMPDIR:-/tmp}/bench-fixtures.XXXXXX")
export BENCH_FIXTURES_WORK=$work
PIDS=$work/pids.txt
started=()

end_started() {
  # On any exit: end, by PID, every process this script started that is still running.
  local pid
  for pid in "${started[@]}"; do
    if kill -0 "$pid" 2>/dev/null; then
      echo "ending $pid, still running" >&2
      kill -INT "$pid" 2>/dev/null || true
    fi
  done
}
trap end_started EXIT

child_of() {
  # The PID `timeout` started (the ROS process itself: rosenv.sh and its shell `exec` into it).
  ps -o pid= --ppid "$1" | tr -d ' '
}

start() {
  # start <log> <bound s> <command...>: run it in the background, bounded, and note its PIDs.
  local log=$1 bound=$2
  shift 2
  timeout -s INT -k 10 "$bound" bash "$HERE/rosenv.sh" "$@" >>"$log" 2>&1 &
  STARTED=$!
  started+=("$STARTED")
  sleep 0.5
  local child
  child=$(child_of "$STARTED")
  echo "$(basename "$log" .log) $1 timeout_pid=$STARTED child_pid=$child" >>"$PIDS"
  if [[ -n "$child" ]]; then started+=("$child"); fi
}

record_bag() {
  # record_bag <name> <extension> <ros2 bag record storage arguments...>
  local name=$1 ext=$2
  shift 2
  local out=$work/bags/$name log=$work/$name.log
  mkdir -p "$work/bags"
  : >"$log"
  start "$log" "$RECORDER_BOUND_S" ros2 bag record -o "$out" --disable-keyboard-controls \
    "$@" --topics "${TOPICS[@]}"
  local recorder=$STARTED
  start "$log" "$PUBLISHER_BOUND_S" python3 "$HERE/publisher.py"
  local publisher=$STARTED
  wait "$publisher" || { echo "$name: the publisher failed (see $log)" >&2; exit 1; }
  sleep "$SETTLE_S"
  kill -INT "$recorder"
  wait "$recorder" || { echo "$name: the recorder failed (see $log)" >&2; exit 1; }
  copy_bag "$name" "$ext" "$out"
}

copy_bag() {
  # Copy the one bag file of the folder; refuse a folder that holds anything else.
  local name=$1 ext=$2 out=$3
  local found
  found=$(cd "$out" && ls -A | sort | tr '\n' ' ')
  if [[ "$found" != "${name}_0.${ext} metadata.yaml " ]]; then
    echo "$name: unexpected files in the bag folder: $found" >&2
    exit 1
  fi
  install -m 0644 "$out/${name}_0.${ext}" "$DEST/${name}.${ext}"
}

check_ended() {
  # Every PID this script started has exited.
  local pid alive=0
  for pid in "${started[@]}"; do
    if kill -0 "$pid" 2>/dev/null; then
      echo "still running: $pid" >&2
      alive=1
    fi
  done
  return "$alive"
}

mkdir -p "$DEST"
record_bag bench_mcap_plain mcap -s mcap
record_bag bench_mcap_zstd mcap -s mcap --storage-config-file "$HERE/mcap_zstd.yaml"
record_bag bench_sqlite db3 -s sqlite3
record_bag bench_sqlite_filezstd db3.zstd -s sqlite3 --compression-mode file --compression-format zstd
check_ended
cat "$PIDS"
echo "all ${#started[@]} processes ended; logs and pids under $work"
ls -l "$DEST"
