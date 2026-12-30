# Changelog

## 0.4.0 — 2026-12-31

- Default ASR is now `soniox/stt-async-v6` instead of `openai/gpt-transcribe`: on the four compared sets of recordings it cost about a third and made fewer errors (`docs/research/2026-12/asr-pareto.md`). It needs `SONIOX_API_KEY` and separates speakers unless `stages.asr.options.diarize` is `false`; its labels are unreliable with many speakers. **Upgrade:** a `settings.json` that names a model keeps it; to adopt the default set `stages.asr.model` to `soniox/stt-async-v6` and `stages.asr.provider` to `auto`. A file without a model now uses Soniox, unless it sets `stages.asr.provider` to `openai` or `openrouter`, which keeps `openai/gpt-transcribe`. Soniox takes at most 300 minutes per file and prints the text at the end, not piece by piece (`--stream`).
- A recording that is already transcribed is not transcribed and paid for again because the default engine changed: without `--engine` the saved result is used and named. When an engine named with `--engine`, or `--force`, replaces another engine's transcript of the same title, the previous files are kept as `<title>_before_<hash>`.
- Soniox can separate speakers on this machine: `stages.asr.options.provider_options.soniox.diarizer: "local"` (default `"builtin"`, the service's labels). Its labels are still requested in the same request, so switching a finished job either way reuses the stored response. On a 2 h 08 min meeting with 33 speakers Soniox's own labels found 8; Soniox words with community-1 had 3.7% of words with the wrong speaker.
- When local separation cannot run (not enough memory, memory pressure, GPU limit, worker failure or time-out, waiting too long for another one), Soniox, Daglo and Gemini use the labels stored with the response instead of failing, say so with the reason, and record it in the status file; a Notion page made from such a run opens with a line that says whose labels it shows. No second request is sent; a plain rerun tries the local step again. Daglo, and Gemini up to 15 minutes, are now asked for their labels also when `diarizer` is `"local"` (for Gemini 0.14% more tokens over seven clips).
- Local diarization runs one at a time, at low priority, only with enough available memory and no memory pressure on macOS, stops when pressure stays critical, has a GPU memory limit for community-1, lowers community-1's batch size from 8 to 4, 2 or 1 when memory is short (also after an out-of-memory error, repeating only that stage; explicit batch sizes are not changed; on a 2 h 08 min meeting batch 1 used 2.4 GB and 356 s against 3.8 GB and 137 s at 8, with identical turns), and keeps one copy of the audio samples. A changed worker means saved diarizer results are computed again when the speaker step next runs.
- Add `daglo/stt-async` (Daglo async file API, `providers.daglo.api_key_file` / `DAGLO_API_KEY`): whole file up to 4 hours and 2 GB, word times and speakers, `--language` (Korean when not given). Daglo has no delete endpoint and documents no retention period; a one-line notice says so before every upload. An interrupted run resumes by request id, an upload with an unknown outcome is not resent, and turning speakers off or separating them locally (`provider_options.daglo.diarizer: "local"`) reuses the saved response.
- Add optional on-device engines for Apple Silicon: `local/whisper-large-v3-turbo` (MLX), `local/tinyasr`, `local/apple-speech`, `local/cohere-transcribe-2` and `local/cohere-transcribe-2-nano`, with local speaker diarization on the shared transcript layout. Prepare each with `scr local setup NAME`; nothing is installed or downloaded during a transcription. New `--language` flag for local engines. Measurements: `docs/local-engines.md`.
- Local speaker diarization: pyannote community-1 by default (`scr local setup diarize`, no ASR model needed; gated on Hugging Face). Nemotron 3 Diarization is selectable with `provider_options.local.diarizer: "nemotron-3"` (`scr local setup diarize-nemotron-3`) for recordings known to have few speakers: it holds at most eight. On a 2 h 08 min Korean meeting with 33 speakers it found 8 and gave about 58% of words the wrong speaker, community-1 found 32 and gave 1.9% (`docs/research/2026-12/long-korean-meeting-comparison.md`). Results are saved per audio and settings.
- Local engines: Whisper detects the language piece by piece and warns when it is mixed or unsure; workers are time-limited and stop with their parent; hosted engines never receive or re-bill `provider_options.local`; downloads are checked against hashes.
- Overlapping speech found by the local diarizer is marked `[겹침]` in the transcript and its intervals are saved in `_diarization.json`. Other engines' output is unchanged.
- Add three Gemini API engines (`providers.gemini.api_key_file` / `GEMINI_API_KEY`): `google/gemini-transcribe-1` (file, word times; speakers from Gemini itself up to 15 minutes, longer recordings without speakers and with a warning, or local diarization at any length with `provider_options.gemini.diarizer: "local"`), `google/gemini-transcribe-live-1` (Live API transcription) and `google/gemini-4-live-translate` (Live API translation, needs `--translate-to`). New dependency: `websockets`.
- `--translate-to` and `stages.asr.options.translation_target` also accept codes such as `zh-Hans` and `pt-BR` (Gemini only; Soniox still takes two letters).
- Add `soniox/stt-async-v6` (Soniox async file API) with speaker diarization: whole file up to 300 minutes, one labelled turn per speaker change. Configure `providers.soniox.api_key_file` / `SONIOX_API_KEY`.
- Soniox translation: `--translate-to LANG` (or `stages.asr.options.translation_target`) adds a `→` line under each speaker turn. A saved transcript without that translation is transcribed again when the flag asks for it. Caches of other models keep their identity.
- Transcript layout for Soniox and Scribe: one speaker label per turn, a new timestamped line at the first sentence 30s after the previous one, short interjections folded in as `(화자 2: 네)`. Continuation lines carry no speaker label.
- `contracts/soniox` holds the shared sentence and layout rules with their test cases; other Soniox clients vendor it.
- Upload and create requests are only sent again when Soniox refused them with 429; status and transcript reads retry transient errors. An interrupted or timed-out run resumes the same remote transcription, with or without `--force`, and reuses an upload that has no transcription yet. The remote file and transcription are deleted after the result is stored locally; a deletion Soniox refuses (it keeps a job that is still processing) is retried on the next Soniox run. A create request whose answer is lost is looked up by the upload's id before anything is created again. `--discard-pending` gives up an unfinished job.
- `settings.example.json` now uses `stages.asr.options.diarize: null`. Correction to the 0.3.2 upgrade note: `false` also turns diarization off when a diarizing model is chosen with `--engine`; use `null` (model default).

## 0.3.2 — 2026-11-24

- Default ASR is now `openai/gpt-transcribe` (provider `auto`, direct OpenAI key when configured). It returns no speaker labels, so diarization stays off for it (an explicit `stages.asr.options.diarize: true` is rejected); select `--engine elevenlabs/scribe-v2` for diarization.
- Bounded retry for OpenAI, OpenRouter and Anthropic requests: up to 3 attempts on transport errors, HTTP 429/500/502/503/504 and malformed response bodies, with 2s/5s backoff (or `Retry-After`, capped at 30s). 400/401/403/404 are not retried. Each retry prints a `[retry]` line.
- Failures now name the cause and attempt count (for example `openai request failed (ReadTimeout) after 3 attempts; outcome uncertain`) instead of hiding the exception type.
- ElevenLabs whole-file requests are still not retried. Per-chunk checkpoints are unchanged, so a rerun reuses completed chunks.
- Supersedes the 0.3.1 note "without automatic provider retries" for the providers above.

Upgrade: existing `settings.json` keeps its ASR model. To adopt the new default set `stages.asr.model` to `openai/gpt-transcribe`, `stages.asr.provider` to `auto` and `stages.asr.options.diarize` to `false`.

## 0.3.1 — 2026-11-07

- Explicit ASR capability registry and ElevenLabs/OpenRouter response adapters.
- Scribe v2 defaults to ElevenLabs direct API, whole-file requests and disabled intermediate transcript streaming.
- Upload/wait feedback and readable speaker labels, preserving original identities for later name attribution.
- `models` capability listing and offline `repair JOB_ID [--cache PATH]` for existing responses.
- Summary output budget is configurable (default 8192); preserve raw responses and termination/usage diagnostics.
- Fix Notion status argument, local source handling, publication checkpoints and duplicate-post protection.
- Persist usable ASR results before downstream stages; failures remain partial rather than stale processing.

Upgrade: configure `providers.elevenlabs.api_key_file` and `api_key_env` for a key with Speech to Text permission.
The default Scribe route no longer uses an OpenRouter key. Summary/Notion preferences in existing JSON are preserved.


- Preserve ASR responses per chunk and resume completed work without automatic provider retries.
- Mark empty-text intervals and incomplete transcripts explicitly instead of aborting the whole file.
- Recover text from provider word/segment data when full text is omitted; reject malformed envelopes.
- Keep partial results partial on cached runs and retain original responses on an explicit force run.

## 0.3.0 — 2026-11-07

### Added

- `openscribe`, `scribe`, and `scr` entrypoints; `ls [n]` lists recent recordings (default 10).
- Configured hosted ASR and text models, with Scribe v2 and GPT-6 Luna defaults.
- Summary-model speaker-name inference only for actual diarization output, within the existing summary request.
- Request-scoped speaker labels, validated self-introduction evidence, raw transcript preservation, and name-only replacement.
- `config show` and `config validate`; explicit credential-file references with owner-only permissions.

### Changed

- General settings use one `settings.json` document. Ordinary `.env` files and legacy option environment variables are no longer loaded.
- Copy destinations use `copy_to_path`; null disables copying. Existing CLI flags override JSON for one invocation.
- Restored title-based transcript/summary filenames, transcript display, and copies, preserving the 0.2.4 CLI workflow.
- Internal config/providers/speech/postprocess/presentation/runtime and integration modules are separated.
- Research reports remain in `docs/research`; superseded designs and documentation are archived.

### Fixed

- Local input audio is preserved during temporary-file cleanup.
- Homebrew installation no longer creates credential files, exports their contents, or updates dependencies on invocation.

### Upgrade notes

General settings must be moved from old `.env` variables into `~/.config/open-scribe/settings.json`.
Use `settings.example.json` as a starting point without overwriting an existing settings file.
Set `copy_to_path` explicitly to keep copies enabled. Reference existing key files with
`providers.<provider>.api_key_file` and `api_key_env`; never put key values in JSON.
The default Scribe v2 route needs an OpenRouter credential. Older engines remain selectable with `--engine`.
`OPEN_SCRIBE_SETTINGS` selects another JSON document. `--update-key` now displays guidance only.

Verification uses isolated files/databases and mocked provider responses. No paid ASR/LLM calls or live
Notion/Telegram publication are part of the release check; model availability is checked through public metadata.
