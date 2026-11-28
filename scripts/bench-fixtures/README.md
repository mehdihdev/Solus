# The bench fixture recipe (SOLUSDEV-330 P6-10)

This recipe makes the four committed recordings in `packages/api/tests/fixtures/recordings/`: one MCAP file with plain chunks, one with zstd chunks, one ROS 2 `.db3`, and one `.db3.zstd`. That folder's `README.md` lists what each file holds and how many messages it has. CI never runs this recipe and needs no ROS, because the tests read only the committed files.

## Running it

On a machine with ROS 2 jazzy at `/opt/ros/jazzy`, from the repository root:

    bash scripts/bench-fixtures/record_bags.sh

It overwrites the four files in place and takes about 70 s, one recording after another. When it is done, compare the counts in the fixtures README with the new files. `tests/test_recording_fixtures.py` checks the three files it can read.

## Files

- `record_bags.sh` makes four recordings. For each one it starts a recorder and then the publisher, and when the publisher ends it stops the recorder with `kill -INT` sent to its PID. It then copies the one bag file out of the recorder's folder.
- `rosenv.sh` runs one command in a clean ROS environment (see Isolation).
- `publisher.py` publishes 12 s of known data on eight topics, using ROS 2's own `python3` and rclpy. Its docstring describes the data.
- `mcap_zstd.yaml` is the storage configuration for the zstd MCAP recording (`compression: "Zstd"`).

## Isolation

- **Clean environment.** Every ROS process runs through `rosenv.sh`. It starts from `env -i` with only `HOME`, `PATH=/usr/bin:/bin` and `LANG`. A `bash --noprofile --norc` shell then sources `/opt/ros/jazzy/setup.bash` and nothing else. `ROS_DOMAIN_ID=231` and `ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST` are set, so nothing leaves the machine and no other ROS domain is joined.
- **Writes stay in one temporary directory.** `HOME`, `ROS_HOME` and `ROS_LOG_DIR` all point into one directory made by `mktemp -d` under `$TMPDIR`. It also holds the logs, `pids.txt` and the recorder folders. `~/.ros` is never read or written. The script prints the directory's path at the end and does not delete it, so the logs can be read. Delete it when you are done.
- **Explicit topics only.** The recorder records the publisher's eight topics, named with `--topics`. It never uses `-a`, so nothing else on the machine is recorded.
- **Every process is tracked by PID.** Each process is bounded by `timeout` (40 s for the recorder, 45 s for the publisher). Its PID and its child's PID are written to `pids.txt`. Processes are ended only by those PIDs, never by name. At the end the script checks every one with `kill -0` and fails if any is still running. If the script exits early, an exit trap sends SIGINT to whatever is still running.
- **No ROS 2 daemon.** `ros2 bag record` does not start the ROS 2 daemon, and nothing in the recipe calls a `ros2` command that would. No robot, serial device or network is used.
