"""Lock penulis hub: satu penulis sekaligus (daemon atau CLI), lintas proses lewat `flock`.

Berkas lock tersembunyi (`.hub.lock`) di akar hub, 0600: pembaca tidak memerlukannya, jadi
dashboard tidak pernah menyentuhnya. Lock dilepas otomatis oleh OS bila proses mati.
"""

import contextlib
import fcntl
import os
from collections.abc import Generator
from pathlib import Path

from taos.datahub.errors import HubBusyError
from taos.datahub.perms import ensure_dir

LOCK_NAME = ".hub.lock"


@contextlib.contextmanager
def writer_lock(root: Path) -> Generator[None]:
    ensure_dir(root)
    fd = os.open(root / LOCK_NAME, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise HubBusyError("another process is writing the data hub") from None
        yield
    finally:
        os.close(fd)  # menutup fd melepas flock
