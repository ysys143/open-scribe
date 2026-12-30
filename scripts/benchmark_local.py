"""Benchmark the on-device engines and the local diarizer on public data.

  uv run --no-project --with pyarrow --with httpx python scripts/benchmark_local.py data WORK
  python scripts/benchmark_local.py asr   WORK --engine whisper-large-v3-turbo --language ko
  python scripts/benchmark_local.py whispermlx WORK --language ko
  uv run --no-project --with pyarrow --with numpy --with httpx python scripts/benchmark_local.py mix WORK
  python scripts/benchmark_local.py nemotron WORK --set test
  python scripts/benchmark_local.py nemotron-source WORK --set dev
  python scripts/benchmark_local.py fluid WORK --cli PATH --cli-revision SHA
  DIARIZE_PYTHON scripts/score_diarization.py WORK
  python scripts/benchmark_local.py diar  WORK --set dev --device mps --segmentation-step 0.1

Run one measurement at a time: the engines share the GPU. Runtimes must already be set up
(`main.py local setup`). Audio and results stay in WORK, which is not part of the repository.

Data: FLEURS test split (google/fleurs, CC BY 4.0), the first 100 clips in archive order per language,
joined with 1 s of silence into one file. AMI Mix-Headset meetings (CC BY 4.0, the ihm copy in
diarizers-community/ami) with the only_words
references of BUTSpeechFIT/AMI-diarization-setup.
"""
import argparse
import csv
import io
import json
import os
from pathlib import Path
import random
import re
import subprocess
import sys
import tarfile
import time
import unicodedata
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

FLEURS = 'https://huggingface.co/datasets/google/fleurs/resolve/{revision}/data/{config}/{name}'
FLEURS_CONFIG = {'ko': 'ko_kr', 'en': 'en_us'}
CLIPS = 100
TRANSFORMERS = '5.27.1'
WHISPERMLX = '4.0.2'
AMI_SHARDS = 'https://huggingface.co/datasets/diarizers-community/ami/resolve/{}/ihm/{}-00002-of-00003.parquet'
AMI_SETUP = 'https://raw.githubusercontent.com/BUTSpeechFIT/AMI-diarization-setup/main/only_words'
# Settings are chosen on dev meetings and reported on test meetings. Each set lists what one audio shard holds.
MEETINGS = {'dev': ('ES2011b', 'IS1008b'), 'test': ('ES2004a', 'IS1009c', 'TS3003d', 'EN2002a'),
            # Made by `mix`: Korean read speech from Zeroth-Korean, and stress cases.
            'korean': ('ko4', 'ko8'), 'many': ('ko10', 'amiall'), 'long': ('ko4long',)}
ZEROTH = ('https://huggingface.co/datasets/kresnik/zeroth_korean/resolve/'
          '1fe937899f828af822293d05e086200946088bdf/data/test-00000-of-00001.parquet')
SHARD = {'dev': 'validation', 'test': 'test'}


# Data ---------------------------------------------------------------------------------------------

class _Stream(io.RawIOBase):
    def __init__(self, response):
        self.blocks = response.iter_bytes()
        self.rest = b''

    def readable(self):
        return True

    def readinto(self, buffer):
        while not self.rest:
            self.rest = next(self.blocks, None)
            if self.rest is None:
                self.rest = b''
                return 0
        size = min(len(buffer), len(self.rest))
        buffer[:size], self.rest = self.rest[:size], self.rest[size:]
        return size


def fleurs(work, language):
    import httpx
    folder = work / 'fleurs' / language
    if (folder / 'reference.txt').is_file():
        return
    folder.mkdir(parents=True, exist_ok=True)
    revision = httpx.get('https://huggingface.co/api/datasets/google/fleurs', timeout=60).json()['sha']
    config = FLEURS_CONFIG[language]
    table = httpx.get(FLEURS.format(revision=revision, config=config, name='test.tsv'), follow_redirects=True,
                      timeout=120).text
    rows = {row[1]: row[2] for row in csv.reader(io.StringIO(table), delimiter='\t', quoting=csv.QUOTE_NONE)}
    clips = []
    url = FLEURS.format(revision=revision, config=config, name='audio/test.tar.gz')
    with httpx.stream('GET', url, follow_redirects=True, timeout=600) as response:
        response.raise_for_status()
        with tarfile.open(fileobj=io.BufferedReader(_Stream(response)), mode='r|gz') as archive:
            for member in archive:
                name = Path(member.name).name
                if not member.isfile() or name not in rows:
                    continue
                path = folder / f'{len(clips):03d}.src.wav'
                path.write_bytes(archive.extractfile(member).read())
                clips.append((path, rows[name], name))
                if len(clips) == CLIPS:
                    break
    silence = b'\0' * 32000
    with wave.open(str(folder / 'audio.wav'), 'wb') as joined:
        joined.setnchannels(1)
        joined.setsampwidth(2)
        joined.setframerate(16000)
        for path, _, _ in clips:
            pcm = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(path), '-f', 's16le', '-ac', '1', '-ar', '16000',
                                  '-'], check=True, capture_output=True).stdout
            joined.writeframes(pcm + silence)
            path.unlink()
    (folder / 'clips.json').write_text(json.dumps({'revision': revision, 'files': [c[2] for c in clips]}))
    (folder / 'reference.txt').write_text('\n'.join(c[1] for c in clips), encoding='utf-8')


