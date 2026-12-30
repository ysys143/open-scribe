# Gemini transcribe-1 diarization against local diarization (2026-12-30)

Evidence for deciding whether to build a hybrid engine (Gemini words, local speakers). Nothing was
implemented. Script: `scripts/compare_gemini_diarization.py`. No audio is in the repository.

## Answer

- **No overall winner on the transcript metrics with this sample.** The 95% interval of the per-clip
  difference includes zero for both local systems, on both word metrics.
- **AMI meetings (natural, overlapping): Gemini's own labels had the lower cpWER on all 4 clips** (mean
  18.4 against 22.1 for Nemotron 3 and 25.7 for pyannote). **This does not show that Gemini's speaker
  timeline is better.** In a control that joins the B words to Gemini's segments by the same rule as
  the local timelines, the mean is 21.5, close to Nemotron 3's 22.1. Most of the 3.7 point gap between
  A and Nemotron 3 therefore comes from Gemini labelling its words directly and/or from recognition
  differences between the A and B requests, not from better speaker timelines. The two causes were not
  separated. Away from overlaps, Nemotron 3 gave slightly fewer words the wrong speaker (mean 0.5%
  against 1.3%).
- **Korean composites (synthetic, no overlap): both local systems had fewer errors on all 3 clips**, by
  a wide margin on one (ko4: cpWER 19.7 against 57.7). The control is as bad as A there (mean 41.6
  against 42.7), so the errors are in Gemini's speaker decisions. Gemini miscounted speakers on all
  three (3/2, 3/4, 11/8).
- For words joined after the fact, which is what a hybrid would do, the local timelines were about as
  good as Gemini's on meeting audio and much better on the Korean composites. Spliced read sentences
  are not a conversation, so that does not yet show a gain for Korean meetings.

## Data

Excerpts and references were fixed before any recognition (`manifest.json`, 2026-12-30 15:38 KST) and
not changed afterwards.

| clip | origin | minutes | speakers | overlap, % of speech |
|---|---|---|---|---|
| ES2004a_05-12 | AMI Mix-Headset, test meeting, minutes 5-12 | 7.0 | 4 | 19.5 |
| IS1009c_05-12 | same | 7.0 | 4 | 4.0 |
| TS3003d_05-12 | same | 7.0 | 4 | 11.0 |
| EN2002a_05-12 | same | 7.0 | 4 | 26.2 |
| ko2 | Zeroth-Korean composite made for this comparison | 3.9 | 2 | 0 |
| ko4 | start of the local benchmark's composite | 5.9 | 4 | 0 |
| ko8 | start of the local benchmark's composite | 7.9 | 8 | 0 |

- AMI Meeting Corpus, CC BY 4.0. Audio: `diarizers-community/ami@8cdaae2eaf` (ihm). Turns:
  BUTSpeechFIT/AMI-diarization-setup `only_words`. Words: `edinburghcstr/ami` ihm test transcripts,
  utterances whose midpoint falls in the window. The corpus's word-level annotation server could not be
  reached, so AMI reference words have no individual times.
- Zeroth-Korean, CC BY 4.0. **The ko clips are synthetic**: read sentences from different people spliced
  with 0.2-1.0 s gaps, no overlap. ko4 and ko8 were rebuilt and match the benchmark audio byte for byte.
- No 3, 5, 6 or 7 speaker clips, and no natural conversation with more than 4 speakers.

## Conditions

- **A**: words and speakers from one `gemini-transcribe-1` request with diarization on.
- **B**: words from a second request with diarization off; speakers from Nemotron 3 (MLX,
  `mlx-community/Nemotron-3-Diarization@59ed2dbf`, threshold 0.5) or pyannote community-1 (segmentation
  step 0.2), joined with `assign_speakers` of `feat/local-engines` (8ce009d plus uncommitted worker
  changes) on the one-speaker-at-a-time view, which is what the local engine writes.
- **Control** ("B: Gemini segments"): the B words joined with Gemini's segments from A by the same
  `assign_speakers` rule. It separates the timeline from the way words get their labels.
- **C**: DER of the local timelines (full and one-speaker) and of Gemini's segments, built as runs of one
  speaker's words with gaps of at most 1.0 s.

No language hint and no speaker count was given to anything. One run per condition.

## Words: what the transcript shows

cpWER: word errors after joining each speaker's words and pairing speakers optimally. It counts
recognition errors and attribution errors, overlapped speech included.

| clip | A: Gemini | B: Gemini segments (control) | B: Nemotron 3 | B: pyannote |
|---|---|---|---|---|
| ES2004a | **20.6** | 22.2 | 21.8 | 26.2 |
| IS1009c | **14.1** | 15.7 | 16.7 | 19.4 |
| TS3003d | **17.0** | 18.6 | 18.7 | 22.0 |
| EN2002a | **21.7** | 29.5 | 31.0 | 35.3 |
| ko2 | 33.1 | 32.6 | **26.4** | 27.0 |
| ko4 | 57.7 | 55.5 | **19.7** | 20.6 |
| ko8 | 37.2 | 36.7 | **31.1** | 33.4 |

