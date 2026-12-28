"""Lays a report out in a process of its own, killed on its deadline or when the person cancels.

pdfium is native, single-threaded code and the drawings come from the person's machine: a hostile
one can crash or stall it. Here that costs its owner a report and nobody else anything. The child
gets no secret in its environment. Its input is this module's own pickle, in a private folder; its
answer is read back as a number and a PDF, never unpickled."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import pickle
import sys
import tempfile
import time
from dataclasses import replace
from pathlib import Path
from typing import Final

from solus_api.reports.drawings import DrawingError
from solus_api.reports.facts import Report
from solus_api.reports.pictures import prepared
from solus_api.reports.sections import build_report

#: The store's default upload bound, which the desktop's reader also holds a report to.
MAX_REPORT_BYTES: Final = 8 * 1024 * 1024
#: The longest side of a board picture, tried in turn until the report fits.
PICTURE_SIDES: Final = (1600, 900, 500)
TIMEOUT_SECONDS: Final = 60
#: Layouts at once in this API process, and how long a report waits for its turn.
MAX_WORKERS: Final = 1
WAIT_SECONDS: Final = 90
#: What the child may take beyond what its imports map. It shares the API task's memory (2 GB in
#: the launch plan).
_HEADROOM_BYTES: Final = 512 * 1024**2
_IMPORT_PATHS: Final = ("PYTHONPATH", "VIRTUAL_ENV", "LD_LIBRARY_PATH")
logger = logging.getLogger("solus.design_reports")

_STOPPED: Final = "the drawings are too complex or damaged"


def lay_out(report: Report) -> tuple[bytes, int]:
    """The PDF within the size limit and its sheet count. Blocking."""
    for longest in PICTURE_SIDES if report.pictures else PICTURE_SIDES[:1]:
        pictures = {view: prepared(png, longest) for view, png in report.pictures.items()}
        pdf, sheets = build_report(replace(report, pictures=pictures))
        if len(pdf) <= MAX_REPORT_BYTES:
            return pdf, sheets
    raise DrawingError("it would be larger than 8 MB")


_slots: dict[asyncio.AbstractEventLoop, asyncio.Semaphore] = {}


def _slot() -> asyncio.Semaphore:
    """This loop's slots: a semaphore belongs to one loop (as in `design/occ_process.py`)."""
    loop = asyncio.get_running_loop()
    if loop not in _slots:
        _slots.clear()
        _slots[loop] = asyncio.Semaphore(MAX_WORKERS)
    return _slots[loop]


def _child_env() -> dict[str, str]:
    """The import paths the parent has; never a database URL, a key or a token."""
    kept = {name: os.environ[name] for name in _IMPORT_PATHS if name in os.environ}
    return {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", **kept}


async def lay_out_isolated(report: Report) -> tuple[bytes, int]:
    """`lay_out` in a child process. DrawingError when it refuses, crashes or takes too long, or
    when no slot frees up in time."""
    slot = _slot()
    try:
        async with asyncio.timeout(WAIT_SECONDS):
            await slot.acquire()
    except TimeoutError:
        raise DrawingError("Solus is busy with other reports, so try again in a minute") from None
    try:
        return await _in_child(report)
    finally:
        slot.release()


async def _in_child(report: Report) -> tuple[bytes, int]:
    with tempfile.TemporaryDirectory(prefix="solus-report-") as folder:
        source, target = Path(folder, "report.pickle"), Path(folder, "answer")
        source.write_bytes(pickle.dumps(report))
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "solus_api.reports.layout", str(source), str(target),
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL, env=_child_env(),
        )  # fmt: skip
        started = time.monotonic()
        try:
            async with asyncio.timeout(TIMEOUT_SECONDS):
                code = await process.wait()
        except TimeoutError:
            logger.warning("report layout stopped after %d s", TIMEOUT_SECONDS)
            raise DrawingError(_STOPPED) from None
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
        if code or not target.is_file() or target.stat().st_size > MAX_REPORT_BYTES + 1024:
            took = time.monotonic() - started
            logger.warning("report layout failed: exit %d after %.1f s", code, took)
            raise DrawingError(_STOPPED)
        head, _, pdf = target.read_bytes().partition(b"\n")
    answer = json.loads(head)
    if "refused" in answer:
        raise DrawingError(str(answer["refused"]))
    if not pdf.startswith(b"%PDF-"):
        raise DrawingError(_STOPPED)
    return pdf, int(answer["sheets"])


def _mapped_bytes() -> int:
    """This process's address space (Linux), which `RLIMIT_AS` counts, libraries included."""
    try:
        return int(Path("/proc/self/statm").read_text().split()[0]) * os.sysconf("SC_PAGE_SIZE")
    except OSError:
        return 0


def _limit_resources() -> None:
    """macOS refuses `RLIMIT_AS`: there the deadline and the input bounds hold alone."""
    import resource

    for kind, limit in (
        (resource.RLIMIT_AS, _mapped_bytes() + _HEADROOM_BYTES),
        (resource.RLIMIT_CPU, TIMEOUT_SECONDS),
    ):
        try:
            resource.setrlimit(kind, (limit, limit))
        except (ValueError, OSError):
            continue
    # Linux: when the container runs out of memory, this process goes before the API does.
    with contextlib.suppress(OSError):
        Path("/proc/self/oom_score_adj").write_text("1000")


def _main() -> None:
    source, target = map(Path, sys.argv[1:])
    report = pickle.loads(source.read_bytes())  # noqa: S301 - written by lay_out_isolated above
    _limit_resources()
    try:
        pdf, sheets = lay_out(report)
    except DrawingError as exc:
        target.write_bytes(json.dumps({"refused": str(exc)}).encode() + b"\n")
        return
    target.write_bytes(json.dumps({"sheets": sheets}).encode() + b"\n" + pdf)


if __name__ == "__main__":
    _main()
