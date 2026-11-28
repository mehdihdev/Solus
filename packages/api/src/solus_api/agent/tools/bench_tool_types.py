"""SOLUSDEV-330 P1: the names of SOL's bench tools (docs/api/bench-tools.md)."""

from __future__ import annotations

from typing import Final

from solus_api.livebench.robot_link.link_types import INSTALL_STREAMER

LIST_SESSIONS: Final = "bench.list_sessions"
START_SESSION: Final = "bench.start_session"
STOP_SESSION: Final = "bench.stop_session"
RECORD: Final = "bench.record"
LIST_RUNS: Final = "bench.list_runs"
OPEN_RUN: Final = "bench.open_run"
COMPARE_RUNS: Final = "bench.compare_runs"
WHAT_CHANGED: Final = "bench.what_changed"
SET_BASELINE: Final = "bench.set_baseline"
LOOK: Final = "bench.look"
WATCH: Final = "bench.watch"
#: SOLUSDEV-330 P6-17: SOL's card that maps one raw channel of a recording to a part (P6 spec 1.16)
MAP_CHANNEL: Final = "bench.map_channel"
#: SOLUSDEV-330 P9-10: SOL's card that saves a test; P9-12: the tool that runs it (P9 1.8, 1.9)
SAVE_TEST: Final = "bench.save_test"
RUN_TEST: Final = "bench.run_test"
BENCH_SESSION_TOOLS: Final = (LIST_SESSIONS, START_SESSION, STOP_SESSION, RECORD)
BENCH_RUN_TOOLS: Final = (LIST_RUNS, OPEN_RUN, COMPARE_RUNS, WHAT_CHANGED)
#: SOLUSDEV-330 P10-17: the card that installs the streamer on a robot computer (P10 1.18); its
#: name lives with the robot link's types, so a session reads the card before this module
BENCH_CARDS: Final = (SET_BASELINE, MAP_CHANNEL, SAVE_TEST, INSTALL_STREAMER)
#: SOLUSDEV-330 P7-13: SOL's looks at a camera (P7 spec 1.14)
BENCH_LOOK_TOOLS: Final = (LOOK, WATCH)
BENCH_TEST_TOOLS: Final = (RUN_TEST,)
