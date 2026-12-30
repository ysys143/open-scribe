"""Cut a long recording at its quiet points.

Whisper reading a whole file in 30 s windows skips stretches of it; given short pieces that end in a pause,
it does not (docs/local-engines.md has the measurements).
"""
import array
import sys
import wave

MIN_SECONDS = 8
MAX_SECONDS = 15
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


def quiet_chunks(path):
    """[[start, end]] in seconds for a 16 kHz mono PCM16 file."""
    with wave.open(str(path), 'rb') as audio:
        samples = array.array('h', audio.readframes(audio.getnframes()))
    if sys.byteorder == 'big':
        samples.byteswap()
    energies = [sum(value * value for value in samples[at:at + FRAME]) for at in range(0, len(samples), FRAME)]
    seconds = FRAME / RATE
    result = [[first * seconds, end * seconds] for first, end in
              cut_points(energies, int(MIN_SECONDS / seconds), int(MAX_SECONDS / seconds))]
    if result:
        result[-1][1] = len(samples) / RATE
    return result
