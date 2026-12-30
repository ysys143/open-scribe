"""What keeps a local diarizer from dragging the machine down. Every threshold is here.

Before a diarizer starts: one runs at a time, the kernel must report no memory pressure, and the memory it
reports as available must cover what the recording needs. While it runs: it is stopped when pressure stays
critical. Figures that cannot be read never stop a run.

Used swap is deliberately not a signal: macOS keeps tens of GB swapped out on a machine that has most of its
memory available and runs well.
"""
import contextlib
import subprocess
import sys
import time

# Peak footprint measured per diarizer on recordings of 28 to 36 minutes and of 2 h 08 min (community-1 2.6 and
# 4.3 GB, Nemotron 3 2.0 and 3.5 GB). It grows with length, so it is read as a line through those two points:
# (bytes at zero length, bytes per second). Keyed by the runtime name.
NEED = {'diarize': (2.03e9, 1.7e9 / (96 * 60)), 'diarize-nemotron-3': (1.5e9, 1.5e9 / (96 * 60))}
# community-1 only. Measured on MPS at segmentation step 0.1: batch 8, 32 and 64 took 2.5, 5.3 and 8.3 GB for 28x,
# 33x and 31x real time, about 0.1 GB per step of the batch size. So no run starts above 8 on its own. Below 8 the
# line is an upper bound: on 2 h 08 min, 8, 4, 2 and 1 took 3.77, 3.76, 3.45 and 2.41 GB (estimated 4.3 to 3.6).
BATCH_KEYS = ('segmentation_batch_size', 'embedding_batch_size')
BATCHES = (8, 4, 2, 1)
PER_BATCH = 0.1e9
HEADROOM = 1e9                  # left for everything else on the machine
GPU_HEADROOM = 2e9              # above the whole measured peak, of which the GPU holds only a part
# kern.memorystatus_vm_pressure_level: 1 normal, 2 warning, 4 critical.
START_BELOW = 2                 # a model of several GB is not loaded on a machine already warning
CRITICAL = 4
CRITICAL_SAMPLES = 3            # in a row: loading a model can make a short spike
POLL_SECONDS = 3
LOCK_WAIT_SECONDS = 900         # several times a 2 h recording's diarization (about 140 s measured)
LOCK_NAME = 'diarize.lock'
NICE = 10


def _sysctl():
    """(pressure level, percent of memory available, bytes of memory)."""
    done = subprocess.run(['/usr/sbin/sysctl', '-n', 'kern.memorystatus_vm_pressure_level',
                           'kern.memorystatus_level', 'hw.memsize'],
                          capture_output=True, text=True, check=True, timeout=5)
    level, percent, size = (int(value) for value in done.stdout.split())
    return level, percent, size


def _figures():
    if sys.platform != 'darwin':
        return None
    try:
        return _sysctl()
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def pressure_level():
    found = _figures()
    return None if found is None else found[0]


def available_bytes():
    """The kernel's own estimate, the one `memory_pressure` prints as the free percentage."""
    found = _figures()
    return None if found is None else found[2] * found[1] / 100


def need_bytes(name, seconds, batch=BATCHES[0]):
    base, per_second = NEED[name]
    return base + per_second * seconds + (batch - BATCHES[0]) * PER_BATCH


def gpu_limit_bytes(name, seconds, batch=BATCHES[0]):
    return int(need_bytes(name, seconds, batch) + GPU_HEADROOM)


def start_batch(name, seconds, fixed):
    """(largest of BATCHES that fits beside the sizes the user fixed, None), or (None, why nothing does)."""
    problem = None
    for batch in BATCHES:
        problem = memory_problem(name, seconds, max([batch, *fixed]))
        if problem is None:
            return batch, None
    return None, problem


def memory_problem(name, seconds, batch=BATCHES[0]):
    """Why the diarizer must not start now, or None."""
    level = pressure_level()
    if level is not None and level >= START_BELOW:
        return (f'This machine is under memory pressure (level {level}: 2 warning, 4 critical); '
                'local diarization was not started')
    available, need = available_bytes(), need_bytes(name, seconds, batch) + HEADROOM
    if available is not None and available < need:
        return (f'Not enough memory for local diarization: {available / 1e9:.1f} GB available, '
                f'{need / 1e9:.1f} GB needed for {seconds / 60:.0f} minutes of audio')
    return None


@contextlib.contextmanager
def one_at_a_time(folder):
    """While holding the lock of this local runtime root: its descriptor; False when the wait ran out.

    A worker that inherits the descriptor holds the lock too, so one left behind by a killed parent is not run
    over. flock is given back by the kernel when its last holder dies, so a dead process never blocks.
    """
    try:
        import fcntl
    except ImportError:
        yield True
        return
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / LOCK_NAME).open('a') as stream:
        started = time.monotonic()
        waiting = False
        while True:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() - started >= LOCK_WAIT_SECONDS:
                    yield False
                    return
                if not waiting:
                    waiting = True
                    print(f'Waiting for another local diarization to finish (at most {LOCK_WAIT_SECONDS}s)', flush=True)
                time.sleep(min(1, LOCK_WAIT_SECONDS / 10))
        yield stream.fileno()
