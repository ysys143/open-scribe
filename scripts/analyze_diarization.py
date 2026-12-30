"""The analyses behind docs/local-engines.md that benchmark_local.py and score_diarization.py do not cover.

Run with the diarize runtime's Python that has pyannote.metrics (the community-1 one):

  <local>/pyannote/venv/bin/python scripts/analyze_diarization.py WORK forced   --labels DIR
  <local>/pyannote/venv/bin/python scripts/analyze_diarization.py WORK words    [--labels DIR]
  <local>/pyannote/venv/bin/python scripts/analyze_diarization.py WORK port     --probabilities DIR
  <local>/pyannote/venv/bin/python scripts/analyze_diarization.py WORK threshold --probabilities DIR --labels DIR

WORK is benchmark_local.py's work directory. --labels is a checkout of nttcslab-sp/diar-forced-alignment
(commit 9527b7c), its AMI directory. --probabilities holds the frame probabilities written by
dump_nemotron_probabilities.py: offline/<meeting>.npy and source/<meeting>.npy.

forced     DER against both reference conventions, with misses, false alarms and confusion
words      word speaker error: words from cohere-transcribe-2-nano (runs/wse-<meeting>.output.json),
           joined by the shipped assign_speakers, counted where the reference has one speaker (and, apart,
           inside overlaps, where any of its speakers counts)
port       MLX against the source weights, frame by frame
threshold  DER on the dev meetings under activity thresholds, and where the only_words misses lie
"""
import argparse
import collections
import json
from pathlib import Path
import sys

import numpy as np
from pyannote.core import Annotation, Segment, Timeline
from pyannote.metrics.diarization import DiarizationErrorRate
from scipy.optimize import linear_sum_assignment

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.core.speech.local.merge import assign_speakers  # noqa: E402

DEV = ('ES2011b', 'IS1008b')
TEST = ('ES2004a', 'IS1009c', 'TS3003d', 'EN2002a')
SYSTEMS = {'pyannote': 'diar-{}-mps-0.2-8-0', 'nemotron': 'nemotron-{}', 'source': 'nemotron-source-{}',
           'fluid': 'fluid-{}-0.2'}


def turns_of(path):
    fields = [line.split() for line in path.read_text().splitlines()]
    return [{'start': float(f[3]), 'end': float(f[3]) + float(f[4]), 'speaker': f[7]} for f in fields]


def annotation(turns):
    result = Annotation()
    for index, turn in enumerate(turns):
        result[Segment(turn['start'], turn['end']), index] = turn['speaker']
    return result


def scored(work, meeting):
    fields = (work / 'ami' / (meeting + '.uem')).read_text().split()
    return Timeline([Segment(float(fields[2]), float(fields[3]))])


def output(work, system, meeting):
    path = work / 'runs' / (SYSTEMS[system].format(meeting) + '.output.json')
    return json.loads(path.read_text()) if path.is_file() else None


def line(metric):
    total = metric[:]['total']
    return 'DER %5.1f miss %5.1f false-alarm %5.1f confusion %4.1f' % (
        100 * abs(metric), *(100 * metric[:][name] / total
                             for name in ('missed detection', 'false alarm', 'confusion')))


def forced(work, args):
    for split, meetings in (('dev', DEV), ('test', TEST)):
        for system in SYSTEMS:
            found = [output(work, system, m) for m in meetings]
            if not all(found):
                continue
            for name, folder in (('only_words', None), ('forced', args.labels / split)):
                for collar, skip in ((0, False), (0.5, True)):
                    metric = DiarizationErrorRate(collar=collar, skip_overlap=skip)
                    for meeting, result in zip(meetings, found):
                        truth = turns_of((folder or work / 'ami') / (meeting + '.rttm'))
                        metric(annotation(truth), annotation(result['overlapping_turns']), uem=scored(work, meeting))
                    print(split, system, name, 'strict' if not skip else 'forgiving', line(metric))


