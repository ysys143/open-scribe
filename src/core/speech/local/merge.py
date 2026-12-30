"""Words from a recogniser and turns from a diarizer, merged into the units the shared layout reads."""


def spaced_words(text, words):
    """(text, words) where every word carries the spacing that precedes it in text.

    The layout joins word texts as they are, so languages written without spaces stay unspaced.
    """
    result = []
    cursor = 0
    for word in words:
        core = word['word'].strip()
        if not core:
            continue
        found = text.find(core, cursor)
        if found < 0 or text[cursor:found].strip():
            break
        result.append({'text': text[cursor:found + len(core)], 'start': word['start'], 'end': word['end']})
        cursor = found + len(core)
    else:
        if not text[cursor:].strip():
            return text.strip(), result
    # The words do not spell the text out, so the words are the record.
    result = [{'text': (' ' if index else '') + word['word'].strip(), 'start': word['start'], 'end': word['end']}
              for index, word in enumerate(w for w in words if w['word'].strip())]
    return ''.join(unit['text'] for unit in result), result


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