def ami(work):
    """Meeting audio from the Hugging Face copy of AMI, references from BUTSpeechFIT. Needs pyarrow."""
    import httpx
    import pyarrow.parquet as parquet
    folder = work / 'ami'
    folder.mkdir(parents=True, exist_ok=True)
    revision = httpx.get('https://huggingface.co/api/datasets/diarizers-community/ami', timeout=60).json()['sha']

    def download(url, target):
        if target.is_file():
            return
        with httpx.stream('GET', url, follow_redirects=True, timeout=900) as response:
            response.raise_for_status()
            with target.with_suffix('.part').open('wb') as stream:
                for block in response.iter_bytes():
                    stream.write(block)
        target.with_suffix('.part').replace(target)

    # Only the AMI sets have published references; the others are written by `mix`.
    for split in SHARD:
        meetings = MEETINGS[split]
        for meeting in meetings:
            download(f'{AMI_SETUP}/rttms/{split}/{meeting}.rttm', folder / (meeting + '.rttm'))
            download(f'{AMI_SETUP.rsplit("/", 1)[0]}/uems/{split}/{meeting}.uem', folder / (meeting + '.uem'))
        if all((folder / (meeting + '.wav')).is_file() for meeting in meetings):
            continue
        shard = folder / (SHARD[split] + '.parquet')
        download(AMI_SHARDS.format(revision, SHARD[split]), shard)
        for row in parquet.read_table(shard, columns=['audio']).to_pylist():
            meeting = row['audio']['path'].split('.')[0]
            if meeting in meetings:
                (folder / (meeting + '.wav')).write_bytes(row['audio']['bytes'])
        shard.unlink()
    (folder / 'source.json').write_text(json.dumps({'dataset': 'diarizers-community/ami', 'revision': revision}))