def words(work, args):
    for system in ('pyannote', 'nemotron', 'fluid'):
        counts = {False: [0, 0], True: [0, 0]}
        for meeting in TEST:
            reference = turns_of(work / 'ami' / (meeting + '.rttm'))
            spoken = json.loads((work / 'runs' / f'wse-{meeting}.output.json').read_text())['words']
            pairs = []
            for word in assign_speakers(spoken, output(work, system, meeting)['turns']):
                middle = (word['start'] + word['end']) / 2
                active = {t['speaker'] for t in reference if t['start'] <= middle < t['end']}
                if active:
                    pairs.append((active, str(word['speaker'])))
            truth = sorted({s for active, _ in pairs for s in active})
            found = sorted({speaker for _, speaker in pairs})
            table = np.zeros((len(truth), len(found)))
            for active, speaker in pairs:
                if len(active) == 1:
                    table[truth.index(next(iter(active))), found.index(speaker)] += 1
            rows, columns = linear_sum_assignment(-table)
            mapping = {found[c]: truth[r] for r, c in zip(rows, columns)}
            for active, speaker in pairs:
                counts[len(active) > 1][0] += mapping.get(speaker) not in active
                counts[len(active) > 1][1] += 1
        print(system, 'one reference speaker: %.2f%% of %d words;' % (100 * counts[False][0] / counts[False][1],
                                                                      counts[False][1]),
              'inside overlap: %.2f%% of %d' % (100 * counts[True][0] / counts[True][1], counts[True][1]))


def probabilities(args, variant, meeting):
    return np.load(args.probabilities / variant / (meeting + '.npy'))


def port(work, args):
    for meeting in DEV:
        ours, theirs = probabilities(args, 'offline', meeting), probabilities(args, 'source', meeting)
        length = min(len(ours), len(theirs))
        ours, theirs = ours[:length], theirs[:length]
        print(meeting, 'mean absolute difference %.4f' % np.abs(ours - theirs).mean(),
              'decisions agreeing at 0.5: %.3f%%' % (100 * ((ours > 0.5) == (theirs > 0.5)).mean()))


def active_turns(active):
    result = []
    for speaker in range(active.shape[1]):
        edges = np.flatnonzero(np.diff(np.r_[0, active[:, speaker].astype(np.int8), 0]))
        result += [{'start': a * 0.01, 'end': b * 0.01, 'speaker': str(speaker)}
                   for a, b in zip(edges[::2], edges[1::2])]
    return result


def mask(turns, length):
    result = np.zeros(length, bool)
    for turn in turns:
        result[int(turn['start'] * 100):int(turn['end'] * 100)] = True
    return result


def threshold(work, args):
    for value in (0.02, 0.05, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7):
        for name, folder in (('only_words', work / 'ami'), ('forced', args.labels / 'dev')):
            metric = DiarizationErrorRate()
            for meeting in DEV:
                found = active_turns(probabilities(args, 'offline', meeting) > value)
                metric(annotation(turns_of(folder / (meeting + '.rttm'))), annotation(found),
                       uem=scored(work, meeting))
            print('threshold', value, name, line(metric))
    totals = collections.Counter()
    runs = []
    for meeting in DEV:
        values = probabilities(args, 'offline', meeting)
        heard = (values > 0.5).any(axis=1)
        reference = mask(turns_of(work / 'ami' / (meeting + '.rttm')), len(heard))
        missed = reference & ~heard
        spoken = mask(turns_of(args.labels / 'dev' / (meeting + '.rttm')), len(heard))
        edges = np.flatnonzero(np.diff(np.r_[0, missed.astype(np.int8), 0]))
        runs += list((edges[1::2] - edges[::2]) / 100)
        totals['missed'] += int(missed.sum())
        totals['outside'] += int((missed & ~spoken).sum())
        print(meeting, 'median of the highest probability in missed frames: %.3f' % np.median(values[missed].max(axis=1)))
    print('missed time outside forced-aligned speech: %.0f%%; median missed run %.2f s'
          % (100 * totals['outside'] / totals['missed'], np.median(runs)))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('work', type=Path)
    parser.add_argument('action', choices=('forced', 'words', 'port', 'threshold'))
    parser.add_argument('--labels', type=Path)
    parser.add_argument('--probabilities', type=Path)
    args = parser.parse_args()
    {'forced': forced, 'words': words, 'port': port, 'threshold': threshold}[args.action](args.work.resolve(), args)
