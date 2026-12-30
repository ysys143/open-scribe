"""On-device engines: what each one is, which languages it takes and which checkpoint it runs."""
from dataclasses import dataclass, field


def _codes(text):
    return frozenset(text.split())


@dataclass(frozen=True)
class Engine:
    model: str                     # open-scribe model id
    runtime: str                   # environment prepared by `local setup`
    worker: str                    # file in workers/
    languages: frozenset = None    # None: any language
    language_required: bool = False
    checkpoint: str = None
    revision: str = None
    options: dict = field(default_factory=dict)

    @property
    def name(self):
        return self.model.split('/', 1)[1]


COHERE_LANGUAGES = _codes('ar de el en es fr it ja ko nl pl pt vi zh')

# TinyASR ships one model per language group; the first pack listed for a language is the one used.
TINYASR_PACKS = (
    'am', 'ar', 'be', 'bg-sr-hr-bs-sl-mk', 'bn', 'el', 'en-es-it-pt', 'en-ru-uk', 'en-fa', 'en-km', 'fa',
    'fr-de', 'gu-bn-pa-si-or-as', 'he', 'hi-mr-ur', 'hu-fi-et', 'id-ms', 'ja', 'ka-hy', 'kk-ky', 'ko', 'ku',
    'lt-lv', 'mn', 'my', 'nl-sv-no-da-is-af', 'pl-cs-sk', 'ro-sq', 'ta-te-kn-ml', 'tg', 'th-lo', 'tk',
    'tr-az', 'tt-ba', 'uz', 'vi', 'yue', 'zh')


def tinyasr_pack(language):
    if language in ('ru', 'uk'):
        return 'en-ru-uk'
    for pack in TINYASR_PACKS:
        if language in pack.split('-'):
            return pack
    return None


TINYASR_LANGUAGES = frozenset(code for pack in TINYASR_PACKS for code in pack.split('-'))

ENGINES = {engine.model: engine for engine in (
    Engine('local/whisper-large-v3-turbo', 'whisper', 'whisper.py',
           checkpoint='mlx-community/whisper-large-v3-turbo',
           revision='a4aaeec0636e6fef84abdcbe3544cb2bf7e9f6fb'),
    Engine('local/tinyasr', 'tinyasr', 'tinyasr.py', languages=TINYASR_LANGUAGES,
           checkpoint='TelegramMessenger/TinyASR', revision='0b8ad96c026b90e3d47e20fa2b3d7b0c87a68239',
           options={'source': 'https://github.com/dkaraush/tinyasr.git',
                    'commit': 'c2e03f26442ab2e4b9e14c3919a85eede2f86d84'}),
    # The system reports which locales it has; the helper refuses the others.
    Engine('local/apple-speech', 'apple', 'apple.swift', language_required=True),
    Engine('local/cohere-transcribe-2', 'mlx-audio', 'cohere.py', languages=COHERE_LANGUAGES,
           language_required=True, checkpoint='mlx-community/cohere-transcribe-2.0-8bit',
           revision='062c60e1cbad7fdb2591235b569fb8ba6b709f8b'),
    Engine('local/cohere-transcribe-2-nano', 'mlx-audio', 'cohere.py', languages=COHERE_LANGUAGES,
           language_required=True, checkpoint='mlx-community/cohere-transcribe-2.0-nano-8bit',
           revision='a672c2ff33b580749bd81473b4526a1a0b021e9f'),
)}

LOCAL_MODELS = tuple(ENGINES)

DIARIZATION_CHECKPOINT = 'pyannote/speaker-diarization-community-1'
DIARIZATION_REVISION = '3533c8cf8e369892e6b79ff1bf80f7b0286a54ee'
# MLX conversion of nvidia/Nemotron-3-Diarization (OpenMDW-1.1).
NEMOTRON_CHECKPOINT = 'mlx-community/Nemotron-3-Diarization'
NEMOTRON_REVISION = '59ed2dbfc1346dcea9d423c71306a3a2499c568f'


def check_language(engine, language):
    """The language to run with, or an error before any audio is processed."""
    code = language.lower() if language else None
    if code is None:
        if engine.language_required:
            raise ValueError(f'{engine.model} needs a language: pass --language or set stages.asr.options.language')
        return None
    if engine.languages is not None and code not in engine.languages:
        raise ValueError(f'{engine.model} does not support language {code}; supported: '
                         + ' '.join(sorted(engine.languages)))
    return code