def mix(work):
    """Recordings with known speakers. Needs pyarrow, numpy and the AMI test meetings.

    ko*: one utterance per turn, never the same speaker twice in a row, 0.2-1.0 s of silence between turns,
    no overlap, leading and trailing silence of each utterance trimmed. Fixed seed. These are read sentences
    spliced together, not a conversation.
    amiall: the four AMI test meetings joined, 16 speakers or more.
    """
    import httpx
    import numpy as np
    import pyarrow.parquet as parquet
    folder = work / 'ami'
    source = work / 'zeroth.parquet'
    if not source.is_file():
        source.write_bytes(httpx.get(ZEROTH, follow_redirects=True, timeout=900).content)
    pool = {}
    for row in parquet.read_table(source).to_pylist():
        pool.setdefault(str(row['speaker_id']), []).append(row['audio']['bytes'])
    ranked = sorted(pool, key=lambda speaker: (-len(pool[speaker]), speaker))

    def decode(data):
        pcm = subprocess.run(['ffmpeg', '-v', 'error', '-i', '-', '-f', 's16le', '-ac', '1', '-ar', '16000', '-'],
                             input=data, check=True, capture_output=True).stdout
        samples = np.frombuffer(pcm, dtype='<i2')
        frames = samples[:len(samples) // 320 * 320].reshape(-1, 320).astype(np.float32)
        loud = np.flatnonzero(np.sqrt((frames ** 2).mean(axis=1)) > 330)  # about -40 dBFS
        return samples[loud[0] * 320:(loud[-1] + 1) * 320]

    def write(name, pieces, references, scored_seconds):
        with wave.open(str(folder / (name + '.wav')), 'wb') as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(16000)
            for piece in pieces:
                audio.writeframes(piece)
        (folder / (name + '.rttm')).write_text(''.join(
            f'SPEAKER {name} 1 {start:.3f} {length:.3f} <NA> <NA> {speaker} <NA> <NA>\n'
            for start, length, speaker in references))
        (folder / (name + '.uem')).write_text(f'{name} 1 0.000 {scored_seconds:.3f}\n')

    for name, speakers, minutes in (('ko4', 4, 10), ('ko8', 8, 12), ('ko10', 10, 12), ('ko4long', 4, 60)):
        chooser = random.Random(name)
        chosen = ranked[:speakers]
        remaining = {speaker: [] for speaker in chosen}
        pieces, references, position, previous, count = [], [], 0.0, None, 0
        while position < minutes * 60:
            # The first round brings every speaker in; after that the order is random.
            speaker = chosen[count] if count < len(chosen) else chooser.choice([c for c in chosen if c != previous])
            if not remaining[speaker]:
                remaining[speaker] = chooser.sample(pool[speaker], len(pool[speaker]))
            samples = decode(remaining[speaker].pop())
            gap = np.zeros(int(chooser.uniform(0.2, 1.0) * 16000), dtype='<i2')
            pieces += [samples.tobytes(), gap.tobytes()]
            references.append((position, len(samples) / 16000, 'zeroth' + speaker))
            position += (len(samples) + len(gap)) / 16000
            previous, count = speaker, count + 1
        write(name, pieces, references, position)

    pieces, references, position = [], [], 0.0
    for meeting in MEETINGS['test']:
        with wave.open(str(folder / (meeting + '.wav')), 'rb') as audio:
            pieces.append(audio.readframes(audio.getnframes()))
        references += [(position + float(f[3]), float(f[4]), f[7]) for f in
                       (line.split() for line in (folder / (meeting + '.rttm')).read_text().splitlines())]
        position += duration(folder / (meeting + '.wav'))
    write('amiall', pieces, references, position)


# Measurement --------------------------------------------------------------------------------------

def duration(path):
    with wave.open(str(path), 'rb') as audio:
        return audio.getnframes() / audio.getframerate()


def timed(argv, environment, label):
    """Wall time, including model loading, and the peak physical footprint of one process."""
    started = time.monotonic()
    done = subprocess.run(['/usr/bin/time', '-l', *argv], capture_output=True, text=True, env=environment)
    wall = time.monotonic() - started
    if done.returncode:
        raise SystemExit(f'{label} failed:\n' + done.stderr[-3000:] + done.stdout[-1000:])
    footprint = re.search(r'(\d+)\s+peak memory footprint', done.stderr)
    resident = re.search(r'(\d+)\s+maximum resident set size', done.stderr)
    peak = max(int(match.group(1)) for match in (footprint, resident) if match)
    return {'wall_seconds': round(wall, 1), 'peak_gb': round(peak / 1e9, 2)}


def measured(argv, request, work, label, offline=True):
    """Run one worker on a request and measure it."""
    from src.core.speech.local.runtime import worker_environment
    folder = work / 'runs'
    folder.mkdir(parents=True, exist_ok=True)
    request_path = folder / (label + '.request.json')
    output = folder / (label + '.output.json')
    output.unlink(missing_ok=True)
    request_path.write_text(json.dumps({**request, 'output': str(output)}))
    cost = timed([*argv, str(request_path)], worker_environment(offline), label)
    return json.loads(output.read_text(encoding='utf-8')), cost


def normalize(text):
    text = unicodedata.normalize('NFKC', text).lower()
    return ' '.join(''.join(' ' if unicodedata.category(c)[0] in 'PSZC' else c for c in text).split())


def distance(reference, hypothesis):
    """Levenshtein distance between two sequences (Myers' bit-parallel algorithm)."""
    if not reference:
        return len(hypothesis)
    positions = {}
    for index, item in enumerate(reference):
        positions[item] = positions.get(item, 0) | 1 << index
    mask = (1 << len(reference)) - 1
    last = 1 << (len(reference) - 1)
    positive, negative, score = mask, 0, len(reference)
    for item in hypothesis:
        match = positions.get(item, 0)
        diagonal = (((match & positive) + positive) ^ positive) | match | negative
        horizontal_positive = negative | ~(diagonal | positive) & mask
        horizontal_negative = positive & diagonal
        if horizontal_positive & last:
            score += 1
        if horizontal_negative & last:
            score -= 1
        horizontal_positive = (horizontal_positive << 1 | 1) & mask
        horizontal_negative = (horizontal_negative << 1) & mask
        positive = horizontal_negative | ~(diagonal | horizontal_positive) & mask
        negative = horizontal_positive & diagonal
    return score


def error_rates(reference, hypothesis):
    reference, hypothesis = normalize(reference), normalize(hypothesis)
    words = reference.split()
    characters = reference.replace(' ', '')
    return {'cer': round(100 * distance(characters, hypothesis.replace(' ', '')) / len(characters), 2),
            'wer': round(100 * distance(words, hypothesis.split()) / len(words), 2),
            'reference_words': len(words), 'reference_characters': len(characters)}


def record(work, entry):
    with (work / 'results.jsonl').open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(entry, ensure_ascii=False) + '\n')
    print(json.dumps(entry, ensure_ascii=False))


