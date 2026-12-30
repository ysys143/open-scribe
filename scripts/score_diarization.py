"""Score the diarization runs of benchmark_local.py. Run with the diarize runtime's Python.

Two protocols, both restricted to the scored regions of the AMI UEM files:
  strict     collar 0, overlapped speech scored
  forgiving  0.25 s ignored on each side of a reference boundary, overlapped speech not scored
"""
import json
from pathlib import Path
import sys

from pyannote.core import Annotation, Segment, Timeline
from pyannote.metrics.diarization import DiarizationErrorRate


def annotation(turns):
    result = Annotation()
    for index, turn in enumerate(turns):
        result[Segment(turn['start'], turn['end']), index] = turn['speaker']
    return result


def reference(folder, meeting):
    turns = []
    for line in (folder / (meeting + '.rttm')).read_text().splitlines():
        fields = line.split()
        turns.append({'start': float(fields[3]), 'end': float(fields[3]) + float(fields[4]), 'speaker': fields[7]})
    scored = Timeline([Segment(float(f[2]), float(f[3]))
                       for f in (line.split() for line in (folder / (meeting + '.uem')).read_text().splitlines()) if f])
    return annotation(turns), scored


work = Path(sys.argv[1])
groups = {}
for line in (work / 'results.jsonl').read_text().splitlines():
    entry = json.loads(line)
    if entry['kind'] != 'diar':
        continue
    key = (entry['set'], entry['system'], entry['device'], entry['segmentation_step'], entry['batch_size'],
           entry['oracle_speakers'])
    groups.setdefault(key, {})[entry['meeting']] = entry

with (work / 'scores.jsonl').open('w') as stream:
    for key, meetings in groups.items():
        metrics = {(protocol, view): DiarizationErrorRate(collar=collar, skip_overlap=skip)
                   for protocol, collar, skip in (('strict', 0.0, False), ('forgiving', 0.5, True))
                   for view in ('turns', 'overlapping_turns')}
        count_errors, detail = [], {}
        for meeting, entry in sorted(meetings.items()):
            truth, scored = reference(work / 'ami', meeting)
            output = json.loads(Path(entry['output']).read_text())
            for (protocol, view), metric in metrics.items():
                metric(truth, annotation(output[view]), uem=scored)
            found = len({t['speaker'] for t in output['turns']})
            count_errors.append(abs(found - entry['reference_speakers']))
            # Reference speakers left without a speaker of their own: absorbed into somebody else.
            mapping = DiarizationErrorRate().optimal_mapping(truth, annotation(output['turns']), uem=scored)
            detail[meeting] = {'speakers': entry['reference_speakers'], 'found': found,
                               'unmatched': entry['reference_speakers'] - len(set(mapping.values()))}
        seconds = sum(entry['audio_seconds'] for entry in meetings.values())
        wall = sum(entry['wall_seconds'] for entry in meetings.values())
        row = dict(zip(('set', 'system', 'device', 'step', 'batch', 'oracle_speakers'), key))
        row.update(meetings=len(meetings), minutes=round(seconds / 60, 1), wall_seconds=round(wall, 1),
                   speed=round(seconds / wall, 1), peak_gb=max(e['peak_gb'] for e in meetings.values()),
                   by_meeting=detail,
                   speaker_count_error=sum(count_errors) / len(count_errors),
                   # "exclusive" is what the transcript uses: at most one speaker at any instant.
                   der_exclusive=round(100 * abs(metrics['strict', 'turns']), 2),
                   der_regular=round(100 * abs(metrics['strict', 'overlapping_turns']), 2),
                   der_exclusive_forgiving=round(100 * abs(metrics['forgiving', 'turns']), 2),
                   der_regular_forgiving=round(100 * abs(metrics['forgiving', 'overlapping_turns']), 2))
        stream.write(json.dumps(row) + '\n')
        print(json.dumps(row))
