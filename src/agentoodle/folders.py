"""Which files are in a folder, asked quickly. On a folder shared with Windows each question takes milliseconds, and a walk through a thousand files one after the other took four
seconds, before every program an agent ran, on the thread everything else waited for (2026-12-26). Here folders are looked through side by side, and one that has not changed is
not read again: a folder's own time changes when something in it is made, removed or renamed."""
from __future__ import annotations

import os
import time
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

_pool = ThreadPoolExecutor(32, thread_name_prefix="folders")
_known: dict[str, tuple[int, list[str], list[str]]] = {}      # folder: (its time, names of the files in it, names of the folders in it)
FRESH = 3_000_000_000                                         # a folder changed this many nanoseconds ago may change again within the same tick of its clock: it is read anew


def _look(folder: str) -> tuple[list[str], list[str]]:
    try:
        at = os.stat(folder).st_mtime_ns
    except OSError:                                           # gone meanwhile
        _known.pop(folder, None)
        return [], []
    if (kept := _known.get(folder)) and kept[0] == at:
        return kept[1], kept[2]
    files, inner = [], []
    try:
        with os.scandir(folder) as entries:
            for e in entries:
                try:
                    (inner if e.is_dir(follow_symlinks=False) else files).append(e.name)
                except OSError:
                    continue
    except OSError:
        return [], []
    if time.time_ns() - at > FRESH:
        _known[folder] = (at, files, inner)
    else:
        _known.pop(folder, None)
    return files, inner


def files(root: Path, leave_out: Callable[[str], bool] = lambda folder: False) -> list[Path]:
    """Every file below `root`, links to files with them; folders behind links are not gone into, nor those that `leave_out` names (by their path below root)."""
    found: list[Path] = []
    waiting = {_pool.submit(_look, str(root)): str(root)}
    while waiting:
        done, _ = wait(waiting, return_when=FIRST_COMPLETED)
        for one in done:
            folder = waiting.pop(one)
            names, inner = one.result()
            found += [Path(folder, n) for n in names]
            waiting.update({_pool.submit(_look, where): where for where in (os.path.join(folder, n) for n in inner) if not leave_out(Path(where).relative_to(root).as_posix())})
    return sorted(found)


def changed(root: Path, since: int, leave_out: Callable[[str], bool] = lambda folder: False) -> list[str]:
    """The files under `root` that were made or changed since then (nanoseconds, by the clock of its disk), by their path below it. Each file is asked once."""
    def new(path: Path) -> bool:
        try:
            s = path.stat()
        except OSError:                                       # gone meanwhile
            return False
        return max(s.st_mtime_ns, s.st_ctime_ns) >= since

    there = files(root, leave_out)
    return [p.relative_to(root).as_posix() for p, yes in zip(there, _pool.map(new, there, chunksize=8)) if yes]