def asr(work, args):
    from src.core.speech.local import runtime
    from src.core.speech.local.adapter import LocalAdapter
    from src.core.speech.local.engines import ENGINES
    engine = ENGINES['local/' + args.engine]
    setup = runtime.ready(engine.name)
    folder = work / 'fleurs' / args.language
    audio = folder / 'audio.wav'
    result, cost = measured(LocalAdapter().worker_command(engine, setup),
                            LocalAdapter().worker_request(engine, setup, audio, args.language),
                            work, f'asr-{engine.name}-{args.language}')
    seconds = duration(audio)
    words = result.get('words') or []
    record(work, {'kind': 'asr', 'engine': engine.name, 'language': args.language, 'audio_seconds': round(seconds),
                  'clips': CLIPS, **error_rates((folder / 'reference.txt').read_text(encoding='utf-8'), result['text']),
                  **cost, 'speed': round(seconds / cost['wall_seconds'], 1), 'words_with_times': len(words),
                  'checkpoint': engine.checkpoint, 'revision': engine.revision})


def whispermlx(work, args):
    """The alternative pipeline for the Whisper engine: VAD chunks, MLX Whisper, wav2vec2 alignment."""
    from src.core.speech.local import runtime
    from src.core.speech.local.engines import ENGINES
    engine = ENGINES['local/whisper-large-v3-turbo']
    model = runtime.hub() / ('models--' + engine.checkpoint.replace('/', '--')) / 'snapshots' / engine.revision
    folder = work / 'fleurs' / args.language
    argv = ['uv', 'run', '-q', '--no-project', '--python', '3.12', '--with', f'whispermlx=={WHISPERMLX}', 'python',
            '-I', str(Path(__file__).with_name('benchmark_whispermlx.py'))]
    result, cost = measured(argv, {'audio': str(folder / 'audio.wav'), 'language': args.language, 'model': str(model)},
                            work, f'asr-whispermlx-{args.language}', offline=False)
    seconds = duration(folder / 'audio.wav')
    record(work, {'kind': 'asr', 'engine': f'whispermlx {WHISPERMLX}', 'language': args.language,
                  'audio_seconds': round(seconds), 'clips': CLIPS,
                  **error_rates((folder / 'reference.txt').read_text(encoding='utf-8'), result['text']),
                  **cost, 'speed': round(seconds / cost['wall_seconds'], 1),
                  'words_with_times': len(result['words']), 'words_total': result['words_total'],
                  'checkpoint': engine.checkpoint, 'revision': engine.revision})


def diar(work, args):
    from src.core.speech.local import runtime
    from src.core.speech.local.diarization import DEFAULTS as DIARIZATION_DEFAULTS
    setup = runtime.ready(runtime.DIARIZE)
    options = {**DIARIZATION_DEFAULTS, 'device': args.device, 'segmentation_step': args.segmentation_step,
               'segmentation_batch_size': args.batch_size, 'embedding_batch_size': args.batch_size}
    for meeting in MEETINGS[args.set]:
        audio = work / 'ami' / (meeting + '.wav')
        speakers = len({line.split()[7] for line in (work / 'ami' / (meeting + '.rttm')).read_text().splitlines()})
        hints = {'num_speakers': speakers} if args.oracle_speakers else {}
        label = f'diar-{meeting}-{args.device}-{args.segmentation_step}-{args.batch_size}-{int(args.oracle_speakers)}'
        result, cost = measured(runtime.command(runtime.DIARIZE, 'pyannote.py'),
                                {'audio': str(audio), **options, **hints, 'model': setup['model']}, work, label)
        record(work, {'kind': 'diar', 'system': 'pyannote community-1', 'set': args.set, 'meeting': meeting,
                      'device': args.device, 'segmentation_step': args.segmentation_step,
                      'batch_size': args.batch_size, 'oracle_speakers': args.oracle_speakers,
                      'audio_seconds': round(duration(audio)), 'reference_speakers': speakers, **cost,
                      'output': str(work / 'runs' / (label + '.output.json'))})


