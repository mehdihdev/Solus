# Bench recording fixtures (SOLUSDEV-330 P6)

Four small ROS 2 jazzy recordings of one synthetic publisher (`scripts/bench-fixtures/publisher.py`), recorded on 2026-11-22 on this team's development machine (rosbag2 0.26.11, the default middleware) in a private ROS domain on localhost only: no robot, no serial device, no network. The tests that read recordings use these files. **CI needs no ROS**: the files are committed, and nothing in CI runs the recipe.

They can be made again with `bash scripts/bench-fixtures/record_bags.sh` on a machine with ROS 2 jazzy at `/opt/ros/jazzy` (see `scripts/bench-fixtures/README.md`). The bytes differ each time (receive times, channel and schema ids, the order of out-of-order messages); the structure and the counts do not. Whoever records them again checks the counts below against the new files (`tests/test_recording_fixtures.py` does it for the three files it can read) and updates this file if a count changed.

## Files

Each file is the one bag file `ros2 bag record` wrote, copied out of its folder: no folder and no `metadata.yaml` is committed (both formats describe themselves: definitions, topics and the final metadata are inside the file). "Made by" is the line of `scripts/bench-fixtures/record_bags.sh` that recorded it; its arguments go to `ros2 bag record` after `-o <folder> --disable-keyboard-controls`, and the eight topics follow as `--topics ...` (never `-a`).

| file                             | made by                                                                                                  | messages |
| -------------------------------- | -------------------------------------------------------------------------------------------------------- | -------- |
| `bench_mcap_plain.mcap`          | `record_bag bench_mcap_plain mcap -s mcap`                                                               | 2292     |
| `bench_mcap_zstd.mcap`           | `record_bag bench_mcap_zstd mcap -s mcap --storage-config-file "$HERE/mcap_zstd.yaml"`                   | 2292     |
| `bench_sqlite.db3`               | `record_bag bench_sqlite db3 -s sqlite3`                                                                 | 2292     |
| `bench_sqlite_filezstd.db3.zstd` | `record_bag bench_sqlite_filezstd db3.zstd -s sqlite3 --compression-mode file --compression-format zstd` | 2292     |

- `bench_mcap_plain.mcap` (1,377,584 bytes): MCAP, profile `ros2`, chunks not compressed (compression `""`, rosbag2's default), a summary with a chunk index, `ros2msg` schemas with full definitions, `cdr` channels.
- `bench_mcap_zstd.mcap` (173,759 bytes): the same with zstd chunks (compression `"zstd"`; `mcap_zstd.yaml` holds `compression: "Zstd"`).
- `bench_sqlite.db3` (1,572,864 bytes): SQLite, the five jazzy tables (`schema`, `metadata`, `topics`, `message_definitions`, `messages`) and the `timestamp_idx` index; definitions stored; no `-wal`, `-shm` or `-journal` file.
- `bench_sqlite_filezstd.db3.zstd` (115,551 bytes): the same recording compressed whole as one zstd frame (first bytes `28 b5 2f fd`, no content size in the frame header). It is not SQLite: Solus refuses it at the magic, and it is here to prove that.

Only the publisher's eight topics are in any file: no `/rosout`, `/parameter_events` or `/events/write_split` (those come with `-a`), so no file has a channel with 0 messages. A test that needs a channel only the summary holds builds that file itself.

## Messages per topic

The readers' tests take their expected counts from this table (`tests/test_recording_fixtures.py` checks it against the files). Times are receive times; neither container stores its messages in time order.

| topic                      | type                                  | bench_mcap_plain.mcap | bench_mcap_zstd.mcap | bench_sqlite.db3 | bench_sqlite_filezstd.db3.zstd |
| -------------------------- | ------------------------------------- | --------------------- | -------------------- | ---------------- | ------------------------------ |
| `/battery/voltage`         | `std_msgs/msg/Float64`                | 120                   | 120                  | 120              | 120                            |
| `/camera/image/compressed` | `sensor_msgs/msg/CompressedImage`     | 60                    | 60                   | 60               | 60                             |
| `/camera/image_raw`        | `sensor_msgs/msg/Image`               | 60                    | 60                   | 60               | 60                             |
| `/cmd_vel`                 | `geometry_msgs/msg/Twist`             | 120                   | 120                  | 120              | 120                            |
| `/diagnostics`             | `diagnostic_msgs/msg/DiagnosticArray` | 12                    | 12                   | 12               | 12                             |
| `/imu/data`                | `sensor_msgs/msg/Imu`                 | 1200                  | 1200                 | 1200             | 1200                           |
| `/joint_states`            | `sensor_msgs/msg/JointState`          | 600                   | 600                  | 600              | 600                            |
| `/scan`                    | `sensor_msgs/msg/LaserScan`           | 120                   | 120                  | 120              | 120                            |

## What the publisher sent

12 s on a 100 Hz tick (`publisher.py` is the authority; these are the facts the later tests lean on):

- `/joint_states` at 50 Hz: joints `wheel_left_joint`, `wheel_right_joint`, `arm`; `arm`'s position sweeps linearly from 0 to 1.5 rad (message `k` of 600 holds `1.5 * k / 599`), so it first passes 1.0 rad at message 400 (8 s), in the recording's second half.
- `/imu/data` at 100 Hz (orientation w 1.0, linear acceleration z 9.81); `/battery/voltage` at 10 Hz (12.6 V falling 0.01 V a message); `/cmd_vel` at 10 Hz (linear x 0.2); `/scan` at 10 Hz (360 ranges from 1.0 m, `range_min` 0.12, `range_max` 12.0); `/diagnostics` at 1 Hz (two statuses with key/value lists: no numeric leaf).
- `/camera/image_raw`, rgb8 48 x 36, 5 Hz, 60 frames: frames 0-19 (4 s) moving (20 distinct pictures, mean about 50 %), frames 20-39 (4 s) frozen (one picture, identical bytes; mean 57.5 %), frames 40-59 (4 s) dark (mean 0.78 %, consecutive frames differ, 5 distinct pictures). `/camera/image/compressed` carries the same frames as JPEG (format `jpeg`, quality 80).