Word speaker error: of the recognised words whose midpoint has exactly one reference speaker, the share
given to the wrong one. Overlaps and non-speech are left out.

| clip | A: Gemini | B: Gemini segments (control) | B: Nemotron 3 | B: pyannote |
|---|---|---|---|---|
| ES2004a | 1.2 | 1.2 | 1.0 | 1.9 |
| IS1009c | 0.4 | 0.3 | 0.3 | 2.1 |
| TS3003d | 1.3 | 0.9 | 0.1 | 0.9 |
| EN2002a | 2.3 | 4.6 | 0.8 | 3.2 |
| ko2 | 3.4 | 3.2 | 0.0 | 0.5 |
| ko4 | 19.7 | 19.6 | 0.0 | 0.6 |
| ko8 | 7.1 | 7.3 | 4.6 | 6.2 |

Paired differences, local minus Gemini, 7 clips (mean, 95% t interval):

| metric | Nemotron 3 | pyannote |
|---|---|---|
| cpWER | -5.1 [-19.5, +9.2] | -2.5 [-17.9, +12.9] |
| word speaker error | -4.1 [-10.6, +2.4] | -2.9 [-9.7, +3.9] |

Nemotron 3 had the lower word speaker error on all 7 clips, but on the AMI clips by 0.1 to 1.5 points,
which is no larger than the spread between those clips (0.4 to 2.3 for Gemini).

AMI means, A / control / Nemotron 3 / pyannote: cpWER 18.4 / 21.5 / 22.1 / 25.7, word speaker error
1.3 / 1.8 / 0.5 / 2.0. Korean means: cpWER 42.7 / 41.6 / 25.7 / 27.0.

cpWER counts overlapped speech and word speaker error does not. Whether overlap is why A does better on
cpWER was not tested.

### Denominators

No word of any condition was left without a speaker. Words without one would be paired with nobody.

| clip | reference words (cpWER) | words counted for word speaker error: A / control and local | reference speech in s (DER), collar 0 / 0.25 |
|---|---|---|---|
| ES2004a | 1090 | 737 / 722 | 394.1 / 271.2 |
| IS1009c | 926 | 782 / 776 | 321.0 / 274.8 |
| TS3003d | 996 | 768 / 763 | 388.6 / 296.5 |
| EN2002a | 1667 | 950 / 976 | 494.5 / 349.1 |
| ko2 | 481 | 440 / 441 | 215.2 / 200.7 |
| ko4 | 710 | 695 / 689 | 323.6 / 299.6 |
| ko8 | 935 | 870 / 877 | 432.3 / 401.8 |

Korean cpCER (spacing ignored): ko2 15.7 / 8.6 / 9.2, ko4 43.4 / 4.7 / 6.0, ko8 21.7 / 14.7 / 17.1
(Gemini / Nemotron 3 / pyannote).

## Speaker count

Speakers present in the words / reference.

| clip | Gemini | Nemotron 3 | pyannote |
|---|---|---|---|
| ES2004a | 4/4 | 4/4 | 4/4 |
| IS1009c | 3/4 | 3/4 | 2/4 |
| TS3003d | 4/4 | 4/4 | 4/4 |
| EN2002a | 4/4 | 4/4 | 4/4 |
| ko2 | 3/2 | 2/2 | 2/2 |
| ko4 | 3/4 | 4/4 | 4/4 |
| ko8 | 11/8 | 8/8 | 7/8 |

Gemini returned 11 labels on ko8 although its documentation says up to 8.

## DER

Overlapped speech is scored for every system. Each cell: DER, then miss / false alarm / confusion, in %.

**Gemini's figure is not comparable as a diarizer's.** Its segments are made from word times, so pauses
inside a run become false alarm and a second voice under the first becomes miss, by construction. Only
its confusion column says something about speaker identity.

Collar 0:

| clip | Gemini segments | Nemotron 3 full | Nemotron 3 one-speaker | pyannote full | pyannote one-speaker |
|---|---|---|---|---|---|
| ES2004a | 42.5 (22.5/17.3/2.7) | 30.1 (28.9/0.6/0.6) | 36.9 (36.2/0.2/0.5) | 22.7 (15.0/3.3/4.4) | 26.8 (23.3/1.6/2.0) |
| IS1009c | 24.7 (7.4/16.8/0.5) | 14.1 (11.0/2.1/1.1) | 14.9 (13.3/0.6/1.0) | 12.7 (7.1/3.0/2.7) | 13.1 (8.3/1.9/2.9) |
| TS3003d | 27.8 (15.7/9.5/2.6) | 29.2 (28.3/0.6/0.2) | 33.1 (32.6/0.3/0.2) | 16.5 (11.2/3.5/1.8) | 21.3 (17.0/2.9/1.4) |
| EN2002a | 35.5 (27.8/5.3/2.4) | 23.1 (21.9/0.8/0.4) | 34.4 (34.0/0.1/0.3) | 17.2 (10.1/2.4/4.7) | 28.9 (25.4/1.2/2.3) |
| ko2 | 11.3 (4.8/3.5/3.0) | 6.1 (6.0/0.1/0.0) | 6.1 (6.0/0.1/0.0) | 6.4 (3.9/2.0/0.4) | 5.7 (3.9/1.3/0.5) |
| ko4 | 26.1 (2.2/4.7/19.1) | 3.4 (3.2/0.1/0.0) | 3.4 (3.2/0.1/0.0) | 4.1 (1.7/1.7/0.7) | 4.1 (1.7/1.7/0.7) |
| ko8 | 14.4 (2.3/4.8/7.4) | 9.3 (6.6/0.1/2.6) | 9.3 (6.6/0.1/2.6) | 10.2 (2.4/1.9/5.9) | 10.2 (2.4/1.6/6.2) |

