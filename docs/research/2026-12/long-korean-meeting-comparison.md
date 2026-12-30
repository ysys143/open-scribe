# Speaker separation and recognition on one long Korean meeting (2026-12-30)

## What was measured

National Assembly, 439th session, 7th Land, Infrastructure and Transport Committee meeting of 2026-11-12, 2:08:15, one recording ([video](https://w3.assembly.go.kr/main/player.do?menu=30&mc=354&ct1=22&ct2=439&ct3=07&wv=1&), [minutes](https://record.assembly.go.kr/assembly/mhs-10-050.do?conferNum=N054785&pdfFileId=&trkdate=20261121)). The site forbids commercial use of the video, so it was used for measurement only: no audio, caption or minutes text is in this repository. The audio was taken from the 240p stream as 16 kHz mono.

Each system ran once on the whole recording. Hosted services: Soniox `stt-async-v6` and Daglo with their own speaker labels, Gemini `gemini-transcribe-1` without them (the recording is over its 15-minute limit). Local: the five recognisers and the two diarizers of `feat/asr-engines` commit 89e1ba0 with `--language ko`, community-1 without a speaker-count hint. A recogniser's words were joined to each diarizer's turns with the application's `merge.assign_speakers`. Diarization is always of the whole file.

## Reference

- Text and times: the player's captions (2510 captions, 11686 words). Word times are interpolated inside a caption.
- The captions have no speakers. They are the same text as the official minutes (the minutes add stage directions and group replies), so each caption word takes the speaker of the minutes turn it matches.
- Attributed with confidence: 100.0% of words, 33 speakers. 98.7% of those words belong to the chair or to a person the player's segment list names at that time. 30 random captions were read against the segment list and all 30 agreed. **Nobody listened to the audio.**
- The text is edited, not verbatim: fillers are missing and overlapping speech is written out one speaker at a time. This raises every CER and WER alike. CER is 2-4% in the window (mostly one speaker reading) and 10-20% over the whole meeting; in one stretch of the questioning that was read by hand, two services both lacked a sentence the captions have. That is one example, not an analysis of the cause.
- Fixed before any result was read: the full meeting; the window 0:00:02-0:35:06 (35.1 minutes, 8 speakers), chosen as the longest run of whole captions with at most 8 attributed speakers, at least 30 minutes, earliest of equals; first and last third by time.

## How it was scored

- CER ignores spacing and is the figure to read for Korean. WER and cpWER also depend on how a system spaces compounds, which differs between systems and from the captions. Units an engine sends without a leading space are joined into one word first.
- cpCER: characters per speaker under the best speaker pairing. Values over 100% happen when speakers are merged.
- Word speaker error: recogniser words are aligned to reference words by their characters, not by their times. It counts only reference words the recogniser got at least one character of, so the counted number differs by system. The thirds use the speaker pairing of the whole recording.

## Recognition

| recogniser | CER full | CER window | CER first third | CER last third | WER full | WER window |
|---|---|---|---|---|---|---|
| Soniox | 10.2 | 2.1 | 3.4 | 15.3 | 35.5 | 42.8 |
| Daglo | 11.1 | 1.5 | 2.8 | 16.5 | 24.8 | 21.6 |
| Gemini transcribe-1 | 12.6 | 2.0 | 3.5 | 19.7 | 35.8 | 40.2 |
| Cohere Transcribe 2 | 12.3 | 2.8 | 4.1 | 17.8 | 34.8 | 38.7 |
| Nano, in 5-minute pieces | 13.7 | 4.1 | 7.3 | 18.8 | 37.1 | 41.4 |
| Apple Speech | 13.4 | 3.6 | 4.8 | 18.4 | 31.3 | 30.6 |
| TinyASR | 14.3 | 3.3 | 4.9 | 19.9 | 31.4 | 29.8 |
| Whisper large-v3-turbo | 12.8 | 3.6 | 4.8 | 18.6 | 30.3 | 29.8 |

## Speakers

Reference speakers: 33 (window 8). In the diarizers' own turns: Nemotron 3 8 (its limit is 8), community-1 32.

| words + speakers | speakers full | cpCER full | word speaker error full | window | first third | last third | cpWER full | words counted |
|---|---|---|---|---|---|---|---|---|
| Soniox (own labels) | 8 | 116.9 | 59.6 | 18.3 | 48.6 | 70.0 | 137.4 | 11250/11686 |
| Soniox + Nemotron 3 | 8 | 116.6 | 58.9 | 12.2 | 40.8 | 81.1 | 137.0 | 11250/11686 |
| Soniox + community-1 | 32 | 16.1 | 3.7 | 0.3 | 0.8 | 5.5 | 41.4 | 11250/11686 |
| Daglo (own labels) | 30 | 19.1 | 4.4 | 8.5 | 7.0 | 1.0 | 32.0 | 10770/11686 |
| Daglo + Nemotron 3 | 8 | 110.2 | 57.6 | 12.2 | 40.7 | 80.8 | 119.9 | 10770/11686 |
| Daglo + community-1 | 32 | 12.8 | 1.3 | 0.3 | 0.7 | 1.8 | 26.5 | 10770/11686 |
| Gemini transcribe-1 + Nemotron 3 | 8 | 113.3 | 58.1 | 12.2 | 40.7 | 80.8 | 132.3 | 10895/11686 |
| Gemini transcribe-1 + community-1 | 32 | 15.0 | 1.8 | 0.3 | 0.8 | 2.1 | 38.4 | 10895/11686 |
| Cohere Transcribe 2 + Nemotron 3 | 8 | 112.9 | 57.8 | 12.3 | 40.7 | 80.6 | 130.0 | 10906/11686 |
| Cohere Transcribe 2 + community-1 | 32 | 14.6 | 1.9 | 0.3 | 0.8 | 3.1 | 37.1 | 10906/11686 |
| Nano, in 5-minute pieces + Nemotron 3 | 8 | 112.8 | 58.1 | 12.4 | 41.1 | 80.8 | 130.5 | 10908/11686 |
| Nano, in 5-minute pieces + community-1 | 32 | 16.1 | 2.6 | 0.5 | 3.3 | 3.0 | 39.5 | 10908/11686 |
| Apple Speech + Nemotron 3 | 8 | 110.0 | 57.4 | 12.2 | 40.6 | 80.6 | 121.8 | 10668/11686 |
| Apple Speech + community-1 | 32 | 15.1 | 1.5 | 0.3 | 0.7 | 2.4 | 33.0 | 10668/11686 |
| TinyASR + Nemotron 3 | 8 | 111.1 | 57.9 | 12.2 | 40.4 | 81.4 | 123.9 | 10566/11686 |
| TinyASR + community-1 | 32 | 15.5 | 1.3 | 0.4 | 0.9 | 1.6 | 33.3 | 10566/11686 |
| Whisper large-v3-turbo + Nemotron 3 | 8 | 110.9 | 57.8 | 12.3 | 40.6 | 81.1 | 120.9 | 10655/11686 |
| Whisper large-v3-turbo + community-1 | 32 | 14.6 | 1.5 | 0.3 | 0.7 | 2.2 | 32.0 | 10655/11686 |

Window speakers found (reference 8): Soniox (own labels) 5, Soniox + Nemotron 3 7, Soniox + community-1 10, Daglo (own labels) 7, Daglo + Nemotron 3 7, Daglo + community-1 10, Gemini transcribe-1 + Nemotron 3 7, Gemini transcribe-1 + community-1 10, Cohere Transcribe 2 + Nemotron 3 7, Cohere Transcribe 2 + community-1 10, Nano, in 5-minute pieces + Nemotron 3 7, Nano, in 5-minute pieces + community-1 10, Apple Speech + Nemotron 3 7, Apple Speech + community-1 10, TinyASR + Nemotron 3 7, TinyASR + community-1 11, Whisper large-v3-turbo + Nemotron 3 7, Whisper large-v3-turbo + community-1 10.

What this one recording shows:

- Nemotron 3 cannot hold this meeting: 8 of 33 speakers, about 58% of words wrong over the whole file and 81% in the last third. In the 8-speaker window it is at 12%.
- community-1 found 32 speakers and, joined to any of these recognisers, left 1.3-3.7% of words with the wrong speaker.
- Daglo's own labels (30 speakers) give 4.4%; community-1 on the same words gives 1.3%. Soniox's own labels name only 8 speakers and give 59.6%.
- This is one meeting with formal turn-taking. It does not show how the systems compare on other recordings.

## Cost of the local runs

Apple M-series Mac with 36 GB, one process at a time, wall time including model loading, peak memory footprint of the worker process. No run added swap.

| model | wall time | peak memory |
|---|---|---|
| Nemotron 3 (diarizer) | 12 s | 3.50 GB |
| community-1 (diarizer) | 137 s | 4.28 GB |
| Cohere Transcribe 2 | 139 s | 12.78 GB |
| Cohere Transcribe 2 Nano, single pass | 20 s, failed | 8.97 GB |
| Apple Speech | 44 s | 0.03 GB |
| TinyASR | 109 s | 0.46 GB |
| Whisper large-v3-turbo | 598 s | 7.92 GB |
| Nano, in 5-minute pieces | 72 s | 3.58 GB |

Apple Speech recognises in a system service whose memory is not in that figure.

**The single-pass Nano run failed** in the word aligner (`Not enough audio frames for the transcript's CTC labels`), so its scores come from a second run in pieces of about 5 minutes cut at quiet points, with the model loaded once and the MLX cache cleared between pieces. The other engines keep their single-pass results, so the conditions differ. 28 pieces were planned. One of them raised the same error and was split: 2036-2328 s, 2036-2191 s, 2102-2191 s, 2102-2153 s failed in turn. Splitting recovered all but 2102-2153 s (88 reference words, counted as errors). That last piece was 50 s; the run stopped splitting below 55 s, so halves of about 25 s were not tried.

## Spend

At list price, for this recording: Soniox $0.21, Gemini $0.41, Daglo 1,419 KRW with VAT. The Soniox file and transcription and the Gemini interaction answer 404 and no uploaded file of this tool remains; Daglo has no delete endpoint.

## Repeating it

```
python3 scripts/compare_meeting.py reference DIR          # captions.json, minutes.json, movie.json
python3 scripts/run_local_models.py DIR/audio.wav DIR/local --code CHECKOUT --language ko
python3 scripts/compare_gemini_diarization.py soniox|daglo|gemini DIR/api ...   # billed; gemini with --conditions B
python3 scripts/compare_meeting.py score DIR --merge CHECKOUT/src/core/speech/local/merge.py
```
