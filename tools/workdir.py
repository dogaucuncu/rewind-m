"""A tool's work directory: the firmware it measures, and every file it writes.

Every tool used to load firmware/build/rewind-m.elf by path, run by run, for as
long as the measurement lasted. Whatever rebuilt that file meanwhile changed what
was being measured. An overflow test started during a 24-seed campaign made two
of the 24 runs measure the 512-byte-buffer binary, and a sweep left its last
variant behind for the next campaign to measure. Both reports looked normal.

So nothing is shared any more. A tool copies the default build into its own work
directory once, before the first run, or builds a variant there. firmware/build
is written by `make` and by nothing else.

That leaves the work directory itself: two runs in the same one would overwrite
each other's files and read each other's results. `claim` is the lock against
that, and it is held until the measurement is done.
"""

from __future__ import annotations

import contextlib
import os
import pathlib
import shutil
import subprocess

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
    import msvcrt

REPO = pathlib.Path(__file__).resolve().parent.parent
FIRMWARE = REPO / "firmware"
DEFAULT_ELF = FIRMWARE / "build" / "rewind-m.elf"

LOCK_NAME = ".in-use"


@contextlib.contextmanager
def claim(work: pathlib.Path):
    """Hold `work` for this process until the block ends.

    The operating system's own lock, not a file whose existence means "taken":
    it goes away with the process, so a campaign that was killed leaves nothing
    behind that somebody has to recognise and delete by hand.
    """
    work.mkdir(parents=True, exist_ok=True)
    with (work / LOCK_NAME).open("a") as handle:
        try:
            if fcntl is not None:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise SystemExit(
                f"{work} is in use by another run. Two runs in one directory "
                "would read each other's results: wait for it to finish, or give "
                f"this one a directory of its own with --work. ({exc.strerror})"
            ) from None
        yield


def snapshot(work: pathlib.Path) -> pathlib.Path:
    """Copy the default build into `work` and return the copy.

    A `make` in another terminal can then replace firmware/build as often as it
    likes without changing what the runs still to come will load.
    """
    if not DEFAULT_ELF.exists():
        raise SystemExit(f"{DEFAULT_ELF}: not built. Run `make -C firmware` first.")
    copy = _build_dir(work) / DEFAULT_ELF.name
    copy.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(DEFAULT_ELF, copy)
    return copy


def build(work: pathlib.Path, extra_cflags: str) -> pathlib.Path:
    """Build a variant of the firmware inside `work` and return its ELF.

    Always from clean: a stale object file compiled with different flags is
    exactly the kind of thing that makes a measurement quietly describe the
    wrong binary.
    """
    build_dir = _build_dir(work)
    # Relative to the Makefile, like its own default. make and the shell give
    # `:`, `%` and `$` a meaning, and an absolute path brings in whatever the
    # folders above the repository happen to be called.
    relative = pathlib.PurePath(os.path.relpath(build_dir, FIRMWARE)).as_posix()
    make = ["make", "-C", str(FIRMWARE), f"BUILD={relative}"]
    subprocess.run([*make, "clean"], check=True, capture_output=True, text=True)
    proc = subprocess.run(
        [*make, f"EXTRA_CFLAGS={extra_cflags}"], capture_output=True, text=True
    )
    if proc.returncode != 0:
        raise SystemExit(f"build failed for {extra_cflags}:\n{proc.stderr}")
    return build_dir / DEFAULT_ELF.name


def _build_dir(work: pathlib.Path) -> pathlib.Path:
    # Cleaned before every variant, so it must not be a name that could already
    # mean something: `--work .` with a plain "firmware" here would delete the
    # sources.
    return work.resolve() / "firmware-under-test"
