"""Precision and recall of the overlap marker, from the diarization runs of benchmark_local.py.

Reference overlaps are the instants where two or more reference speakers are active. No collar.
  time precision/recall   seconds of predicted and reference overlap that coincide
  marker precision        markers whose interval touches any reference overlap
  event recall            reference overlaps of at least 0.5 s (and 1.0 s) touched by a marker
Run with the diarize runtime's Python or any Python: only the standard library is needed.
"""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.core.speech.overlap import overlap_intervals  # noqa: E402

MINIMUMS = (0.0, 0.25, 0.5, 0.75, 1.0)
GAPS = (0.0, 0.25, 0.5, 1.0)


def reference(folder, meeting):
    turns = []
    for line in (folder / (meeting + '.rttm')).read_text().splitlines():
        f = line.split()
        turns.append({'start': float(f[3]), 'end': float(f[3]) + float(f[4]), 'speaker': f[7]})
    return overlap_intervals(turns, 0, 0)


def shared(first, second):
    total = 0.0
    index = 0
    for item in first:
        while index < len(second) and second[index]['end'] <= item['start']:
            index += 1
        other = index
        while other < len(second) and second[other]['start'] < item['end']:
            total += max(0.0, min(item['end'], second[other]['end']) - max(item['start'], second[other]['start']))
            other += 1
    return total


def touching(item, others):
    return any(o['start'] < item['end'] and o['end'] > item['start'] for o in others)


def main():
    work = Path(sys.argv[1])
    runs = {}
    for line in (work / 'results.jsonl').read_text().splitlines():
        e = json.loads(line)
        if e['kind'] == 'diar' and not e['oracle_speakers']:
            key = (e['set'], e['system'], e['device'], e['segmentation_step'], e['batch_size'])
            runs.setdefault(key, {})[e['meeting']] = e
    with (work / 'overlap_scores.jsonl').open('w') as stream:
        for key, meetings in runs.items():
            data = []
            for meeting, entry in meetings.items():
                output = json.loads(Path(entry['output']).read_text())
                data.append((output['overlapping_turns'], reference(work / 'ami', meeting), entry['audio_seconds']))
            for minimum in MINIMUMS:
                for gap in GAPS:
                    hit = predicted_time = reference_time = markers = good = 0.0
                    events = {0.5: [0, 0], 1.0: [0, 0]}
                    seconds = 0
                    for turns, truth, length in data:
                        found = overlap_intervals(turns, minimum, gap)
                        hit += shared(found, truth)
                        predicted_time += sum(i['end'] - i['start'] for i in found)
                        reference_time += sum(i['end'] - i['start'] for i in truth)
                        markers += len(found)
                        good += sum(touching(i, truth) for i in found)
                        seconds += length
                        for floor, count in events.items():
                            for item in truth:
                                if item['end'] - item['start'] >= floor:
                                    count[0] += touching(item, found)
                                    count[1] += 1
                    row = dict(zip(('set', 'system', 'device', 'step', 'batch'), key))
                    row.update(minimum=minimum, gap=gap, meetings=len(data), markers=int(markers),
                               markers_per_hour=round(markers * 3600 / seconds, 1),
                               marker_precision=round(100 * good / markers, 1) if markers else None,
                               recall_05=round(100 * events[0.5][0] / events[0.5][1], 1) if events[0.5][1] else None,
                               recall_10=round(100 * events[1.0][0] / events[1.0][1], 1) if events[1.0][1] else None,
                               time_precision=round(100 * hit / predicted_time, 1) if predicted_time else None,
                               time_recall=round(100 * hit / reference_time, 1) if reference_time else None,
                               reference_overlap_percent=round(100 * reference_time / seconds, 1))
                    stream.write(json.dumps(row) + '\n')


if __name__ == '__main__':
    main()
