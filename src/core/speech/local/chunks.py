"""Cut a long recording at its quiet points.

Whisper reading a whole file in 30 s windows skips stretches of it; given short pieces that end in a pause,
it does not (docs/local-engines.md has the measurements).
"""
import array
import sys
import wave

MIN_SECONDS = 8
MAX_SECONDS = 15
# Cohere cuts its own 35 s segments, so it is handed minutes at a time: enough context, and bounded memory.
PIECE_MIN_SECONDS = 120
PIECE_MAX_SECONDS = 180
SHORTEST_TAIL_SECONDS = 30  # a shorter last piece joins the one before it
SMALLEST_SECONDS = 20       # a failing piece no longer than twice this is not split again
RATE = 16000
FRAME = 320                 # 20 ms
SMOOTHING = 10              # frames: the quietest 0.2 s, not one quiet instant


def cut_points(energies, min_frames, max_frames):
    """[(first, end)] frame ranges covering energies, each cut at the quietest point in the allowed window."""
    total = len(energies)
    pieces = []
    position = 0
    while total - position > max_frames:
        low, high = position + min_frames, position + max_frames
        cut = min(range(low, high), key=lambda i: sum(energies[i - SMOOTHING // 2:i + SMOOTHING // 2]))
        pieces.append((position, cut))
        position = cut
    if total > position:
        pieces.append((position, total))
    return pieces


def join_tail(pieces, shortest):
    if len(pieces) > 1 and pieces[-1][1] - pieces[-1][0] < shortest:
        return pieces[:-2] + [[pieces[-2][0], pieces[-1][1]]]
    return pieces


def _energies(samples):
    return [sum(value * value for value in samples[at:at + FRAME]) for at in range(0, len(samples), FRAME)]


def middle_cut(samples):
    """The sample to split at: the quietest point between 40% and 60% of the way through."""
    energies = _energies(samples)
    low, high = max(SMOOTHING, len(energies) * 2 // 5), len(energies) * 3 // 5
    return FRAME * min(range(low, high), key=lambda i: sum(energies[i - SMOOTHING // 2:i + SMOOTHING // 2]))


def quiet_chunks(path, min_seconds=MIN_SECONDS, max_seconds=MAX_SECONDS):
    """[[start, end]] in seconds for a 16 kHz mono PCM16 file."""
    with wave.open(str(path), 'rb') as audio:
        samples = array.array('h', audio.readframes(audio.getnframes()))
    if sys.byteorder == 'big':
        samples.byteswap()
    energies = _energies(samples)
    seconds = FRAME / RATE
    result = [[first * seconds, end * seconds] for first, end in
              cut_points(energies, int(min_seconds / seconds), int(max_seconds / seconds))]
    if result:
        result[-1][1] = len(samples) / RATE
    return result