def fluid(work, args):
    """The Core ML port of community-1, through FluidAudio's own CLI (built separately)."""
    revision = args.cli_revision
    for meeting in MEETINGS[args.set]:
        audio = work / 'ami' / (meeting + '.wav')
        label = f'fluid-{meeting}-{args.segmentation_step}'
        output = work / 'runs' / (label + '.json')
        output.parent.mkdir(parents=True, exist_ok=True)
        output.unlink(missing_ok=True)
        cost = timed([str(args.cli), 'process', str(audio), '--mode', 'offline', '--step-ratio',
                      str(args.segmentation_step), '--output', str(output)], None, label)
        segments = json.loads(output.read_text())['segments']
        turns = [{'start': segment['startTimeSeconds'], 'end': segment['endTimeSeconds'],
                  'speaker': segment['speakerId']} for segment in segments]
        normalized = work / 'runs' / (label + '.output.json')
        normalized.write_text(json.dumps({'turns': turns, 'overlapping_turns': turns}))
        reference = (work / 'ami' / (meeting + '.rttm')).read_text().splitlines()
        record(work, {'kind': 'diar', 'system': 'FluidAudio ' + revision, 'set': args.set, 'meeting': meeting,
                      'device': 'coreml', 'segmentation_step': args.segmentation_step, 'batch_size': None,
                      'oracle_speakers': False, 'audio_seconds': round(duration(audio)),
                      'reference_speakers': len({line.split()[7] for line in reference}), **cost,
                      'output': str(normalized)})


def nemotron(work, args):
    from src.core.speech.local import runtime
    from src.core.speech.local.engines import NEMOTRON_CHECKPOINT, NEMOTRON_REVISION
    if args.action == 'nemotron':
        runtime.ready(runtime.NEMOTRON)
        argv = runtime.command(runtime.NEMOTRON, 'nemotron.py')
        system, device, checkpoint, revision = 'Nemotron 3 (MLX)', 'mlx', NEMOTRON_CHECKPOINT, NEMOTRON_REVISION
    else:
        argv = ['uv', 'run', '-q', '--no-project', '--python', '3.12', '--with', f'transformers=={TRANSFORMERS}',
                '--with', 'torch', 'python', '-I', str(Path(__file__).with_name('benchmark_nemotron_source.py'))]
        system, device = 'Nemotron 3 (source, transformers)', 'mps'
        checkpoint, revision = 'nvidia/Nemotron-3-Diarization', '52a432672732425e4c19765b9fec9b5810e6f4ba'
    for meeting in MEETINGS[args.set]:
        audio = work / 'ami' / (meeting + '.wav')
        label = f'{args.action}-{meeting}'
        _, cost = measured(argv, {'audio': str(audio), 'checkpoint': checkpoint, 'revision': revision}, work, label,
                           offline=args.action == 'nemotron')
        reference = (work / 'ami' / (meeting + '.rttm')).read_text().splitlines()
        record(work, {'kind': 'diar', 'system': system, 'set': args.set, 'meeting': meeting, 'device': device,
                      'segmentation_step': None, 'batch_size': None, 'oracle_speakers': False,
                      'audio_seconds': round(duration(audio)),
                      'reference_speakers': len({line.split()[7] for line in reference}), **cost,
                      'output': str(work / 'runs' / (label + '.output.json'))})


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('action', choices=('data', 'mix', 'asr', 'whispermlx', 'diar', 'fluid', 'nemotron', 'nemotron-source'))
    parser.add_argument('work', type=Path)
    parser.add_argument('--engine')
    parser.add_argument('--language', choices=tuple(FLEURS_CONFIG), default='en')
    parser.add_argument('--set', choices=tuple(MEETINGS), default='test')
    parser.add_argument('--device', default='mps')
    parser.add_argument('--segmentation-step', type=float, default=0.1)
    parser.add_argument('--batch-size', type=int, default=32)
    parser.add_argument('--oracle-speakers', action='store_true')
    parser.add_argument('--cli', type=Path, help='fluid: path of the built fluidaudiocli')
    parser.add_argument('--cli-revision', default='unknown', help='fluid: FluidAudio commit that was built')
    args = parser.parse_args()
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    if args.action == 'data':
        for language in FLEURS_CONFIG:
            fleurs(work, language)
        ami(work)
    elif args.action == 'mix':
        mix(work)
    elif args.action.startswith('nemotron'):
        nemotron(work, args)
    elif args.action == 'asr':
        asr(work, args)
    elif args.action == 'whispermlx':
        whispermlx(work, args)
    elif args.action == 'fluid':
        fluid(work, args)
    else:
        diar(work, args)


if __name__ == '__main__':
    main()
