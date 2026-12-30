"""
Command-line interface for Open-Scribe
"""

import argparse
import copy
import hashlib
import re
import json
import os
import sys
from pathlib import Path

from src.core.config.settings import Config
from src.core.speech.checkpoint import ASRResponseError,file_sha,write_json
from src.core.runtime.database import TranscriptionDatabase
from src.integrations.downloader import YouTubeDownloader
from src.core.speech.transcribers.openai import WhisperAPITranscriber, GPT4OTranscriber, GPT4OMiniTranscriber
from src.core.speech.transcribers.youtube import YouTubeTranscriptAPITranscriber
from src.core.speech.transcribers.whisper_cpp import WhisperCppTranscriber
from src.core.speech.validators import validate_youtube_url, is_local_audio_file
from src.core.presentation.files import sanitize_filename, save_text_file, copy_to_downloads
from src.core.postprocess.summary import generate_summary, format_summary_output
from src.core.postprocess.subtitles import convert_transcript_to_srt
from src.core.postprocess.translator import SubtitleTranslator
from src.integrations import notion as notion

def language_code(value):
    if not re.fullmatch('[A-Za-z]{2,3}(-[A-Za-z]{2,4})?',value):
        raise argparse.ArgumentTypeError('language code required, for example ko')
    return value.lower()


def spoken_language(value):
    """--language: a two-letter code, or yue."""
    return value.lower() if value.lower()=='yue' else language_code(value)


def saved_status(job,name):
    """A field of the status record next to a job's saved transcript."""
    path=(job or {}).get('transcript_path')
    if not path:return None
    status=Path(path).with_name(Path(path).stem+'_asr_status.json')
    try:return json.loads(status.read_text(encoding='utf-8')).get(name)
    except (OSError,ValueError):return None


def saved_translation_target(job):
    """Target language of the Soniox translation inside a job's saved transcript."""
    path=(job or {}).get('transcript_path')
    if not path:return None
    status=Path(path).with_name(Path(path).stem+'_asr_status.json')
    try:return json.loads(status.read_text(encoding='utf-8')).get('translation_target')
    except (OSError,ValueError):return None