Collar 0.25 s on each side of a reference boundary:

| clip | Gemini segments | Nemotron 3 full | Nemotron 3 one-speaker | pyannote full | pyannote one-speaker |
|---|---|---|---|---|---|
| ES2004a | 35.6 (14.6/19.5/1.5) | 28.0 (27.6/0.2/0.2) | 32.2 (32.0/0.0/0.2) | 15.2 (10.6/2.1/2.5) | 17.9 (16.0/1.0/0.9) |
| IS1009c | 18.7 (3.7/14.9/0.1) | 11.5 (9.9/0.8/0.8) | 11.6 (10.8/0.0/0.8) | 8.2 (5.2/1.0/2.0) | 7.8 (5.5/0.2/2.1) |
| TS3003d | 18.8 (9.2/8.0/1.6) | 27.8 (27.6/0.1/0.0) | 29.7 (29.6/0.1/0.0) | 10.2 (7.7/1.8/0.7) | 13.9 (11.6/1.8/0.4) |
| EN2002a | 27.2 (21.3/4.5/1.4) | 21.6 (21.3/0.2/0.1) | 29.7 (29.7/0.1/0.0) | 10.9 (7.3/1.0/2.7) | 21.1 (19.5/0.6/0.9) |
| ko2 | 7.2 (3.4/0.8/3.0) | 5.6 (5.6/0.0/0.0) | 5.6 (5.6/0.0/0.0) | 4.5 (3.4/0.7/0.5) | 3.8 (3.4/0.0/0.5) |
| ko4 | 20.7 (0.8/1.0/18.8) | 2.6 (2.6/0.0/0.0) | 2.6 (2.6/0.0/0.0) | 1.8 (1.1/0.0/0.7) | 1.8 (1.1/0.0/0.7) |
| ko8 | 9.5 (0.8/1.5/7.1) | 8.5 (6.0/0.0/2.5) | 8.5 (6.0/0.0/2.5) | 7.6 (1.6/0.3/5.6) | 7.5 (1.6/0.0/5.9) |

## Does turning diarization on change the text?

It changes it a little. WER in %.

| clip | A against reference | B against reference | A against B | words A / B |
|---|---|---|---|---|
| ES2004a | 20.0 | 20.3 | 4.1 | 938 / 925 |
| IS1009c | 14.3 | 15.1 | 2.7 | 843 / 841 |
| TS3003d | 17.3 | 18.0 | 3.0 | 891 / 887 |
| EN2002a | 24.2 | 25.1 | 6.6 | 1438 / 1388 |
| ko2 | 27.0 | 26.4 | 4.0 | 445 / 451 |
| ko4 | 22.4 | 19.6 | 5.6 | 707 / 701 |
| ko8 | 24.7 | 23.3 | 3.9 | 886 / 893 |

Diarization on was slightly better on the English clips and worse on the Korean ones. The same request was
not repeated, so how much of the A/B difference is ordinary run-to-run variation is unknown.

## Cost, deletion and limits

- 14 requests, 91.2 audio minutes: about $0.29 at the list price of $0.0032 per minute. The spend ledger
  reads $0.314 because one request that was stopped and resumed is counted twice.
- No pending job or failed deletion was left, and the project's file list was empty afterwards.
- Local systems ran on an Apple M3 Max in about 1 s (Nemotron 3) and 10-13 s (pyannote) per clip,
  including model load, with no charge and no upload.
- The local settings were chosen on AMI dev meetings, none of which is used here.
- Seven short clips, one run each. Before deciding on a hybrid: natural Korean meeting audio with a
  reference, a repeat of condition A to measure variation, and a separate overlap analysis.

## Reproducing

```sh
python scripts/compare_gemini_diarization.py prepare OUT --bench BENCH/ami --ami-text AMI_TEXT.json --zeroth zeroth.parquet
GEMINI_API_KEY=... python scripts/compare_gemini_diarization.py gemini OUT --cap 0.35   # billed
# local systems write OUT/local/<system>/ and OUT/local-exclusive/<system>/
python scripts/compare_gemini_diarization.py score OUT --merge PATH_TO/src/core/speech/local/merge.py
```

The requests of condition A set `provider_options.gemini.builtin_diarization`, which the engine now
requires for Gemini's own diarization.

`BENCH/ami` is what `benchmark_local.py data` and `mix` of `feat/local-engines` produce. `AMI_TEXT.json`
holds `{"revision": ..., "rows": [{meeting_id, text, begin_time, end_time, speaker_id}]}` from the
`edinburghcstr/ami` ihm test split.
