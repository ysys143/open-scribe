"""Mark where people talk over each other, so a reader sees where words may be missing.

Added after the transcript is laid out: the marker is not speech and takes no part in cutting sentences,
grouping paragraphs or counting characters. Engines that report no overlaps are not touched at all.
"""
from bisect import bisect_left
import re

from src.core.speech.sentences import TRANSLATION_PREFIX

MARK = '[겹침]'
# How far from a neighbouring word a wordless overlap may be and still sit on that word's line.
NEAR_SECONDS = 2.0
STAMP = re.compile(r'^\[\d[\d:]*\] ', re.MULTILINE)
TRANSLATION = re.compile('^' + re.escape(TRANSLATION_PREFIX) + '.*$', re.MULTILINE)


def overlap_intervals(turns, min_seconds, merge_gap):
    """[{start, end, speakers}] where two or more speakers are active at once.

    Intervals no further apart than merge_gap are joined first; what is still shorter than min_seconds is dropped.
    turns: the diarizer's non-exclusive [{start, end, speaker}].
    """
    events = sorted([(turn['start'], 1, turn['speaker']) for turn in turns if turn['end'] > turn['start']]
                    + [(turn['end'], -1, turn['speaker']) for turn in turns if turn['end'] > turn['start']],
                    key=lambda event: (event[0], event[1]))
    active = {}
    found = []
    previous = None
    for time, change, speaker in events:
        if len(active) >= 2 and time > previous:
            found.append({'start': previous, 'end': time, 'speakers': set(active)})
        active[speaker] = active.get(speaker, 0) + change
        if not active[speaker]:
            del active[speaker]
        previous = time
    merged = []
    for item in found:
        if merged and item['start'] - merged[-1]['end'] <= merge_gap:
            merged[-1]['end'] = item['end']
            merged[-1]['speakers'] |= item['speakers']
        else:
            merged.append(item)
    return [{**item, 'speakers': sorted(item['speakers'])} for item in merged
            if item['end'] - item['start'] >= min_seconds - 1e-9]


def _word_positions(text, label_spans, words):
    """[(begin, end, word)] of the words found, in order, in the laid-out text. A translation is not spoken."""
    taken = []
    for start, end in sorted([(span['start'], span['end']) for span in label_spans]
                             + [match.span() for pattern in (STAMP, TRANSLATION) for match in pattern.finditer(text)]):
        if taken and start < taken[-1][1]:  # a label inside a translation line
            taken[-1] = (taken[-1][0], max(taken[-1][1], end))
        else:
            taken.append((start, end))
    starts = [start for start, _ in taken]
    result = []
    cursor = 0
    for word in words:
        core = word['text'].strip()
        if not core:
            continue
        found = text.find(core, cursor)
        while found >= 0:
            index = bisect_left(starts, found + len(core)) - 1
            if index < 0 or taken[index][1] <= found:
                break
            found = text.find(core, taken[index][1])
        if found < 0:
            continue
        result.append((found, found + len(core), word))
        cursor = found + len(core)
    return result


def mark(text, spans, words, overlaps, stamp=None):
    """(text, spans) with a marker where each overlap begins; label spans move with the text.

    words: [{text, start, end}] in seconds. stamp(seconds) labels a marker that needs a line of its own.
    """
    placed = _word_positions(text, spans, words)
    inserts = {}
    for overlap in overlaps:
        start, end = overlap['start'], overlap['end']
        spoken = next((item for item in placed if item[2]['end'] > start and item[2]['start'] < end), None)
        if spoken:
            inserts.setdefault(spoken[0], MARK + ' ')
            continue
        before = [item for item in placed if item[2]['end'] <= start]
        after = next((item for item in placed if item[2]['start'] >= end), None)
        if before and start - before[-1][2]['end'] <= NEAR_SECONDS:
            inserts.setdefault(before[-1][1], ' ' + MARK)
        elif after and after[2]['start'] - end <= NEAR_SECONDS:
            inserts.setdefault(after[0], MARK + ' ')
        elif before and after and '\n' not in text[before[-1][1]:after[0]]:
            # Within one line, a line of its own would put the later time above the earlier words.
            inserts.setdefault(before[-1][1], ' ' + MARK)
        else:
            line = (f'[{stamp(start)}] ' if stamp else '') + MARK
            if after:
                position = text.rfind('\n', 0, after[0]) + 1
                inserts[position] = inserts.get(position, '') + line + '\n'
            else:
                inserts[len(text)] = inserts.get(len(text), '') + '\n' + line
    previous = None
    for position in sorted(inserts):
        # With nothing said between them, two inline markers would read as noise; keep the first.
        if previous is not None and '\n' not in inserts[position] and not text[previous:position].strip():
            del inserts[position]
        else:
            previous = position
    pieces = []
    cursor = 0
    for position in sorted(inserts):
        pieces += [text[cursor:position], inserts[position]]
        cursor = position
    pieces.append(text[cursor:])

    def moved(position, inclusive):
        return position + sum(len(value) for at, value in inserts.items() if at < position or inclusive and at == position)

    return ''.join(pieces), [{**span, 'start': moved(span['start'], True), 'end': moved(span['end'], False)}
                             for span in spans]
