"""fcntl.flock 기반 프로세스 잠금 (spec §2.6, Linux 전제)."""
import fcntl
import time
from contextlib import contextmanager
from pathlib import Path


class LockBusy(Exception):
    pass


@contextmanager
def file_lock(path, timeout: float = 0, poll: float = 0.2):
    """잠금을 잡는다. timeout초 안에 못 잡으면 LockBusy. 프로세스가 죽으면 자동으로 풀린다."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    with open(path, "a") as handle:
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise LockBusy(str(path))
                time.sleep(min(poll, max(0.0, deadline - time.monotonic())))
        yield
