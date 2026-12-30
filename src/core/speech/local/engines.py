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

# Whisper's own list; anything else would only fail inside the worker.
WHISPER_LANGUAGES = _codes(
    'en zh de es ru ko fr ja pt tr pl ca nl ar sv it id hi fi vi he uk el ms cs ro da hu ta no th ur hr '
    'bg lt la mi ml cy sk te fa lv bn sr az sl kn et mk br eu is hy ne mn bs kk sq sw gl mr pa si km sn '
    'yo so af oc ka be tg sd gu am yi lo uz fo ht ps tk nn mt sa lb my bo tl mg as tt haw ln ha ba jw su '
    'yue')

ENGINES = {engine.model: engine for engine in (
    Engine('local/whisper-large-v3-turbo', 'whisper', 'whisper.py', languages=WHISPER_LANGUAGES,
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

# SHA-256 of each compressed file at the pinned revision, as published by the Hub.
TINYASR_SHA256 = {
    'am.tzf': '51a75b6df8bdc1b1d220015c5a9849499dfe63b8e1c59b7e9d4fa5777f6bb827',
    'ar.tzf': 'ab77dcb6a17fd2b4b0d0ecf1534f6b1147ab28dbabcd6e5a4c4340bdd5eeb4e3',
    'be.tzf': '550c75a2e67f7d9a8f9a294a30d174ea3d4e6823035ce7905581f034c406f744',
    'bg-sr-hr-bs-sl-mk.tzf': '5a0818f88129b4ca15a6e5684901329a056661d9b8b8025d69ac8bb242d9d189',
    'bn.tzf': 'acf676cdf33b97072f83224a5af7af105f1a4d86d7e448b6a4afc5d387cba791',
    'el.tzf': 'd3f8672c1908d2bcc34c92ee33b32ea89deea0c0e94559b923d5b4a7f3cc2361',
    'en-es-it-pt.tzf': '7f2dcfcf16abd076769291aff538afa48ae08697c1ec69b90c7b9896f28b2e20',
    'en-fa.tzf': '026ec5da9f9eede7619f2c18e1fe2766a389dd6368f998572d2edc7cb9e36411',
    'en-km.tzf': '3c967ecf85208ef859f8610084df306b844f01a82f072aeda1413f960774d590',
    'en-ru-uk.tzf': '5215d4e6c90b9c119f1267862d83833ba5b6ea9c28c5df4ebefe4265e26f2f53',
    'fa.tzf': '88dce8f9af55e337f325834222808017fe5764a35e5a8ac52375b4779808e71f',
    'fr-de.tzf': 'bad824503ae2250abab9004e36e863746e540209e01200a2294314e185a6b226',
    'gu-bn-pa-si-or-as.tzf': '5199fb8981ed019731d7baa1b078043607814b9c10ee76f0ef741a4583d9c83d',
    'he.tzf': 'dcda824d137c690816796803af6dfccaab82beb3a1d9387e446803b12aa2d365',
    'hi-mr-ur.tzf': 'e3e961db0dfb0fc7508b70015280a1e7aae97d5a458840ca08b7d475e59a94ed',
    'hu-fi-et.tzf': '1a9748a89206e1dd0d34111d36e9c26e6ce81118da9258287601adcaaebca353',
    'id-ms.tzf': '5f4dc3a9a59b4ffbac3dfcef3cbd487c1859cb3967f38c1400e7a85230ae7eac',
    'ja.tzf': 'a45ae9ceefd835f445129186d305162ee40a2c7603b2c8bd762e4a51cbb303d7',
    'ka-hy.tzf': '28977ea8f4dae34968e1bc8f717dc8c34773fdbad97e5991c4fa369e22e5d73b',
    'kk-ky.tzf': '9af0bc3bb49824d7c5e02a9f81118b19d5d8984af75479a8ab18e8e0ccc7bd12',
    'ko.tzf': '90628502ceb88b0d06f7d47a0d01f2a2c5be7ff5df940050c8a58837396a24f0',
    'ku.tzf': '142e1985f19571e75761fecd7d40d27d67f6c21090e4245cdebbb28205b08ae8',
    'lt-lv.tzf': '908d833e27a77289c20ff114b9567e45836d33eb7b79af037df649906b7d6991',
    'mn.tzf': '4ad0c074a4996f2e7de27a96504b5967fb53dc218b1c701c7c7b34d87f50f295',
    'my.tzf': 'd0deec7b8c745e5f66424c3b98e745d300b0c5f881372a040216dfcbdffda7ce',
    'nl-sv-no-da-is-af.tzf': 'f3953e13b986071c11fc333ae6d9ca973fc0a67e9364fb5203e4ac7082e8d234',
    'pl-cs-sk.tzf': '66ecf9a7b787e9dc77e8b1eb56357e38f309101ea8c531825b34961f8da891fd',
    'ro-sq.tzf': '3ded1e7a2330cf38ebabbf1521d90f91ab6f3c32fbf01be009910fc190546d91',
    'silero_vad.onnx': '4f4fd094f7d05a852d037c5c190c91fd2c0b87047f4f788da63ad7322e7fbc13',
    'ta-te-kn-ml.tzf': '650a602c38c3472f0edc7aed79419fa059dc1b8887dc2e49e2333503add04853',
    'tg.tzf': '362f72d70df36b7c7dfeb78b440165d2c3035468dcb39eed0997aa371ebe2f69',
    'th-lo.tzf': '0293cfe94a3a344c308365e348570427d6436f7bcc737da961d69eedc4c2b7d8',
    'tinylid.bin': '40237963d6012b31ac8a62a3efe887f0a1a1a07ed6dd99bf0b3e48b739029876',
    'tk.tzf': '17c8a03f92f6a80f3d20536fea81b685b8fe801f7b2226c767cf0f27fb27c967',
    'tr-az.tzf': '8c24de3262e4615cb0734a32be7ebf9e48eaddf60d9a9bfd4f95d16bb0691a78',
    'tt-ba.tzf': '3417ec872ce7cd9fff0935534a01d788d05b66d5c3e1b6c84f2b46d020442052',
    'uz.tzf': '28593eb4d94907077162a508c3953913e25ee1ae7e1c49888812e86e4a955546',
    'vi.tzf': '57435cb0ccc03aabd571b15fe550dcb5474f7abc75d4e7f541aaa7d5cf6d25fe',
    'yue.tzf': '8e7cce5aed5c546930259bb7f0eb5073b72194c2a403775b5b30e00c32fec29e',
    'zh.tzf': '533cd1ccf30fc6f4e0308dfa81f80f0323bacc51a927c1850a24e7a8e176bb59',
}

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


DIARIZER_NAMES = ('nemotron-3', 'community-1')


def check_local_settings(local):
    """Refuse a wrong provider_options.local value before any audio is read."""
    def number(value):
        return type(value) in (int, float)

    def whole(value):
        return type(value) is int and value > 0

    rules = {'diarizer': lambda v: v in DIARIZER_NAMES,
             'overlap_min_seconds': lambda v: number(v) and v >= 0,
             'overlap_merge_gap': lambda v: number(v) and v >= 0,
             'device': lambda v: v in ('mps', 'cpu'),
             'segmentation_step': lambda v: number(v) and 0 < v <= 1,
             'segmentation_batch_size': whole, 'embedding_batch_size': whole,
             'num_speakers': whole, 'min_speakers': whole, 'max_speakers': whole}
    for name, value in local.items():
        if name not in rules:
            raise ValueError('unknown provider_options.local setting: ' + name)
        if name == 'diarizer' and not rules[name](value):
            raise ValueError('unknown diarizer: ' + str(value) + '; choose ' + ' or '.join(DIARIZER_NAMES))
        if not rules[name](value):
            raise ValueError(f'provider_options.local.{name}: invalid value {value!r}')
    if local.get('min_speakers', 0) > local.get('max_speakers', float('inf')):
        raise ValueError('provider_options.local.min_speakers: larger than max_speakers')
