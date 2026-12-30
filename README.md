# Open-Scribe 0.4.0

Homebrew 0.2.4의 CLI·출력·파일 처리에 최신 모델 연결을 적용한 소스 버전입니다.

```sh
openscribe ls       # 최근 10건
scr ls 20           # 최근 20건
scr "https://youtu.be/VIDEO_ID"
scr "/path/to/audio.wav" --no-summary
scr "URL" --engine elevenlabs/scribe-v2 --timestamp --srt
scr "/path/to/meeting.m4a" --engine soniox/stt-async-v6   # 화자 분리
scr "/path/to/meeting.m4a" --engine soniox/stt-async-v6 --translate-to ko   # 화자 분리 + 번역
scr "/path/to/meeting.m4a" --engine daglo/stt-async   # 화자 분리(한국어 서비스). 올린 녹음은 삭제할 수 없음
```

기존과 같이 영상 제목을 표시하고 전사 본문을 출력하며 제목 기반 TXT·요약 파일을 만듭니다.
`--downloads`는 설정된 Downloads 경로에 제목 파일명을 그대로 복사합니다.
`--no-stream`은 전사 본문 출력을 끕니다. 요약은 기본 활성화이며 `--no-summary`로 끕니다.

- ASR 기본: `soniox/stt-async-v6`(`SONIOX_API_KEY` 필요, 최대 300분, 화자 분리 포함). 화자 표시는 사람이 많은 회의에서 자주 틀립니다
  (33명 회의에서 8명만 구분. Soniox 문서상 녹음당 최대 15명). 그런 녹음에는 [화자를 이 컴퓨터에서 나누거나](#soniox-daglo-gemini의-화자를-이-컴퓨터에서-나누기) `--engine daglo/stt-async` 등을 고르세요. 측정값은
  [비용과 오류율 비교](docs/research/2026-12/asr-pareto.md)에 있습니다. OpenAI를 쓰려면 `--engine openai/gpt-transcribe`(화자 분리 없음)
- 기본 엔진이 바뀌어도 이미 전사한 녹음은 다시 결제하지 않고 저장된 결과를 씁니다. 새 엔진으로 다시 전사하려면 `--engine`을 지정하세요.
  같은 제목의 이전 파일은 `<제목>_before_<해시>`로 남습니다
- 텍스트 기본: `openai/gpt-6-luna`, 같은 모델의 native 키가 있으면 직접 연결
- 다른 ASR 모델과 기존 엔진: `scribe --help`
- 모델 설정: `${OPEN_SCRIBE_SETTINGS:-~/.config/open-scribe/settings.json}`의 stages 모델·options
- 일반 옵션·경로·연동: 모두 `settings.json`에서 설정하며 `.env`를 자동 로드하지 않음
- 공급자 키 파일: settings.json의 `providers.<provider>.api_key_file`과 `api_key_env`로 명시

키 파일은 현재 사용자 소유·권한 600이어야 하며 지정한 키만 읽습니다. 키를 전역 export하거나
Keychain에서 자동 조회하지 않습니다. 파일을 지정하면 환경변수로 대체하지 않습니다.
요청 실패를 다른 모델·자막으로 대체하지 않습니다.

재시도 정책: OpenAI·OpenRouter·Anthropic 호출은 일시적 전송 오류(타임아웃·연결 끊김), HTTP 429·500·502·503·504,
깨진 응답 본문에 한해 최대 3회 시도합니다(대기 2초·5초, `Retry-After`가 있으면 최대 30초까지 따름).
400·401·403·404 같은 요청·인증 오류는 재시도하지 않습니다. 재시도는 `[retry]` 줄로 표시하고, 소진되면
원인(예외 종류 또는 HTTP 상태)과 시도 횟수를 밝히며 실패합니다. ElevenLabs 전체 파일 요청은 재시도하지 않습니다.
구간별 체크포인트는 그대로여서, 실패 뒤 같은 입력으로 다시 실행하면 완료한 구간은 재사용합니다.

## 설치

```sh
brew tap ysys143/open-scribe
brew install open-scribe
```

소스 설치:

```sh
bash scripts/install.sh --python python3.11
# 준비된 Python 환경을 재사용할 때
bash scripts/install.sh --venv /path/to/venv
```

설치기는 설정·키·DB를 수정하지 않습니다. 기존 대상 교체에는 `--upgrade`가 필요합니다.

저장소에서 테스트할 때는 `make test`를 씁니다. `.venv`가 없으면 만들고 `requirements.txt`를 설치한 뒤 실행합니다.
기본 설치 대상은 `~/.local/lib/open-scribe`, 명령은 `~/.local/bin/scribe`, `scr`, `openscribe`입니다.
`OPEN_SCRIBE_HOME`, `OPEN_SCRIBE_BIN_DIR`로 다른 경로를 선택할 수 있습니다.

## 로컬 엔진 (Apple Silicon)

음성을 밖으로 보내지 않고 이 컴퓨터에서 전사하고 화자를 분리합니다. 기본 설치에는 포함되지 않으며, 쓸 엔진만 따로 준비합니다.

| `--engine` | 준비 명령 | 언어 | `--language` |
| --- | --- | --- | --- |
| `local/whisper-large-v3-turbo` | `scr local setup whisper-large-v3-turbo` | Whisper 지원 언어 | 생략하면 자동 감지 |
| `local/tinyasr` | `scr local setup tinyasr --language ko --language en` | 언어팩 38종(설치한 것만) | 생략하면 자동 감지 |
| `local/apple-speech` | `scr local setup apple-speech --language ko --language en` | de en es fr it ja ko pt yue zh | 필수 |
| `local/cohere-transcribe-2` | `scr local setup cohere-transcribe-2` | ar de el en es fr it ja ko nl pl pt vi zh | 필수 |
| `local/cohere-transcribe-2-nano` | `scr local setup cohere-transcribe-2-nano` | 위와 같음 | 필수 |

```sh
scr local setup diarize          # 화자 분리(pyannote community-1, 게이트 모델. 아래 순서). ASR 모델은 받지 않습니다
scr local status                 # 준비 상태와 저장 위치
scr meeting.m4a --engine local/whisper-large-v3-turbo --language ko
```

처음 한 번, 화자 분리 모델을 받는 순서입니다.

1. https://huggingface.co/pyannote/speaker-diarization-community-1 에 로그인해 약관에 동의합니다.
2. https://huggingface.co/settings/tokens 에서 읽기 토큰을 만듭니다.
3. 토큰을 환경 변수 `HF_TOKEN`에 둔 상태로 `scr local setup diarize`를 실행합니다(이미 받은 디렉터리가 있으면 `--from`).
4. 쓸 ASR 엔진을 `scr local setup <이름>`으로 설치합니다.

- 화자 분리는 기본으로 켜집니다. 화자 분리 모델을 설치하지 않았다면 `stages.asr.options.diarize`를 `false`로 두세요.
- `settings.json`에서는 `stages.asr.model`에 같은 이름을 적고 `provider`는 `auto`(또는 `local`)로 둡니다.
- 필요한 도구: `uv`, `ffmpeg`, TinyASR은 `git`·`cargo`, Apple Speech는 macOS 26과 `swiftc`.
- 설치와 다운로드는 `local setup`에서만 합니다. 전사 중에는 오프라인으로 실행하고, 준비가 안 되었거나 지원하지 않는 언어면
  필요한 명령을 알리고 멈춥니다. 다른(유료) 엔진으로 넘어가지 않습니다. 요약·번역 설정은 전과 같이 동작하므로
  내용을 밖으로 보내지 않으려면 `--no-summary --no-translate`를 함께 쓰세요.
- `--language`(두 글자 코드 또는 `yue`)를 바꾸면 저장된 전사를 쓰지 않고 다시 전사합니다. Whisper와 TinyASR은
  생략하면 자동 감지하며, 여러 언어가 섞였거나 확신이 낮으면 경고합니다.
- `provider_options.local`은 로컬 화자 분리 설정입니다. 다른 hosted 엔진의 요청과 캐시에는 들어가지 않습니다.
- 로컬 엔진은 전사 결과를 화자 분리와 따로 저장합니다. 화자 분리가 실패하거나 분리기·설정·`diarize`를 바꾸면 같은 명령이
  화자 분리만 다시 합니다.
- 로컬 작업은 `request_timeout_seconds`에 녹음 길이의 두 배를 더한 시간을 넘기면 중단합니다. 내려받는 패키지와
  TinyASR 모델은 해시로 확인합니다. `--force`는 화자 분리도 다시 합니다.
- 저장 위치는 `<paths.data>/local`이며 `OPEN_SCRIBE_LOCAL_HOME`으로 바꿉니다. 지우면 설치가 모두 사라집니다.
### 화자 분리와 `[겹침]`

- 기본은 pyannote community-1입니다(`scr local setup diarize`, 게이트 모델). 화자 수를 지정할 수 있습니다.
- Nemotron 3 Diarization(OpenMDW-1.1)은 **화자가 적다고 아는 녹음에만** 쓰세요. 8명까지만 나누고 넘으면 오류 없이
  섞입니다. 33명이 발언한 2시간 8분 한국어 회의에서 8명만 찾아 단어의 58%에 다른 화자를 붙였고, community-1은
  32명을 찾아 1.9%였습니다(인식기 8종 평균,
  [측정 문서](docs/research/2026-12/long-korean-meeting-comparison.md)). 4명짜리 음성에서는 Nemotron이 1~2%p 낫고
  훨씬 빠릅니다(그 회의에서 12초 대 137초). 설치는 `scr local setup diarize-nemotron-3`, `settings.json`은:

  ```json
  "provider_options": {"local": {"diarizer": "nemotron-3"}}
  ```

- community-1에는 `num_speakers`, `min_speakers`, `max_speakers`, `device`, `segmentation_step`,
  `segmentation_batch_size`, `embedding_batch_size`를, 두 분리기에는 `overlap_min_seconds`, `overlap_merge_gap`을 같은
  자리에서 바꿀 수 있습니다. 이미 끝난 작업의 화자는 기본 분리기가 바뀌었다는 이유만으로 다시 나누지 않습니다.
- 두 명 이상이 동시에 말한 지점에는 `[겹침]`을 넣습니다. 겹친 말은 보통 한 사람 것만 전사되므로 빠진 말이 있을 수
  있다는 표시입니다(측정에서 겹침 안의 단어는 48~72%, 밖은 12~34%가 누락·치환). 2초 미만 겹침은 표시하지 않고(`overlap_min_seconds`),
  전사된 단어가 없는 겹침도 시각에 맞춰 표시합니다. 구간과 화자는 `<제목>_diarization.json`의 `overlaps`에
  저장합니다. 로컬 diarizer를 쓰지 않는 엔진의 출력은 바뀌지 않습니다.

측정 방법과 수치, 기본값의 근거는 [docs/local-engines.md](docs/local-engines.md)에 있습니다.

## 내부 구조

```text
src/core/config/         기존 설정과 경로
src/core/providers/      업데이트 모델과 인증·API 연결
src/core/speech/         오디오 처리와 전사 엔진
src/core/postprocess/    요약·번역·교정·자막
src/core/presentation/   CLI·진행 출력·파일 출력
src/core/runtime/        기존 DB·큐·워커
src/integrations/        YouTube 다운로드·Notion
```

`src/cli.py`, `src/config.py`는 기존 호출자의 호환 진입점입니다.
조사 리포트는 [docs/research](docs/research/2026-11/deliverables/00-synthesis.md),
이전 설계·구현 문서는 [docs/archive](docs/README.md)에 보존했습니다.

## 요약 모델의 화자 이름 적용

화자 분리 모델이 실제 화자 레이블을 반환하고 요약이 활성화된 경우, 같은 요약 요청에서
문맥상 화자 이름과 근거를 함께 받습니다. 명시적인 자기소개가 자신의 발화에 있고 인용문에
이름이 실제 포함된 후보만 적용합니다. 그 외에는 원래 레이블을 유지합니다. 이는 텍스트 기반
추정이며 사용자 확인을 뜻하지 않습니다. 화자 분리를 쓰지 않거나 `--no-summary`이면 실행하지 않습니다.

청크별 화자 번호는 별개로 취급합니다. 이름은 레이블 위치만 치환하고 발화 본문은 바꾸지 않습니다.
최종 전사·요약·번역·Notion·Downloads 사본에는 적용된 이름을 사용합니다.
원본은 `<제목>_raw_<hash>.txt`, ASR 레이블 근거는 `<제목>_diarization.json`,
이름 추정 근거와 미확정 후보는 `<제목>_speaker_names.json`에 보존합니다.
API 응답에 실제 화자 정보가 없으면 일반 요약만 수행합니다. 모델 호출을 추가하지 않습니다.

## 설정 파일 하나로 관리

```sh
openscribe config show
scr config validate
```

기본 경로는 `~/.config/open-scribe/settings.json`입니다. `OPEN_SCRIBE_SETTINGS`로 다른 JSON을
선택할 수 있습니다. 일반 설정의 우선순위는 **CLI 옵션 → JSON → 내장 기본값**입니다.
기존 `.env`나 `OPEN_SCRIBE_STREAM` 등 일반 환경변수는 읽지 않습니다. 설정은 프로세스 시작 시
선택한 파일을 기준으로 고정되며 편집 내용은 다음 CLI 실행 또는 서비스 재시작 때 반영됩니다.

```json
{
  "version": 1,
  "copy_to_path": "/absolute/path/to/copies",
  "paths": {"data": "~/.local/share/open-scribe"},
  "output": {"stream": true, "downloads": true, "timestamp": true, "keep_audio": true},
  "stages": {"summary": {"enabled": true}, "translate": {"enabled": false}},
  "providers": {"openrouter": {"api_key_env": "OPENROUTER_API_KEY", "api_key_file": "/absolute/path/to/keys.env"}}
}
```

`copy_to_path` 아래에 제목 파일명으로 복사합니다. `null`이면 복사를 끄며 내장 Downloads 경로는
없습니다. `--no-downloads`로 이번 실행만 복사를 끌 수 있습니다. 상대 경로는 JSON 파일이 있는
디렉터리를 기준으로 해석합니다. `paths`의 개별 경로를 생략하면 data 아래에서 파생합니다.
요약·번역 on/off는 `stages.<stage>.enabled`, 언어는 `options.language`에서 설정합니다.

키 값은 JSON에 넣지 않습니다. `providers`와 `integrations`의 `api_key_file`에 기존 키 파일을,
`api_key_env`에 읽을 변수명을 지정합니다. 지정한 변수의 리터럴 값만 읽으며 다른 변수는
프로세스에 주입하지 않습니다. 파일을 지정한 경우 환경변수로 대체하지 않습니다. 파일을
지정하지 않았을 때만 해당 프로세스의 명시적 인증 환경변수를 사용합니다. Keychain은 조회하지 않습니다.
Notion의 enabled·database_id, 다운로드 설정, 워커 수, Whisper 경로, bot 옵션도 JSON에 있습니다.
`--update-key`는 키 파일 관리 안내만 출력하며 파일을 쓰거나 키를 복사하지 않습니다.

업그레이드 시 설정 이전 내용은 [CHANGELOG.md](CHANGELOG.md)를 확인하세요.

## 빈 전사 응답과 중단 후 재실행

정상 응답의 text가 비어 있으면 해당 구간을 `[미전사 구간]`으로 표시하고 다음 청크를 처리합니다.
이는 무음이라는 판정이 아닙니다. 누락이 있는 결과와 요약은 부분 결과로 표시하며 작업 상태도
partial로 남습니다. 모든 청크가 비거나 응답 형식이 잘못됐으면 성공으로 처리하지 않습니다.

완료된 응답은 transcript 경로의 `.asr-cache/<내용·모델·옵션 해시>/`에 보존합니다.
중간 실패 후 같은 명령을 다시 실행하면 저장된 청크는 재호출하지 않습니다. 이전 버전에서
저장하지 않았던 응답은 복구할 수 없습니다. `--force`는 새 ASR 호출을 요청하므로 비용이 다시
발생할 수 있으며 이전 원본 응답은 캐시의 previous 디렉터리에 남습니다. 미전사 구간·캐시 경로는
`<제목>_asr_status.json`에서도 확인할 수 있습니다. 부분 결과는 확인 전 완성된 녹취로 간주하지 마세요.

## ASR 어댑터와 화자 분리 정책

`scr models`는 화자 분리 지원·미지원·미확인을 구분합니다. Scribe v2는 기본적으로 ElevenLabs
직접 API에 전체 파일을 한 번 전송하며 중간 본문 스트리밍을 강제로 끕니다. 업로드 전송량과
응답 대기 시간만 표시합니다. 서버 전사 진행률은 추정하지 않습니다.
`stages.asr.provider`로 auto/elevenlabs/soniox/daglo/openrouter/openai를 고릅니다. ElevenLabs 인증은
`providers.elevenlabs.api_key_file`과 `ELEVENLABS_API_KEY` 변수 참조를 사용합니다.
`options.diarize`는 true/false/null(null은 모델 기본값: 지원 모델은 켜고 나머지는 끔), `request_timeout_seconds`는 기본 1800초입니다.
기존 ElevenLabs provider_options는 읽기 호환되며 상충하는 diarize 설정은 오류로 처리합니다.
지원하지 않거나 미확인 모델에 화자 분리를 강제하면 호출 전에 중단합니다.

### Soniox

`soniox/stt-async-v6`는 Soniox 비동기 API로 전체 파일(최대 300분)을 전사하고 화자를 분리합니다.
`providers.soniox.api_key_file`과 `SONIOX_API_KEY` 변수 참조를 사용합니다. 언어는
`options.language`를 힌트로 보냅니다. 파일 올리기, 전사 생성, 상태 조회, 결과 저장 뒤 원격 파일과
전사 삭제 순서로 동작합니다. 올리기·생성 요청은 서버가 429로 거절했을 때만 다시 보내고, 상태·결과 조회는 일시적 오류에 재시도합니다.
중간에 끊기거나 `request_timeout_seconds`를 넘기면 같은 명령을 다시 실행해 기존 전사를 이어받습니다
(`--force`를 붙여도 같습니다). 생성 요청의 응답을 받지 못했으면 올린 파일 id로 먼저 찾아보고 없을 때만 새로 만듭니다.
끝나지 않는 작업을 버리고 새로 시작하려면 `--discard-pending`을 씁니다(다시 과금. 저장된 결과가 있으면 `--force`도 함께).
Soniox가 거절한 삭제(처리 중인 전사)는 다음 Soniox 실행에서 다시 시도합니다.

번역은 `--translate-to ko`(두 글자 언어 코드) 또는 `stages.asr.options.translation_target`으로 켭니다.
Soniox가 전사와 함께 번역하며, 문단마다 원문 아래에 `→` 줄로 붙습니다. 저장된 전사에 그 언어의 번역이 없는데
`--translate-to`를 주면 다시 전사합니다(유료). `--translate`(LLM 번역 파일)와는 별개라 둘을 함께 쓸 필요는 없습니다.

### Soniox, Daglo, Gemini의 화자를 이 컴퓨터에서 나누기

글은 서비스가 전사하고 화자만 이 컴퓨터에서 나눕니다. `scr local setup diarize`로 준비한 뒤 `settings.json`에 적습니다.
기본값은 서비스의 표시(`"builtin"`)입니다.

```json
{"stages": {"asr": {"options": {"provider_options": {"soniox": {"diarizer": "local"}}}}}}
```

`soniox` 자리에 `daglo`, `gemini`도 씁니다. 분리기(community-1 또는 `nemotron-3`)와 그 설정은 `provider_options.local`에서
고릅니다. 33명이 발언한 2시간 8분 회의에서 Soniox 자체 표시는 8명만 구분했고, Soniox의 글에 community-1을 붙이면
단어 화자 오류가 3.7%였습니다([측정 문서](docs/research/2026-12/long-korean-meeting-comparison.md)).

- 로컬을 골라도 서비스 화자 표시를 같은 요청에서 받아 저장합니다. Soniox와 Daglo는 가격이 같고, Gemini는 15분 이하
  녹음에만 요청하며 조각 7개에서 토큰이 0.14% 늘고 오류는 0.6점 이내로 오르내렸습니다(영어는 낮고 한국어는 높음).
  끝난 작업을 로컬로 바꾸거나 되돌려도 저장한 응답을 쓰며 다시 보내지 않습니다.
- Soniox 문서상 화자는 녹음당 최대 15명입니다.
- 화자는 단어 단위로 붙입니다. 공백이 단어를 나누고 문장부호는 앞 단어를 따릅니다. 일본어·중국어·태국어처럼 띄어 쓰지
  않는 글은 토큰마다 따로 붙입니다. 번역 줄은 시각이 없으므로 서비스가 같은 화자로 표시한 바로 앞 원문을 따르며,
  `[겹침]`은 번역 줄에 넣지 않습니다.
- **이 컴퓨터에서 나눌 수 없으면 실패하지 않고 저장한 서비스 표시를 씁니다.** 대상은 메모리 부족, 메모리 압박,
  GPU 한도 초과, 작업 프로세스 오류·시간 초과, 앞선 분리를 기다리는 시간(900초) 초과입니다. 왜 나누지 못했는지,
  표시가 서비스의 것이라는 점을 출력하고 `<제목>_asr_status.json`에 남깁니다.
- 그 뒤 같은 명령을 다시 실행하면 로컬 분리만 다시 시도합니다. 또 안 되면 저장한 파일을 그대로 둡니다. 서비스 표시를
  그대로 쓰려면 `diarizer`를 `"builtin"`으로 둡니다.
- Ctrl-C와 SIGTERM은 중단이며 다시 실행하면 이어집니다. 잘못된 설정과 설치하지 않은 분리기는 보내기 전에 거절합니다.
- 저장한 서비스 표시가 없으면(15분을 넘는 Gemini 녹음, 이전 버전이 화자 없이 받은 Gemini·Daglo 응답, `local/*` 엔진)
  전사를 남기고 화자 단계의 오류를 알립니다.
- YouTube 입력은 성공한 뒤 임시 음성을 지웁니다. 나중에 로컬로 바꿨을 때 다시 내려받은 파일이 다르면 저장한 응답을
  찾지 못하며, 보내지 않고 `--force`를 안내합니다.

### 로컬 화자 분리의 메모리

측정한 최대 사용량은 community-1이 28~36분 녹음 2.6 GB, 2시간 8분 녹음 4.3 GB이고, Nemotron 3는 2.0 GB와 3.5 GB입니다
(아래 보호 장치를 넣기 전 측정). 보호 장치를 넣은 뒤 2시간 8분 녹음의 community-1은 3.8 GB였습니다.

- 한 번에 하나만 실행합니다(`--parallel`, 여러 터미널 포함). 낮은 우선순위(nice 10)로 돌립니다.
- macOS에서는 시작 전에 메모리 압박이 정상이고, 사용 가능 메모리가 녹음 길이로 추정한 사용량 + 1 GB 이상이어야
  합니다. 실행 중 압박이 `critical`로 이어지면 중단합니다. 사용 중인 swap 양은 보지 않으며, 수치를 읽을 수 없으면
  그대로 진행합니다.
- community-1의 GPU(MPS) 할당에는 추정 사용량 + 2 GB의 한도를 둡니다. 넘으면 swap으로 가지 않고 배치를 줄입니다.
- community-1의 배치 크기는 자동입니다. 8로 시작하고, 8이 들어가지 않는다고 추정되면 4, 2, 1로 낮춰 시작합니다.
  실행 중 GPU 한도에 걸리면 그 단계만 절반 배치로 다시 하며, 1에서도 실패하면 위의 폴백으로 갑니다. 낮춘 경우
  한 줄로 알립니다. `segmentation_batch_size`, `embedding_batch_size`를 직접 지정하면 그 값을 바꾸지 않습니다.
  2시간 8분 회의에서 배치 8, 4, 2, 1은 3.8, 3.8, 3.5, 2.4 GB를 썼고 137, 157, 216, 356초 걸렸습니다. 화자 구간은 모두
  같았습니다([측정](docs/local-engines.md)).

### Daglo

`daglo/stt-async`는 Daglo 비동기 API로 전체 파일(최대 4시간, 2 GB)을 전사하고 화자를 분리합니다.
`providers.daglo.api_key_file`과 `DAGLO_API_KEY` 변수 참조를 사용합니다. 분당 10원(부가세 별도)입니다.

**Daglo에 올린 녹음과 전사 결과는 삭제할 수 없습니다.** API에 삭제 요청이 없고 보관 기간이 문서에 없습니다.
[Daglo API 이용약관](https://developers.daglo.ai/terms) 제13조는 입력한 데이터를 저장해 품질 개선 등에 활용할 수 있다고
정합니다(2026-12-30 확인).
지워야 할 수 있는 녹음은 보내지 마세요. 업로드할 때마다 그 직전에 한 줄로 알리며, 묻거나 멈추지 않습니다.

- 언어: `--language` 또는 `stages.asr.options.language`(두 글자). 지정하지 않으면 `ko-KR`을 보냅니다. 영어 녹음은
  `--language en`을 주세요. 지원: ko, en, ja, zh, de, fr, es, it, nl, sv, hi, ru, vi, th, id, fa, cs.
- 화자: 기본으로 켭니다. `stages.asr.options.diarize: false`로 끄거나, `provider_options.daglo.diarizer: "local"`로
  이 기기에서 나눕니다(`scr local setup diarize` 필요). 로컬을 골라도 Daglo 화자는 같은 요청에서 받아 둡니다. Daglo
  화자를 받은 녹음은 끔·로컬로 바꿔도 다시 보내지 않습니다. 화자 없이 받은 녹음(`diarize` 끔, 이전 버전의 로컬)에
  Daglo 화자를 받으려면 `--force`로 다시 보냅니다(과금).
- 지원하지 않는 파일 형식은 FLAC으로 바꿔 보냅니다.
- 중간에 끊기면 같은 명령이 같은 요청(rid)을 이어받습니다. 올리기 결과를 알 수 없으면 다시 보내지 않으며,
  과금됐을 수 있다고 알립니다. 버리고 다시 보내려면 `--discard-pending`을 씁니다(저장된 결과가 있으면 `--force`도 함께).
- Daglo가 파일 때문에 실패하면(`input_error`, `file_error`) 같은 파일은 `--discard-pending` 없이는 다시 보내지 않습니다.

### Gemini

`providers.gemini.api_key_file`과 `GEMINI_API_KEY` 변수 참조를 씁니다. 모두 Gemini API를 직접 호출합니다.

| `--engine` | 방식 | 결과 | 정가(오디오 1분, 2026-12-30) |
|---|---|---|---|
| `google/gemini-transcribe-1` | 파일 전체 | 단어 시각, 15분 이하는 화자 분리. 최대 8시간, 2 GB | 약 $0.0032 |
| `google/gemini-transcribe-live-1` | Live API | 문단 시각, 화자 분리 없음 | 약 $0.0064 |
| `google/gemini-4-live-translate` | Live API | 원문과 `→` 번역. `--translate-to` 필수 | 약 $0.0368 |

```sh
scr meeting.m4a --engine google/gemini-transcribe-1
scr meeting.m4a --engine google/gemini-transcribe-live-1
scr meeting.m4a --engine google/gemini-4-live-translate --translate-to ko
```

- `gemini-transcribe-1`은 15분 이하 녹음의 화자를 스스로 나눕니다. Google 전사 문서(Speaker diarization 절)는 최대 8명이라고
  하지만, 실제로 11개의 화자 라벨이 돌아온 녹음이 있었으므로 상한으로 믿지 마세요.
- 15분을 넘는 녹음은 **화자 없이** 전사하고 경고를 냅니다. 이 사실은 작업 기록에 남아 다시 실행하거나 `scr repair`를 해도
  알려 주며, 이 때문에 작업이 `partial`이 되지는 않습니다. `diarize`를 `true`로 직접 지정했다면 화자를 빼는 대신 보내기 전에 멈춥니다.
- 긴 녹음에도 화자가 필요하면 `stages.asr.options.provider_options.gemini.diarizer`를 `"local"`로 두거나(기본 `"builtin"`,
  `scr local setup diarize` 필요) Soniox를 씁니다. 같은 명령을 다시 실행하면 저장한 전사 응답을 쓰고 화자 분리만 합니다.
  응답의 단어 주석이 본문과 맞지 않는 부분은 `화자 ?`로 표시합니다.
- 화자 설정을 바꿀 때의 과금: 로컬 화자 분리기를 바꾸거나, `diarize`를 끄거나, Gemini 라벨에서 로컬로 바꾸는 것은
  저장한 응답을 다시 씁니다. 반대로 Gemini 라벨 없이 전사한 녹음(15분 초과 로컬, `diarize` 끔)에 Gemini 라벨을 받으려면 새 요청이
  필요합니다. 이때는 저장한 전사를 그대로 두고 알리기만 하며, `--force`를 줘야 보냅니다(과금).
- 화자 단계만 다시 할 때는 요약을 다시 만들지 않습니다. 덮어쓰는 파일 가운데 내용이 달라지는 것은
  `<이름>_before_<hash>` 파일로 남깁니다. 이미 만든 Notion 페이지는 이전 화자 표시 그대로 두며, 그 작업은 이후 Notion과
  키워드 추출을 건너뜁니다(`--force`로 다시 전사하면 해제).
- `provider_options.gemini`의 설정은 `diarizer`, `send_speed`, `save_translated_audio`뿐이며 다른 이름은 보내기 전에
  거절합니다.
- 파일 모델은 올리기, 백그라운드 작업 생성, 상태 조회, 결과 저장 뒤 원격 파일과 작업 삭제 순서입니다. 끊기면 같은
  명령으로 이어받습니다. 생성 요청의 응답을 못 받은 경우는 다시 보내지 않으며, `--discard-pending`을 줘야 다시
  보냅니다(과금될 수 있음).
- Live 모델은 파일을 실시간 속도로 보내므로 녹음 길이만큼 걸립니다. 전사는 5분, 번역은 15분 이하 조각을 조용한
  지점에서 잘라 조각마다 새 연결을 쓰고, 끝난 조각은 저장합니다. 연결이 끊기면 자동으로 다시 보내지 않으며 같은
  명령을 실행하면 끊긴 조각부터 이어갑니다. 전송을 다 끝낸 뒤 서버가 코드를 붙여 닫았고 인식 중인 말이 없으면
  그 조각은 저장하고 `partial`로 표시합니다.
- 번역 음성은 기본적으로 버립니다. `stages.asr.options.provider_options.gemini.save_translated_audio: true`면 캐시
  폴더에 `translated.wav`로 저장합니다. `send_speed`(기본 1)는 전송 속도 배수입니다. 번역은 원문보다 늦게 오므로 조각마다
  끝에 무음 6초를 덧보냅니다(그만큼 과금).
- 전사 모델의 시각은 발화가 시작한 지점입니다. 문단 앞에만 붙고 한 발화 안의 문장에는 시각이 없습니다. 서버가
  발화 시작을 알리지 않거나 어느 발화의 시작인지 모호하면 근삿값을 쓰고 저장한 응답에 `approximate`로 표시합니다.
- 결과가 `partial`이면 `_asr_status.json`의 issues를 확인하세요. 번역 누락 판정(`translation_missing`)은 놓치는 경우가
  있습니다. 원문을 모두 받은 뒤 번역이 문장 끝에서 멈추면 알 수 없습니다.
- 번역 모델의 문단 시각은 근삿값입니다. 원문과 번역은 도착 순서로 짝지어지므로 문장 단위로 정확히 대응하지 않을 수
  있습니다.
- 실제 호출 점검(과금): `scripts/gemini_live_check.py`. 합성 음성만 보내며 `--cap`(기본 $0.9)을 넘기지 않습니다.

`scr repair JOB_ID [--cache PATH]`는 원본 해시와 모델이 일치하는 캐시를 오프라인으로 재해석합니다.
파생 파일을 만들고 해당 작업의 경로를 바꾸되 이전 파일을 보존합니다. 요약·Notion·ASR을 호출하지
않으며, 청크별 화자 번호를 회의 전체의 동일인으로 합치지 않습니다.

요약의 출력 상한은 `stages.summary.options.max_output_tokens`(기본 8192)입니다.
빈 응답의 원문·종료 사유·사용량은 data/model-responses에 남기며 자동 재호출하지 않습니다.
Notion은 status와 로컬 파일 출처를 올바르게 전달하고 게시 상태를 기록해 결과 불명 요청의 중복
게시를 막습니다. 후처리 실패는 완료로 기록하지 않습니다.
로컬 화자 분리를 실행하지 못해 서비스의 화자 표시를 쓴 결과는 Notion 페이지 맨 위에 그렇게 적습니다.

### 녹취록 배치

Soniox·Scribe의 전체 파일 전사는 같은 화자의 말을 이어 쓰고, 30초가 지난 뒤 첫 문장에서 타임스탬프를 넣어 줄을
바꿉니다. 화자 표시는 발언이 시작될 때 한 번만 쓰며, 같은 화자의 말 사이에 낀 10자 이하 발화는
`(화자 2: 네)`로 앞 줄에 넣습니다. 문장·배치 규칙과 검증 데이터의 원본은 [contracts/soniox](contracts/soniox/README.md)입니다.

단일 요청의 기본 화자 표시는 첫 등장 순서의 `화자 1`, `화자 2`입니다. 원본 화자 ID는 근거 JSON에 보존하고, 이름 확인 후 치환도 같은 ID를 기준으로 수행합니다.