def response_digest(data):
    return hashlib.sha256(json.dumps(data,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def note_new_response(job,response,data,language=None):
    """A response about to be stored is newer than the saved transcript: the next run must build on it.

    The note names the response, so it means nothing if the run stops before the response is stored. `language`
    is the one an on-device result is found again under.
    """
    path=Path(job['transcript_path'])
    status=path.with_name(path.stem+'_asr_status.json')
    try:record=json.loads(status.read_text(encoding='utf-8'))
    except (OSError,ValueError):record={}
    record['pending']={'response':str(response),'sha256':response_digest(data),'language':language}
    write_json(status,record)


def unfinished_response(job):
    """The note of a stored response that no saved transcript was made from yet, or None."""
    note=saved_status(job,'pending')
    if not note:return None
    try:stored=json.loads(Path(note['response']).read_text(encoding='utf-8'))
    except (OSError,ValueError):return None
    return note if response_digest(stored)==note['sha256'] else None


def explain_unfinished(job,args,notion_state):
    """Say which of the job's other results still come from the transcript before the new response."""
    print('\n[INFO] 앞선 실행이 새 전사 응답을 받은 뒤 끝나지 못했습니다. 이번 실행은 저장한 응답으로 새 전사를 마무리합니다.')
    stale=[(name,flag) for name,flag,old in (
        ('요약','--summary',job.get('summary_completed')),
        ('SRT','--srt',job.get('srt_completed') and not args.srt),
        ('번역','--translate',job.get('translation_path') and not args.translate)) if old]
    names=[name for name,_ in stale]+(['Notion 페이지'] if notion_state.exists() else [])
    if not names:return
    print(f'[WARN] 기존 {", ".join(names)}는 이전 전사 기준입니다.')
    if stale:
        print(f'  다시 만들기: 같은 명령에 --force {" ".join(flag for _,flag in stale)} (전사부터 다시 하며, 호스팅 엔진은 다시 과금합니다).')
    if notion_state.exists():
        print(f'  Notion 새 페이지: {notion_state} 를 지운 뒤 --force로 실행합니다. 기존 페이지는 Notion에서 직접 정리하세요.')


def same_recording(root,job,source):
    """Whether a job was made from this local file: by its path, else by its content in the saved responses.

    A moved file, or one named by another relative path, is still the same recording.
    """
    if Path(job['url']).resolve()==Path(source).resolve():return True
    names={job['engine'],job['engine'].split('/',1)[-1]};sha=None
    for path in Path(root).glob('.asr-cache/*/source.json'):
        try:identity=json.loads(path.read_text(encoding='utf-8'));model=identity['contract']['model']
        except (OSError,ValueError,KeyError,TypeError):continue
        if model not in names:continue
        sha=sha or file_sha(source)
        if identity.get('source_sha256')==sha:return True
    return False


def waiting_request(root,source,engine):
    """A request for this recording and engine that is still recorded as unfinished, or None.

    Returns (its state, the cache identity it was made under, whether its response is already stored).
    """
    found=[]
    for state in Path(root).glob('.asr-cache/*/pending.json'):
        try:
            pending=json.loads(state.read_text(encoding='utf-8'))
            identity=json.loads((state.parent/'source.json').read_text(encoding='utf-8'))
            if identity['contract']['model']==engine and set(pending)-{'file'}:
                found.append((pending,identity,state.parent/'0.json'))
        except (OSError,ValueError,KeyError,TypeError):continue
    if not found or not source or not Path(source).is_file():return None
    sha=file_sha(source)
    for pending,identity,saved in found:
        if identity.get('source_sha256')!=sha:continue
        try:response=json.loads(saved.read_text(encoding='utf-8'))
        except (OSError,ValueError):response={}
        stored=any(pending.get(key) and response.get(field)==pending[key] for key,field in
                   (('rid','rid'),('interaction_id','id'),('transcription_id','transcription_id')))
        return pending,identity['contract'],stored
    return None


def warn_waiting(job,waiting):
    """Say how to go on from an unfinished request without paying for more than has to be."""
    pending,contract,stored=waiting
    request=next((pending[key] for key in ('rid','interaction_id','transcription_id') if pending.get(key)),None)
    named=f'요청({request})' if request else '요청'
    head=f'\n[WARN] 이 녹음의 {named}이 끝나지 않은 상태로 남아 있고, 저장된 전사는 이 요청의 결과가 아닙니다.'
    # Another language is another request: without it the advice would send, and bill, a new one.
    language=''
    if contract['model'].startswith('daglo/'):
        from src.core.speech.daglo import LANGUAGES
        code=(contract.get('options') or {}).get('language')
        language=next((' --language '+short for short,full in LANGUAGES.items() if full==code),'')
    if stored:
        print(f'{head} 응답은 이미 저장돼 있습니다. 다시 보내지 않고 만들려면 scr repair {job["id"]} 를 실행하세요.')
    elif pending.get('failed'):
        print(f'{head} 서비스가 이 파일을 거절했습니다({pending["failed"]}). 파일을 고치거나, 같은 파일을 다시 보내려면 '
              f'--force --discard-pending{language} 옵션을 붙이세요 (다시 과금됩니다).')
    elif request:
        print(f'{head} 결과를 받으려면 같은 명령에 --force{language} 옵션을 붙이세요 (같은 설정이면 다시 보내지 않고 이어받습니다).')
    elif pending.get('file_id'):
        print(f'{head} 업로드까지만 기록돼 있습니다. 같은 명령에 --force를 붙이면 그 업로드로 이어갑니다.')
    else:
        print(f'{head} 결과를 알 수 없으며 과금됐을 수 있습니다. 다시 보내려면 --force --discard-pending{language} 옵션을 붙이세요.')


def back_up(paths):
    """Copy each existing file beside itself before a rerun writes over it. An earlier copy is never replaced."""
    copies=[]
    for path in paths:
        if not path.is_file():continue
        data=path.read_bytes()
        name=f'{path.stem}_before_{hashlib.sha256(data).hexdigest()[:12]}'
        target,number=path.with_name(name+path.suffix),1
        while target.exists() and target.read_bytes()!=data:
            number+=1;target=path.with_name(f'{name}_{number}{path.suffix}')
        if not target.exists():
            target.write_bytes(data)
            copies.append((path,target))
    return copies


def drop_unchanged(copies):
    """Remove the copies this run made of files that ended up as they were."""
    for path,target in copies:
        if path.is_file() and path.read_bytes()==target.read_bytes():target.unlink()
        else:print(f'[INFO] 바뀌기 전 파일을 남겼습니다: {target}')


def stage_options():
    from src.core.providers.models import stage
    return stage('asr').get('options',{})


def record_speakers(job,speakers,notes):
    """Change only what the status record says about speakers; the files may carry the user's edits."""
    path=Path(job['transcript_path'])
    status=path.with_name(path.stem+'_asr_status.json')
    try:before=json.loads(status.read_text(encoding='utf-8'))
    except (OSError,ValueError):before={}
    record={key:value for key,value in before.items() if key!='notes'}
    record['speakers']=speakers
    if notes:record['notes']=notes
    if record!=before:write_json(status,record)


def accept_service_labels(job):
    """The labels left by a failed local step are now what was asked for."""
    record_speakers(job,'builtin',None)
    print('\n[INFO] 저장된 전사의 서비스 화자 표시를 그대로 씁니다.')


def print_notes(notes):
    from src.core.speech.gemini import FALLBACK,note_text
    for note in notes or []:print(('[WARN] ' if note['code']==FALLBACK else '[INFO] ')+note_text(note))


def asr_status_record(text_sha256,issues,cache_path,translation_target,language=None,speakers=None,notes=None):
    record={'text_sha256':text_sha256,'issues':issues,'cache_path':cache_path}
    if translation_target:record['translation_target']=translation_target
    if language:record['language']=language
    if speakers:record['speakers']=speakers
    if notes:record['notes']=notes
    return record


class ChosenEngine(argparse.Action):
    """Remember that the engine was named on the command line, not taken from the settings."""
    def __call__(self, parser, namespace, values, option_string=None):
        namespace.engine = values
        namespace.engine_chosen = True


def create_argument_parser():
    """Create and configure argument parser"""

    parser = argparse.ArgumentParser(
        prog='open-scribe',
        description='Open-Scribe: YouTube Video Transcription Tool',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='''
Examples:
  openscribe ls         # 최근 10건
  scr ls 20             # 최근 20건
  %(prog)s "https://www.youtube.com/watch?v=VIDEO_ID"
  %(prog)s "URL" --engine whisper-api --summary
  %(prog)s "URL" --parallel 4  # For playlists

Settings:
  ~/.config/open-scribe/settings.json
  OPEN_SCRIBE_SETTINGS selects another settings file.
  CLI flags override defaults for this execution only.
  openscribe config show / config validate
        '''
    )

    from src import __version__
    parser.add_argument('--version',action='version',version='%(prog)s '+__version__)
    parser.add_argument('input', nargs='?', default=None,
                        help='YouTube video/playlist URL or local audio file path')

    parser.add_argument(
        '--update-key',
        action='store_true',
        help='설정된 키 파일 경로의 관리 방법 안내'
    )

    parser.add_argument(
        '--engine', '-e',
        default=Config.ENGINE,
        action=ChosenEngine,
        choices=Config.AVAILABLE_ENGINES,
        help=f'Transcription engine (default: {Config.ENGINE})'
    )

    parser.add_argument(
        '--stream', '-s',
        action='store_true',
        default=Config.ENABLE_STREAM,
        help=f'Stream transcription output (default: {Config.ENABLE_STREAM})'
    )

    parser.add_argument(
        '--no-stream',
        action='store_false',
        dest='stream',
        help='Disable streaming output'
    )

    parser.add_argument(
        '--downloads', '-d',
        action='store_true',
        default=Config.COPY_TO_DOWNLOADS,
        help=f'Copy to Downloads folder (default: {Config.COPY_TO_DOWNLOADS})'
    )

    parser.add_argument('--no-downloads',dest='downloads',action='store_false',help='이번 실행에서는 복사하지 않음')

    parser.add_argument(
        '--summary',
        action='store_true',
        default=Config.ENABLE_SUMMARY,
        help=f'Generate AI summary (default: {Config.ENABLE_SUMMARY})'
    )
    parser.add_argument(
        '--no-summary',
        action='store_false',
        dest='summary',
        help='Disable AI summary'
    )

    parser.add_argument(
        '--translate',
        action='store_true',
        default=Config.ENABLE_TRANSLATE,
        help=f'Translate transcript/SRT (default: {Config.ENABLE_TRANSLATE})'
    )
    parser.add_argument(
        '--no-translate',
        action='store_false',
        dest='translate',
        help='Disable translation'
    )

    parser.add_argument('--language',metavar='LANG',type=spoken_language,
                        help='로컬 엔진(local/*)과 daglo/stt-async 전용: 음성 언어, 예: ko. stages.asr.options.language보다 우선')

    parser.add_argument(
        '--translate-to',
        metavar='LANG',
        type=language_code,
        help='전사와 함께 번역 (soniox 또는 google/gemini-4-live-translate 전용, 예: ko). --translate(LLM 번역)와 별개'
    )

    parser.add_argument(
        '--verbose', '-v',
        action='store_true',
        default=Config.VERBOSE,
        help=f'Verbose output (default: {Config.VERBOSE})'
    )

    parser.add_argument(
        '--timestamp', '-t',
        action='store_true',
        default=Config.INCLUDE_TIMESTAMP,
        help=f'Include timestamps (default: {Config.INCLUDE_TIMESTAMP})'
    )
    parser.add_argument(
        '--no-timestamp',
        action='store_false',
        dest='timestamp',
        help='Disable timestamps'
    )

    parser.add_argument(
        '--srt',
        action='store_true',
        default=Config.GENERATE_SRT,
        help=f'Generate SRT subtitles (default: {Config.GENERATE_SRT})'
    )
    parser.add_argument(
        '--no-srt',
        action='store_false',
        dest='srt',
        help='Disable SRT generation'
    )

    parser.add_argument(
        '--audio',
        action='store_true',
        default=Config.KEEP_AUDIO,
        help=f'Keep audio file (default: {Config.KEEP_AUDIO})'
    )

    parser.add_argument(
        '--video',
        action='store_true',
        default=Config.DOWNLOAD_VIDEO,
        help=f'Download video (default: {Config.DOWNLOAD_VIDEO})'
    )
    parser.add_argument(
        '--no-video',
        action='store_false',
        dest='video',
        help='Do not download video'
    )

    parser.add_argument(
        '--force', '-f',
        action='store_true',
        help='Force re-transcription even if exists'
    )

    parser.add_argument(
        '--discard-pending',
        action='store_true',
        help='Soniox, Gemini, Daglo: give up unfinished work on this file and submit it again (billed again). '
             'For the Gemini Live engines this discards the parts already finished and paid for'
    )

    parser.add_argument(
        '--parallel', '-p',
        type=int,
        metavar='N',
        help='Process playlist videos in parallel (N workers)'
    )

    return parser


def update_api_key() -> int:
    print('settings.json의 providers.openai.api_key_file에 기존 키 파일 경로를 지정하세요. 키 값은 설정에 넣지 않습니다.')
    return 0


def get_transcriber(engine: str, config: Config):
    """
    Get appropriate transcriber based on engine name

    Args:
        engine: Engine name
        config: Configuration object

    Returns:
        BaseTranscriber: Transcriber instance
    """
    from src.core.providers.models import ASR_MODELS
    if engine in ASR_MODELS:
        from src.core.speech.transcribers.modern import ModernTranscriber
        return ModernTranscriber(config,engine)
    # Resolve aliases
    engine = config.ENGINE_ALIASES.get(engine, engine)

    transcribers = {
        'whisper-api': WhisperAPITranscriber,
        'gpt-4o-transcribe': GPT4OTranscriber,
        'gpt-4o-mini-transcribe': GPT4OMiniTranscriber,
        'youtube-transcript-api': YouTubeTranscriptAPITranscriber,
        'whisper-cpp': WhisperCppTranscriber,
    }

    transcriber_class = transcribers.get(engine)
    if not transcriber_class:
        raise ValueError(f"Unknown engine: {engine}")

    return transcriber_class(config)

def process_single_video(input_path: str, args, config: Config) -> bool:
    """
    Process a single video or local audio file

    Args:
        input_path: Video URL or local audio file path
        args: Command line arguments
        config: Configuration object

    Returns:
        bool: True if successful
    """
    if args.downloads and config.DOWNLOADS_PATH is None:
        raise ValueError('복사하려면 settings.json에 copy_to_path를 지정하세요.')

    translate_to=getattr(args,'translate_to',None)
    if translate_to and not args.engine.startswith(('soniox/','google/gemini-4-live-translate')):
        print("Error: --translate-to requires --engine soniox/stt-async-v6 or google/gemini-4-live-translate")
        return False
    if translate_to and args.engine.startswith('soniox/') and len(translate_to)!=2:
        print("Error: Soniox takes a two-letter language code, for example ko")
        return False

    if getattr(args,'language',None) and not args.engine.startswith(('local/','daglo/')):
        print("Error: --language requires a local engine (--engine local/...) or daglo/stt-async")
        return False

    # Check if input is a local audio file
    is_local_file = is_local_audio_file(input_path)

    if is_local_file:
        # For local files, disable certain options
        args.audio = False
        args.video = False
        args.srt = False
        print(f"Local audio file detected: {input_path}")
    else:
        # Validate URL for YouTube videos
        if not validate_youtube_url(input_path):
            print(f"Error: Invalid YouTube URL or audio file: {input_path}")
            return False

    # Initialize components
    db = TranscriptionDatabase(config.DB_PATH)
    downloader = None
    video_info = None

    if is_local_file:
        # For local files, create basic info
        file_path = Path(input_path)
        video_id = f"local_{file_path.stem}"
        video_title = file_path.stem
        print(f"Title: {video_title}")
        print(f"File: {input_path}")
    else:
        # For YouTube videos, get video info
        downloader = YouTubeDownloader(config.AUDIO_PATH, config.VIDEO_PATH, config.TEMP_PATH, cookies_browser=config.COOKIES_BROWSER)
        print("\nExtracting video information...")
        video_info = downloader.get_video_info(input_path)
        if not video_info:
            print("Error: Could not extract video information")
            return False

        video_id = video_info['id']
        video_title = video_info['title']
        print(f"Title: {video_title}")
        print(f"Duration: {video_info['duration']} seconds")
        print(f"Uploader: {video_info['uploader']}")

    # Check for existing job and progress
    existing_job = db.get_job_progress(video_id, args.engine)
    others = [job for job in db.other_transcripts(video_id, args.engine) if Path(job.get('transcript_path') or '').is_file()]
    # A changed default must not pay again for a recording that is already transcribed, nor replace its text.
    # The arguments are copied: the next recording of a playlist starts from the default again.
    # Captions are not a transcription of the audio, and a local file of the same name can be another recording.
    former_jobs = [job for job in others if job['engine'] != 'youtube-transcript-api']
    usable = [job for job in former_jobs if not is_local_file or same_recording(config.TRANSCRIPT_PATH, job, input_path)]
    done = existing_job and existing_job.get('transcription_completed')
    if former_jobs and not usable and not done and not getattr(args, 'engine_chosen', False) and not args.force:
        print(f"\n[INFO] 같은 이름의 녹음을 {former_jobs[0]['engine']}로 전사한 적이 있지만 이 파일인지 확인되지 않아 "
              f"{args.engine}로 새로 전사합니다. 이전 파일은 _before_ 이름으로 남깁니다.")
    sent = existing_job and waiting_request(config.TRANSCRIPT_PATH,
                                            input_path if is_local_file else existing_job.get('download_path'), args.engine)
    if (usable and not getattr(args, 'engine_chosen', False) and not args.force and not translate_to and not sent
            and not done):
        # The file holds the text of the engine that wrote it last.
        former = max(usable, key=lambda job: str(job.get('updated_at') or ''))
        print(f"\n[INFO] 이미 {former['engine']}로 전사한 녹음이라 그 결과를 씁니다. 지금 기본 엔진으로 새로 전사하려면 "
              f"--engine {args.engine} 을 지정하세요 (호스팅 엔진은 과금).")
        args = copy.copy(args)
        args.engine = former['engine']
        existing_job = former
        others = [job for job in others if job is not former]
    job_id = None
    # A saved transcript without the requested translation cannot satisfy this run.
    retranslate = bool(translate_to and existing_job and existing_job.get('transcription_completed')
                       and saved_translation_target(existing_job) != translate_to)
    if retranslate:
        print(f"\n[INFO] 저장된 전사에 {translate_to} 번역이 없어 전사를 다시 실행합니다")

    def report_waiting():
        if existing_job and existing_job.get('transcription_completed') and not args.force:
            waiting = waiting_request(config.TRANSCRIPT_PATH,
                                      input_path if is_local_file else existing_job.get('download_path'), args.engine)
            if waiting: warn_waiting(existing_job, waiting)

    # A run stopped after its response arrived leaves a saved transcript older than that response.
    unfinished = None
    if (args.engine.startswith(('local/','daglo/','soniox/','google/gemini-transcribe-1')) and not args.force and existing_job
            and existing_job.get('transcription_completed') and Path(existing_job.get('transcript_path') or '').is_file()):
        unfinished = unfinished_response(existing_job)

    # Nor can one heard in another language (local engines and Daglo).
    language = None
    if args.engine.startswith(('local/','daglo/')):
        language = getattr(args,'language',None) or (config.DATA['stages']['asr']['options']['language'] or '').lower() or None
    relanguage = bool(language and existing_job and existing_job.get('transcription_completed')
                      and (unfinished['language'] if unfinished else saved_status(existing_job,'language')) != language)
    if relanguage:
        print(f"\n[INFO] 저장된 전사의 언어가 {language}가 아니어서 다시 전사합니다")
        retranslate = True

    # Gemini file model, Soniox, Daglo and on-device engines: speakers can be redone without sending or recognising again.
    from src.core.speech import gemini
    respeaker = False
    made = None
    if ((args.engine == gemini.FILE_MODEL or args.engine.startswith(('local/','daglo/','soniox/'))) and not args.force and not retranslate and existing_job
            and existing_job.get('transcription_completed') and Path(existing_job.get('transcript_path') or '').is_file()):
        made = saved_status(existing_job,'speakers')
        if unfinished:
            respeaker = True
            explain_unfinished(existing_job,args,config.TRANSCRIPT_PATH/f'.notion_job_{existing_job["id"]}.json')
        elif args.engine.startswith('soniox/') and not (made and made.startswith(('local ','fallback'))):
            # Soniox jobs made before local speakers existed hold the service's labels and no record of it.
            from src.core.providers.models import stage
            options=stage('asr').get('options',{})
            respeaker = options.get('diarize') is not False and gemini.local_diarization(options,'soniox')
            if respeaker:
                print('\n[INFO] 로컬 화자 분리를 골랐으므로 저장된 전사 응답으로 화자 단계만 다시 합니다 (요약은 다시 만들지 않습니다)')
        elif made=='fallback' and gemini.speaker_setting(stage_options(),args.engine)=='builtin':
            accept_service_labels(existing_job)
        elif made:
            from src.core.providers.models import stage
            respeaker, former = gemini.speakers_changed(made,stage('asr').get('options',{}),args.engine)
            if former:
                print(f'\n[INFO] 이 작업의 화자는 {former[0]}로 나눴고 지금 기본값은 {former[1]}입니다. 다시 나누려면 '
                      'stages.asr.options.provider_options.local.diarizer를 지정하세요 (저장한 전사를 씁니다).')
            if respeaker and made in ('pending','fallback'):
                print('\n[INFO] 끝내지 못한 화자 단계를 저장된 전사 응답으로 다시 합니다 (요약은 다시 만들지 않습니다)')
            elif respeaker:
                print('\n[INFO] 화자 설정이 바뀌어 저장된 전사 응답으로 화자 단계만 다시 합니다 (요약은 다시 만들지 않습니다)')

    # A run that goes back through the request takes up what is waiting itself: what is left is reported after it.
    if not (retranslate or respeaker):
        report_waiting()

    if existing_job:
        job_id = existing_job['id']
        if not args.force:
            print("\n[DB] Checking existing progress...")
            # If fully completed, just return
            if existing_job['status'] == 'completed' and existing_job['transcription_completed'] and not retranslate and not respeaker:
                print(f"[OK] Transcription already completed: {existing_job['transcript_path']}")
                print_notes(saved_status(existing_job,'notes'))
                if ((not args.summary or existing_job['summary_completed'])
                        and (not args.srt or existing_job.get('srt_completed'))
                        and (not args.translate or existing_job.get('translation_path'))):
                    print("[OK] All requested tasks already completed")
                    return True
    else:
        # Create new job
        job_id = db.create_job(video_id, input_path, video_title, args.engine)

    try:
        transcription = None
        transcript_path = None
        failed_stages = []
        # Handle audio file
        audio_file = None
        if is_local_file:
            # For local files, use the file directly
            audio_file = input_path
            print(f"\n[OK] Using local audio file: {audio_file}")
            # Update download status
            db.update_download_status(job_id, True, audio_file)
        else:
            # For YouTube videos, download if needed.
            # downloader is always set in the non-local branch above; local files
            # never reach here (this narrows Optional for static analysis).
            assert downloader is not None
            if args.video:
                print("\nDownloading video...")
                video_file = downloader.download_video(input_path)
                if video_file:
                    print(f"Video saved: {video_file}")

            # Download audio (skip for YouTube Transcript API)
            if args.engine != 'youtube-transcript-api':
                if existing_job and existing_job.get('download_completed') and not args.force:
                    if existing_job.get('download_path') and Path(existing_job['download_path']).exists():
                        print("\n[OK] Download already completed (using cached file)")
                        audio_file = existing_job['download_path']
                    else:
                        print("\n[WARNING] Previous download missing, re-downloading...")

                if not audio_file:
                    print("\nDownloading audio...")
                    audio_file = downloader.download_audio(input_path, keep_original=args.audio)
                    if not audio_file:
                        print("Error: Failed to download audio")
                        db.update_job_status(job_id, 'failed')
                        return False
                    # Update download status
                    db.update_download_status(job_id, True, audio_file)
            else:
                print("\n[OK] Skipping audio download (using YouTube Transcript API)")

        # Transcribe (check if already transcribed)
        transcription = None
        transcript_path = None
        asr_issues=[];asr_cache=None
        safe_title = sanitize_filename(video_title)
        speaker_path=config.TRANSCRIPT_PATH/f'{safe_title}_diarization.json'
        asr_status_path=config.TRANSCRIPT_PATH/f'{safe_title}_asr_status.json'
        from src.core.speech.labels import save_context,restore_context,replace_names,digest

        translation_target=None;recorded_language=None  # the language the saved transcript was heard in
        speakers_made=None;asr_notes=[]
        def load_saved(quiet=False):
            nonlocal transcription,transcript_path,speaker_path,asr_status_path,translation_target,recorded_language
            nonlocal speakers_made,asr_notes,asr_issues,asr_cache
            if existing_job.get('transcript_path') and Path(existing_job['transcript_path']).exists():
                print("\n[CACHE] 저장된 전사 결과 사용")
                transcript_path = Path(existing_job['transcript_path'])
                speaker_path=transcript_path.with_name(transcript_path.stem+'_diarization.json')
                asr_status_path=transcript_path.with_name(transcript_path.stem+'_asr_status.json')
                transcription = transcript_path.read_text(encoding='utf-8')
                transcription=restore_context(speaker_path,transcription,args.engine)
                if asr_status_path.exists():
                    import json
                    status_record=json.loads(asr_status_path.read_text())
                    if status_record.get('text_sha256')==digest(transcription):
                        translation_target=status_record.get('translation_target')
                        recorded_language=status_record.get('language')
                        speakers_made=status_record.get('speakers');asr_notes=status_record.get('notes',[])
                        if not quiet:print_notes(asr_notes)
                        asr_issues=status_record.get('issues',[]);asr_cache=status_record.get('cache_path')
                        if asr_issues:
                            from src.core.speech.checkpoint import ASRResult
                            if type(transcription) is str:transcription=ASRResult(transcription)
                            transcription.asr_issues=asr_issues
                            if args.engine.startswith('local/'):
                                from src.core.speech.local.adapter import warning_text
                                for issue in asr_issues:
                                    if issue['code'] in ('language_mixed','language_uncertain','untimed_text','untranscribed_segment'):
                                        print('[WARN] '+warning_text(args.engine,issue))
                    elif existing_job['status']=='partial':
                        raise ASRResponseError('Partial transcript metadata changed; review it before retrying')
                elif existing_job['status']=='partial':
                    raise ASRResponseError('Partial transcript metadata missing; review it before retrying')
            else:
                print("\n[WARNING] Previous transcription missing, re-transcribing...")

        if existing_job and existing_job.get('transcription_completed') and not args.force and not retranslate and not respeaker:
            load_saved()

        # A speaker-only rerun replaces files the user may have edited, and leaves a published Notion page alone.
        copies=[]
        notion_kept=config.TRANSCRIPT_PATH/f'.notion_job_{job_id}.kept'
        if args.force:notion_kept.unlink(missing_ok=True)

        fresh=not transcription
        if fresh:
            print(f"\nTranscribing with {args.engine}...")
            transcriber = get_transcriber(args.engine, config)

            if not transcriber.is_available():
                reason=transcriber.missing_key() if hasattr(transcriber,'missing_key') else 'check configuration'
                print(f"Error: {args.engine} is not available: {reason}.")
                db.update_job_status(job_id, 'failed')
                return False

            from src.core.speech.transcribers.modern import ModernTranscriber
            refresh_kwargs=({'refresh':args.force,'translation_target':translate_to,'discard_pending':args.discard_pending,
                             'language':getattr(args,'language',None)}
                            if isinstance(transcriber,ModernTranscriber) else {})
            local_engine=args.engine.startswith('local/')
            if (refresh_kwargs and (local_engine or args.engine.startswith(('daglo/','soniox/')) or args.engine==gemini.FILE_MODEL)
                    and existing_job and existing_job.get('transcription_completed') and existing_job.get('transcript_path')):
                refresh_kwargs['on_response']=lambda response,data:note_new_response(
                    existing_job,response,data,language)
            if respeaker:
                refresh_kwargs['cached_only']=True
                # A translation asked for on the command line is part of what the saved response is found under.
                if args.engine.startswith('soniox/') and not translate_to:
                    refresh_kwargs['translation_target']=saved_translation_target(existing_job)
                # The saved result is found under the language it was made with, also one given only on the command line.
                if args.engine.startswith(('local/','daglo/')) and not language:
                    language=unfinished['language'] if unfinished else saved_status(existing_job,'language')
                    refresh_kwargs['language']=language
            try:
                # YouTube Transcript API uses URL directly, not audio file
                if args.engine == 'youtube-transcript-api':
                    if is_local_file:
                        print("Error: YouTube Transcript API cannot be used with local files")
                        db.update_job_status(job_id, 'failed')
                        return False
                    transcription = transcriber.transcribe(
                        input_path,  # Pass URL directly for YouTube API
                        stream=args.stream,
                        return_timestamps=args.timestamp,
                        **refresh_kwargs
                    )
                else:
                    transcription = transcriber.transcribe(
                        audio_file,
                        stream=args.stream,
                        return_timestamps=args.timestamp,
                        **refresh_kwargs
                    )
            except gemini.NeedsPayment as error:
                print(f'[INFO] {error}')
                report_waiting()
                # The run stops here, so say what else was asked for and is still missing.
                undone=[name for name,wanted in (
                    ('요약',args.summary and not existing_job.get('summary_completed')),
                    ('SRT',args.srt and not existing_job.get('srt_completed')),
                    ('번역',args.translate and not existing_job.get('translation_path'))) if wanted]
                if undone:print(f'[WARN] 함께 요청한 작업({", ".join(undone)})은 실행하지 않았습니다. '
                                '저장한 화자 설정으로 되돌리고 다시 실행하거나 --force를 쓰세요.')
                return existing_job['status'] == 'completed' and not undone
            except Exception:
                db.update_job_status(job_id,'failed')
                raise
            asr_issues=getattr(transcription,'asr_issues',[])
            asr_cache=getattr(transcription,'asr_cache',None)
            translation_target=getattr(transcription,'translation_target',None)
            speakers_made=getattr(transcription,'speaker_setting',None)
            asr_notes=getattr(transcription,'asr_notes',[])

            if not transcription or not transcription.strip():  # Check for empty transcription
                print("Error: Transcription failed")
                db.update_job_status(job_id, 'failed')
                return False

            # A speaker rerun that fell back brings nothing the saved transcript does not have: leave the files.
            earlier=bool(made and made.startswith('local '))
            keep=(respeaker and not unfinished
                  and (earlier and getattr(transcription,'kept_local',False)
                       or speakers_made=='fallback' and (earlier or made in (None,'builtin','fallback'))))
            if keep:
                fresh,notes=False,asr_notes
                load_saved(quiet=True)
                # An earlier local result stays on record as it was, so that the next run tries again.
                if made is None or made in ('builtin','fallback'):
                    speakers_made,asr_notes='fallback',notes
                    record_speakers(existing_job,speakers_made,asr_notes)
                print(f'\n[INFO] 저장된 전사와 파일을 그대로 둡니다: {transcript_path}')
                respeaker=False
                if ((not args.summary or existing_job['summary_completed']) and (not args.srt or existing_job.get('srt_completed'))
                        and (not args.translate or existing_job.get('translation_path')) and existing_job['status']=='completed'):
                    return True

        if fresh:
            # Save transcription
            transcript_path = config.TRANSCRIPT_PATH / f"{safe_title}.txt"
            # Not by path: after a repair the other job points at its own corrected file.
            if respeaker or others:
                names=[safe_title+ending for ending in ('.txt','_diarization.json','_summary.txt',
                                                        '_speaker_names.json','.srt','.ko.txt','.ko.srt')]
                folders=[config.TRANSCRIPT_PATH]+([config.DOWNLOADS_PATH] if args.downloads else [])
                copies=back_up([folder/name for folder in folders for name in names])
            if respeaker:
                if notion.is_configured() or (config.TRANSCRIPT_PATH/f'.notion_job_{job_id}.json').exists():
                    if unfinished:notion_kept.write_text('transcript')
                    else:notion_kept.touch()
            save_text_file(transcription, transcript_path)
            save_context(speaker_path,transcription)
            print(f"\nTranscript saved: {transcript_path}")

            recorded_language=language
            write_json(asr_status_path, asr_status_record(digest(transcription), asr_issues, asr_cache, translation_target, recorded_language, speakers_made, asr_notes))
            # Update transcription status
            db.update_transcription_status(job_id, True, str(transcript_path))

        # A saved transcript remains usable if any later stage fails.
        db.update_job_status(job_id, 'partial')

        # Generate summary if requested
        summary_text = None
        if args.summary:
            if existing_job and existing_job.get('summary_completed') and not args.force and not retranslate:
                print("\n[OK] Summary already generated")
                summary_text = existing_job.get('summary')
            else:
                print("\n[SUMMARY] Generating summary...")
                summary_text = generate_summary(transcription, verbose=args.verbose)
                if summary_text:
                    mapping=getattr(summary_text,'speaker_mapping',{})
                    if getattr(summary_text,'speaker_proposals',None):
                        import json
                        report={'source_sha256':digest(transcription),'mapping':mapping,
                                'proposals':summary_text.speaker_proposals,'human_confirmed':False}
                        report_path=config.TRANSCRIPT_PATH/f'{safe_title}_speaker_names.json'
                        save_text_file(json.dumps(report,ensure_ascii=False,indent=2),report_path)
                        print(f'{report_path}에 있는 화자 메모리를 갱신했습니다.')
                    if mapping:
                        named=replace_names(transcription,mapping)
                        raw_path=config.TRANSCRIPT_PATH/f'{safe_title}_raw_{digest(transcription)[:12]}.txt'
                        if not raw_path.exists():save_text_file(transcription,raw_path)
                        save_text_file(named,transcript_path)
                        transcription=named
                        write_json(asr_status_path, asr_status_record(digest(transcription), asr_issues, asr_cache, translation_target, recorded_language, speakers_made, asr_notes))
                        print(f'Speaker labels updated: {transcript_path} (inferred; original: {raw_path})')
                    if asr_issues:
                        summary_text=f'[확인 필요 전사 기반 요약: ASR 확인 필요 항목 {len(asr_issues)}개가 있습니다.]\n\n'+str(summary_text)
                    # Save summary to file
                    summary_path = config.TRANSCRIPT_PATH / f"{safe_title}_summary.txt"
                    formatted_summary = format_summary_output(summary_text, video_title)
                    save_text_file(formatted_summary, summary_path)
                    print(f"Summary saved: {summary_path}")

                    # Copy to downloads if requested
                    if args.downloads:
                        summary_download = copy_to_downloads(summary_path, config.DOWNLOADS_PATH)
                        if summary_download:
                            print(f"Summary copied to: {summary_download}")

                    db.update_summary_status(job_id, True, summary_text)
                else:
                    failed_stages.append("summary")
                    print("Warning: Summary generation failed")
                    db.update_summary_status(job_id, False, None)

        if respeaker and summary_text is None:
            summary_text = existing_job.get('summary')

        # Generate SRT if requested
        srt_path = None
        if args.srt and transcript_path:
            try:
                print("\n[SRT] Generating SRT subtitles...")
                srt_path = convert_transcript_to_srt(transcript_path)
                if not srt_path or not Path(srt_path).is_file():
                    raise ValueError("SRT output missing")
                print(f"SRT saved: {srt_path}")
                db.update_srt_status(job_id, True, str(srt_path))
                if args.downloads:
                    srt_download = copy_to_downloads(srt_path, config.DOWNLOADS_PATH)
                    if srt_download:
                        print(f"SRT copied to: {srt_download}")
            except Exception as e:
                failed_stages.append("srt")
                srt_path = None
                print(f"Warning: Failed to generate SRT: {e}")

        # Translate if requested (transcript and/or SRT)
        if args.translate:
            try:
                translator = SubtitleTranslator(config)
                # Prefer SRT translation when available
                if srt_path and srt_path.exists():
                    print("\n[TRANSLATE] Translating SRT...")
                    translated_srt, ok = translator.translate_srt(srt_path.read_text(encoding='utf-8'), verbose=args.verbose)
                    if ok:
                        srt_ko_path = srt_path.with_name(f"{srt_path.stem}.ko.srt")
                        save_text_file(translated_srt, srt_ko_path)
                        db.update_job_field(job_id, "translation_path", str(srt_ko_path))
                        print(f"Translated SRT saved: {srt_ko_path}")
                        if args.downloads:
                            srt_ko_download = copy_to_downloads(srt_ko_path, config.DOWNLOADS_PATH)
                            if srt_ko_download:
                                print(f"Translated SRT copied to: {srt_ko_download}")
                else:
                    print("\n[TRANSLATE] Translating transcript...")
                    translated_text, ok = translator.translate_text(transcription, preserve_timestamps=True, verbose=args.verbose)
                    if ok:
                        ko_path = config.TRANSCRIPT_PATH / f"{safe_title}.ko.txt"
                        save_text_file(translated_text, ko_path)
                        db.update_job_field(job_id, "translation_path", str(ko_path))
                        print(f"Translated transcript saved: {ko_path}")
                        if args.downloads:
                            ko_download = copy_to_downloads(ko_path, config.DOWNLOADS_PATH)
                            if ko_download:
                                print(f"Translated transcript copied to: {ko_download}")
                if not ok:
                    failed_stages.append("translation")
            except Exception as e:
                failed_stages.append("translation")
                print(f"Warning: Translation failed: {e}")

        # Copy transcript to downloads if requested (after summary/SRT so files are together)
        if args.downloads and transcript_path:
            download_path = copy_to_downloads(transcript_path, config.DOWNLOADS_PATH)
            if download_path:
                print(f"\nTranscript copied to: {download_path}")

        # Save to Notion if configured
        if notion_kept.exists() and notion.is_configured():
            published=(config.TRANSCRIPT_PATH/f'.notion_job_{job_id}.json').exists()
            print('\n[NOTION] 화자를 다시 나눈 작업이라 Notion과 키워드 추출을 건너뜁니다. '
                  +('Notion에는 보내지 않았습니다.' if not published else
                    '기존 Notion 페이지는 이전 전사 기준 그대로 둡니다.' if notion_kept.read_text()=='transcript' else
                    '기존 Notion 페이지는 이전 화자 표시를 그대로 둡니다.'))
        elif transcription and transcription.strip() and notion.is_configured():
            print("\n[NOTION] Saving to Notion...")
            from src.core.postprocess.keywords import extract_keywords
            keyword_source = summary_text or transcription
            print("[NOTION] Extracting keywords...")
            keywords = extract_keywords(keyword_source)
            if keywords:
                print(f"[NOTION] Keywords: {', '.join(keywords)}")

            srt_text = None
            if srt_path and srt_path.exists():
                srt_text = srt_path.read_text(encoding='utf-8')
            duration = video_info.get('duration') if not is_local_file and video_info else None
            from datetime import datetime
            from src.core.speech.gemini import page_notice
            page_id = notion.save_to_notion(
                title=video_title,
                url=None if is_local_file else input_path,
                engine=args.engine,
                status='partial' if asr_issues or failed_stages else 'completed',
                state_path=config.TRANSCRIPT_PATH / f'.notion_job_{job_id}.json',
                transcript=transcription,
                summary=summary_text,
                srt=srt_text,
                duration=duration,
                keywords=keywords,
                created_at=datetime.now().strftime("%Y-%m-%d"),
                notice=page_notice(asr_notes),
            )
            if page_id:
                print(f"[NOTION] Saved: https://notion.so/{page_id.replace('-', '')}")
            else:
                failed_stages.append("notion")
                print("[NOTION] Failed to save (check NOTION_API_KEY and NOTION_DATABASE_ID)")

        # Update overall job status
        if transcription and transcription.strip():  # Check for non-empty transcription
            write_json(asr_status_path, asr_status_record(digest(transcription), asr_issues, asr_cache, translation_target, recorded_language, speakers_made, asr_notes))
            db.update_job_status(job_id, 'partial' if asr_issues or failed_stages else 'completed', str(transcript_path), summary_text)

        drop_unchanged(copies)
        if retranslate or respeaker:
            report_waiting()

        # Clean up temp audio if not keeping
        if (not is_local_file and not asr_issues and not failed_stages and speakers_made!='fallback' and not args.audio
                and audio_file and Path(audio_file).exists()):
            try:
                Path(audio_file).unlink()
            except OSError:
                pass

        if asr_issues:
            print(f'\n[PARTIAL] ASR 확인 필요 항목 {len(asr_issues)}개가 있습니다. 결과: {transcript_path} / 상태: {asr_status_path}')
            return False

        if failed_stages:
            print(f"[PARTIAL] Failed stages: {', '.join(failed_stages)}")
            return False

        # Only show success message if transcription actually succeeded
        if transcription and transcription.strip():  # Check for non-empty transcription
            print("\n[SUCCESS] Transcription completed successfully!")
            return True
        else:
            print("\n[ERROR] Transcription failed!")
            return False
    except BaseException:
        saved_job = db.get_job_by_id(job_id)
        db.update_job_status(job_id, 'partial' if saved_job and saved_job.get('transcription_completed') else 'failed')
        raise


def main():
    """Main entry point"""

    if len(sys.argv)>1 and sys.argv[1]=='config':
        from src.core.presentation.configuration import main as configuration_main
        return configuration_main(sys.argv[2:])
    if len(sys.argv)>1 and sys.argv[1]=='ls':
        from src.core.presentation.list_jobs import main as list_main
        return list_main(sys.argv[2:],Config.DB_PATH)

    if len(sys.argv) > 1 and sys.argv[1] == 'models':
        from src.core.speech.catalog import main as catalog_main
        return catalog_main()
    if len(sys.argv) > 1 and sys.argv[1] == 'local':
        from src.core.speech.local.cli import main as local_main
        return local_main(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == 'repair':
        from src.core.speech.repair import main as repair_main
        return repair_main(sys.argv[2:])

    # Parse arguments
    parser = create_argument_parser()
    args = parser.parse_args()

    # 설정 유틸리티: API 키 교체 후 종료
    if args.update_key:
        return update_api_key()

    # 전사에는 input이 필요하다
    if not args.input:
        parser.error("input(YouTube URL 또는 로컬 오디오 경로)이 필요합니다. "
                     "API 키만 교체하려면 --update-key 를 사용하세요.")

    # Initialize configuration
    config = Config()

    try:
        # Create necessary directories
        config.create_directories()

        # Validate configuration
        config.validate()

        # Process input
        print(f"[START] Starting transcription: {args.input}")
        print(f"Engine: {args.engine}")

        # Check if input is a local file
        if is_local_audio_file(args.input):
            # Process local file
            if not process_single_video(args.input, args, config):
                return 1
        else:
            # Check if playlist
            downloader = YouTubeDownloader(config.AUDIO_PATH, config.VIDEO_PATH, config.TEMP_PATH, cookies_browser=config.COOKIES_BROWSER)

            if downloader.is_playlist(args.input):
                print("\n[PLAYLIST] Playlist detected!")
                playlist_items = downloader.get_playlist_items(args.input)

                if not playlist_items:
                    print("Error: Could not extract playlist items")
                    return 1

                print(f"Found {len(playlist_items)} videos")

                # Process playlist videos
                if args.parallel:
                    # TODO: Implement parallel processing
                    print(f"Parallel processing with {args.parallel} workers not yet implemented")

                # Sequential processing
                success_count = 0
                for i, item in enumerate(playlist_items, 1):
                    print(f"\n{'='*60}")
                    print(f"Video {i}/{len(playlist_items)}: {item['title']}")
                    print(f"{'='*60}")

                    if process_single_video(item['url'], args, config):
                        success_count += 1

                print(f"\n[COMPLETE] Processed {success_count}/{len(playlist_items)} videos successfully")

            else:
                # Single video
                if not process_single_video(args.input, args, config):
                    return 1

        return 0

    except ASRResponseError as e:
        print(f'Transcription error: {e}')
        return 1
    except ValueError as e:
        print(f"Configuration error: {e}")
        return 1
    except Exception as e:
        print(f"Error: {e}")
        if args.verbose:
            import traceback
            traceback.print_exc()
        return 1

if __name__ == "__main__":
    sys.exit(main())
