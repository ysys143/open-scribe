"""How much reference text an engine misses inside overlapped speech, compared with outside it.

  uv run --no-project --with pyarrow --with huggingface_hub python scripts/overlap_text_loss.py fetch WORK
  python scripts/overlap_text_loss.py run WORK --engine whisper-large-v3-turbo
  python scripts/overlap_text_loss.py score WORK

AMI meeting EN2002a, Mix-Headset audio. References are the utterance texts and times of the individual-headset
configuration of edinburghcstr/ami (CC BY 4.0). That set has no word times, so a word's time is interpolated
evenly inside its utterance. A reference word counts as found when the engine wrote the same word within
2 s of that time, each written word being used once. Matching by time, not by order, is needed because two
people talking at once have no single word order. "Missed" therefore includes substituted words.
"""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
MEETING = 'EN2002a'
WINDOW = 2.0


def fetch(work):
    from huggingface_hub import HfFileSystem
    import pyarrow.parquet as parquet
    files = HfFileSystem()
    rows = []
    for path in files.glob('datasets/edinburghcstr/ami/ihm/test-*.parquet'):
        with files.open(path, block_size=2 ** 20) as stream:
            table = parquet.ParquetFile(stream).read(columns=['meeting_id', 'text', 'begin_time', 'end_time',
                                                              'speaker_id'])
        rows += [r for r in table.to_pylist() if r['meeting_id'] == MEETING]
    if not rows:
        raise SystemExit('no reference rows')
    (work / 'ami' / (MEETING + '.words.json')).write_text(json.dumps(sorted(rows, key=lambda r: r['begin_time'])))
    print(len(rows), 'utterances')


def run(work, engine_name):
    from benchmark_local import measured, record
    from src.core.speech.local import runtime
    from src.core.speech.local.adapter import LocalAdapter
    from src.core.speech.local.engines import ENGINES
    engine = ENGINES['local/' + engine_name]
    setup = runtime.ready(engine.name)
    result, cost = measured(LocalAdapter().worker_command(engine, setup),
                            LocalAdapter().worker_request(engine, setup, work / 'ami' / (MEETING + '.wav'), 'en'),
                            work, f'overlap-{engine.name}')
    record(work, {'kind': 'overlap-asr', 'engine': engine.name, 'words': len(result['words']), **cost})


def normalize(word):
    return ''.join(c for c in word.lower() if c.isalnum())


def reference_words(work):
    rows = json.loads((work / 'ami' / (MEETING + '.words.json')).read_text())
    words = []
    for row in rows:
        pieces = [p for p in (normalize(t) for t in row['text'].split()) if p]
        if not pieces:
            continue
        step = (row['end_time'] - row['begin_time']) / len(pieces)
        words += [{'word': p, 'time': row['begin_time'] + (i + 0.5) * step, 'speaker': row['speaker_id']}
                  for i, p in enumerate(pieces)]
    return sorted(words, key=lambda w: w['time'])


def score(work):
    from score_overlap import reference
    overlaps = reference(work / 'ami', MEETING)
    truth = reference_words(work)
    for path in sorted((work / 'runs').glob('overlap-*.output.json')):
        engine = path.name[len('overlap-'):-len('.output.json')]
        written = {}
        units = []
        for word in json.loads(path.read_text())['words']:
            units.append((normalize(word['word']), (word['start'] + word['end']) / 2))
        for text, time in units:
            if text:
                written.setdefault(text, []).append(time)
        counts = {True: [0, 0], False: [0, 0]}
        for word in truth:
            inside = any(o['start'] <= word['time'] < o['end'] for o in overlaps)
            times = written.get(word['word'], [])
            near = [t for t in times if abs(t - word['time']) <= WINDOW]
            counts[inside][1] += 1
            if near:
                times.remove(min(near, key=lambda t: abs(t - word['time'])))
                counts[inside][0] += 1
        row = {'engine': engine,
               'inside_words': counts[True][1], 'inside_missed': round(100 * (1 - counts[True][0] / counts[True][1]), 1),
               'outside_words': counts[False][1],
               'outside_missed': round(100 * (1 - counts[False][0] / counts[False][1]), 1)}
        print(json.dumps(row))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('action', choices=('fetch', 'run', 'score'))
    parser.add_argument('work', type=Path)
    parser.add_argument('--engine')
    args = parser.parse_args()
    if args.action == 'fetch':
        fetch(args.work.resolve())
    elif args.action == 'run':
        run(args.work.resolve(), args.engine)
    else:
        score(args.work.resolve())
