"""Keep other processes of the same user out of this one's memory and environment.

The API holds every configured credential in its environment. A Linux process whose dumpable flag
is off answers EACCES to `/proc/<pid>/environ`, `/proc/<pid>/mem` and `/proc/<pid>/fd` for every
non-root peer, and cannot be attached to by one. It is not a sandbox: root and `CAP_SYS_PTRACE`
still read the process, code inside it can set the flag back, and children it starts begin
dumpable. The cost: no core dumps, and a debugger needs root (`SOLUS_API_PROCESS_INSPECTABLE=1`).
"""

import ctypes
import logging
import sys
from typing import Protocol

logger = logging.getLogger("solus.core.process_guard")

_PR_SET_DUMPABLE = 4


class _PrctlLibc(Protocol):
    def prctl(self, option: int, arg2: int, arg3: int, arg4: int, arg5: int) -> int: ...


def _pg_libc() -> _PrctlLibc:
    return ctypes.CDLL(None, use_errno=True)


def _pg_clear_dumpable() -> int:
    """Return 0 when the flag is now off, else the errno that kept it on."""
    try:
        failed = _pg_libc().prctl(_PR_SET_DUMPABLE, 0, 0, 0, 0) != 0
    except OSError as err:
        return err.errno or -1
    return (ctypes.get_errno() or -1) if failed else 0


def guard_process(*, inspectable: bool) -> bool:
    """Turn this process's dumpable flag off. True when it is now off."""
    if sys.platform != "linux":
        logger.info("api process not guarded: platform=%s", sys.platform)
        return False
    if inspectable:
        logger.warning("api process inspectable")
        return False
    err = _pg_clear_dumpable()
    if err:
        logger.warning("api process dumpable: errno=%s", err)
        return False
    logger.info("api process not dumpable")
    return True
