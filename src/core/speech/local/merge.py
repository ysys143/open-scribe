"""Words from a recogniser and turns from a diarizer, merged into the units the shared layout reads."""
import re


def spaced_words(text, words):
    """(text, units) where every unit carries the spacing that precedes it in text.

    The layout joins unit texts as they are, so languages written without spaces stay unspaced. The text is the
    record: whatever no word accounts for becomes units of its own, marked 'untimed', at the time of the word
    before it.
    """
    if not text.strip():
        units = [{'text': (' ' if index else '') + word['word'].strip(), 'start': word['start'], 'end': word['end']}
                 for index, word in enumerate(w for w in words if w['word'].strip())]
        return ''.join(unit['text'] for unit in units), units
    units = []
    cursor = 0

    def loose(gap, time):
        """Add the pieces of gap as untimed units; return the trailing space."""
        pieces = re.findall(r'\s*\S+', gap)
        units.extend({'text': piece, 'start': time, 'end': time, 'untimed': True} for piece in pieces)
        return gap[len(''.join(pieces)):]

    for word in words:
        core = word['word'].strip()
        found = text.find(core, cursor) if core else -1
        if found < 0:
            continue
        gap = text[cursor:found]
        if any(character.isalnum() for character in gap):
            gap = loose(gap, units[-1]['end'] if units else word['start'])
        units.append({'text': gap + text[found:found + len(core)], 'start': word['start'], 'end': word['end']})
        cursor = found + len(core)
    tail = text[cursor:].rstrip()
    if any(character.isalnum() for character in tail) or not units:
        loose(tail, units[-1]['end'] if units else (words[0]['start'] if words else 0))
    elif tail:
        units[-1]['text'] += tail
    if units:
        units[0]['text'] = units[0]['text'].lstrip()
    return text.strip(), units


def assign_speakers(words, turns):
    """Give each word the speaker whose turns overlap it longest, or the nearest turn when none does.

    turns: [{'start', 'end', 'speaker'}] in seconds.
    """
    ordered = sorted(turns, key=lambda turn: (turn['start'], turn['end']))
    result = []
    first = 0
    for word in words:
        start, end = word['start'], word['end']
        # Turns that ended long before this word cannot matter to it or to any later one.
        while first + 1 < len(ordered) and ordered[first]['end'] < start - 30:
            first += 1
        overlap = {}
        nearest = None
        for turn in ordered[first:]:
            shared = min(end, turn['end']) - max(start, turn['start'])
            if shared > 0:
                overlap[turn['speaker']] = overlap.get(turn['speaker'], 0) + shared
            distance = max(turn['start'] - end, start - turn['end'], 0)
            if nearest is None or distance < nearest[0]:
                nearest = (distance, turn['speaker'])
            if turn['start'] > end + 30 and nearest is not None:
                break
        speaker = max(overlap, key=overlap.get) if overlap else (nearest[1] if nearest else None)
        result.append({**word, 'speaker': speaker})
    return result
