# Speaker diarization: hosted recognisers against local diarizers (2026-12-30)

Evidence for choosing diarization defaults. No engine was added or changed for it. Script:
`scripts/compare_gemini_diarization.py`. No audio is in the repository.

## Answer

What the evidence supports:

- **Soniox words: join local speakers on long English meetings.** Soniox's own labels gave 42% of words
  the wrong speaker on both whole AMI meetings and heard 3 and 2 of 4 speakers; Soniox words with
  Nemotron 3 gave 1.0% and 0.8% and heard 4. Over the 7 excerpts the word speaker error difference is
  -13.0 points (95% interval -24.3 to -1.8). The raw Soniox tokens show the same merged speakers.
- **Nemotron 3 rather than pyannote for joining words.** It gave fewer words the wrong speaker in 26 of
  27 recogniser and clip pairs (the exception: Daglo on the TS3003d excerpt, 1.2 against 0.9), mostly by
  less than 3 points.

What it does not support:

- **No winner between Gemini's or Daglo's own labels and local ones.** The intervals include zero. For
  Gemini on meetings, A beats the local systems on cpWER, but the control shows this comes mainly from
  Gemini labelling its words directly and/or recognition differences between A and B, not from a better
  timeline (control 21.5, Nemotron 3 22.1, A 18.4).
- **Nothing about real Korean meetings.** The Korean clips are read sentences spliced without overlap.
  On the 2, 4 and 60-minute 4-speaker clips, Soniox and Daglo alone were within 1 point of local speakers
  in word speaker error; on the 8-speaker one they were much worse (27.8% and 17.2% against about 4.5%).
  Gemini alone was worse than local on all three of its Korean clips.
- **No ranking of Nemotron 3 against pyannote by DER.** It flips with the reference (below).
- **No Gemini result above 15 minutes.** Gemini is left out of the long recordings for budget, and its
  own diarization is limited to 15 minutes.

Recognition, separate from speakers: Daglo had more English word errors than Soniox on all 6 English
clips (WER +8.9 points, interval 7.1 to 10.7; two clips are cut from two others). On Korean, Daglo, Soniox and Gemini were close.

## Data

Clips and references were fixed before any recognition (`manifest.json`, `manifest-long.json`) and not
changed afterwards. The long AMI recordings are the two longest test meetings; two of the excerpts are cut
from them, so excerpts and long recordings are not independent and are reported apart.

| clip | origin | minutes | speakers | overlap, % of speech |
|---|---|---|---|---|
| ES2004a | AMI Mix-Headset, minutes 5-12 | 7.0 | 4 | 19.5 |
| IS1009c | AMI Mix-Headset, minutes 5-12 | 7.0 | 4 | 4.0 |
| TS3003d | AMI Mix-Headset, minutes 5-12 | 7.0 | 4 | 11.0 |
| EN2002a | AMI Mix-Headset, minutes 5-12 | 7.0 | 4 | 26.2 |
| ko2 | Zeroth-Korean composite (synthetic) | 3.9 | 2 | 0.0 |
| ko4 | Zeroth-Korean composite (synthetic) | 5.9 | 4 | 0.0 |
| ko8 | Zeroth-Korean composite (synthetic) | 7.9 | 8 | 0.0 |
| EN2002a_full | AMI Mix-Headset, whole meeting | 35.7 | 4 | 27.4 |
| TS3003d_full | AMI Mix-Headset, whole meeting | 43.6 | 4 | 10.7 |
| ko4long | Zeroth-Korean composite (synthetic) | 60.0 | 4 | 0.0 |

- AMI Meeting Corpus, CC BY 4.0. Audio `diarizers-community/ami@8cdaae2eaf`; turns from
  BUTSpeechFIT/AMI-diarization-setup `only_words`; words from `edinburghcstr/ami` ihm test (utterance
  level: the word-level annotation server could not be reached).
- Second AMI reference for DER: `nttcslab-sp/diar-forced-alignment@9527b7c` (not committed).
  `only_words` counts short pauses between words as speech; forced alignment does not.
- Zeroth-Korean, CC BY 4.0: sentences of different people spliced with 0.2-1.0 s gaps.

## Conditions

- Gemini (`gemini-transcribe-1`): A is words and speakers from one request with diarization on. B is the
  words of a second request with diarization off, joined to local turns.
- Soniox (`stt-async-v6`, open-scribe's adapter, diarization on): D is its own words and speakers; E and F
  join the same words to local turns.
- Daglo (async API, `ko-KR` or `en-US`, `speakerDiarization.enable`): G own, H with Nemotron 3.
- Control: words joined with the recogniser's own segments by the same rule. For Soniox and Daglo the
  words are the same as in D and G, so it reproduces them within 0.1 point and is not tabled.
- Segments: runs of one speaker's words with gaps of at most 1.0 s.
- Local: Nemotron 3 (MLX `mlx-community/Nemotron-3-Diarization@59ed2dbf`, threshold 0.5) and pyannote
  community-1 (segmentation step 0.2) from `feat/local-engines`; words are joined with its
  `assign_speakers` to the one-speaker view. No corrected Nemotron configuration exists.
- No speaker count was given to anything, no language hint to Gemini or Soniox. One run each.

## Excerpts (15 minutes or less)

Means:

| words and speakers | English cpWER | English word speaker error | Korean cpWER | Korean word speaker error |
|---|---|---|---|---|
| Gemini | 18.4 | 1.3 | 42.7 | 10.1 |
| Gemini words + Nemotron 3 | 22.1 | 0.5 | 25.7 | 1.5 |
| Gemini words + pyannote | 25.7 | 2.0 | 27.0 | 2.4 |
| Gemini words + Gemini segments (control) | 21.5 | 1.8 | 41.6 | 10.0 |
| Soniox | 39.9 | 17.4 | 38.4 | 9.3 |
| Soniox words + Nemotron 3 | 22.2 | 0.5 | 25.7 | 1.5 |
| Soniox words + pyannote | 28.5 | 2.4 | 27.0 | 2.4 |
| Daglo | 31.6 | 1.9 | 30.4 | 5.7 |
| Daglo words + Nemotron 3 | 31.6 | 0.8 | 24.2 | 1.5 |
| Daglo words + pyannote | 33.8 | 1.7 | 25.5 | 2.3 |

cpWER (%): word errors after joining each speaker's words and pairing speakers optimally.

| clip | A: Gemini | control | B + Nemotron 3 | B + pyannote |
|---|---|---|---|---|
| ES2004a | 20.6 | 22.2 | 21.8 | 26.2 |
| IS1009c | 14.1 | 15.7 | 16.7 | 19.4 |
| TS3003d | 17.0 | 18.6 | 18.7 | 22.0 |
| EN2002a | 21.7 | 29.5 | 31.0 | 35.3 |
| ko2 | 33.1 | 32.6 | 26.4 | 27.0 |
| ko4 | 57.7 | 55.5 | 19.7 | 20.6 |
| ko8 | 37.2 | 36.7 | 31.1 | 33.4 |

| clip | D: Soniox | E: + Nemotron 3 | F: + pyannote | G: Daglo | H: + Nemotron 3 | Daglo + pyannote |
|---|---|---|---|---|---|---|
| ES2004a | 44.2 | 22.7 | 30.5 | 34.2 | 32.6 | 34.3 |
| IS1009c | 14.7 | 17.2 | 20.6 | 24.4 | 24.5 | 24.7 |
| TS3003d | 51.2 | 17.7 | 23.2 | 30.4 | 30.6 | 31.8 |
| EN2002a | 49.3 | 31.3 | 39.8 | 37.3 | 38.6 | 44.5 |
| ko2 | 26.6 | 26.4 | 27.2 | 25.2 | 25.2 | 25.8 |
| ko4 | 19.7 | 20.1 | 21.1 | 18.0 | 18.0 | 19.0 |
| ko8 | 69.0 | 30.5 | 32.5 | 47.9 | 29.4 | 31.7 |

Word speaker error (%): of recognised words whose midpoint has exactly one reference speaker, the share
given to another. Overlaps and non-speech are left out.

| clip | A: Gemini | control | B + Nemotron 3 | B + pyannote |
|---|---|---|---|---|
| ES2004a | 1.2 | 1.2 | 1.0 | 1.9 |
| IS1009c | 0.4 | 0.3 | 0.3 | 2.1 |
| TS3003d | 1.3 | 0.9 | 0.1 | 0.9 |
| EN2002a | 2.3 | 4.6 | 0.8 | 3.2 |
| ko2 | 3.4 | 3.2 | 0.0 | 0.5 |
| ko4 | 19.7 | 19.6 | 0.0 | 0.6 |
| ko8 | 7.1 | 7.3 | 4.6 | 6.2 |

| clip | D: Soniox | E: + Nemotron 3 | F: + pyannote | G: Daglo | H: + Nemotron 3 | Daglo + pyannote |
|---|---|---|---|---|---|---|
| ES2004a | 21.5 | 0.5 | 2.5 | 2.5 | 0.3 | 1.5 |
| IS1009c | 0.6 | 0.4 | 2.2 | 2.3 | 0.4 | 1.8 |
| TS3003d | 25.0 | 0.6 | 1.7 | 1.1 | 1.2 | 0.9 |
| EN2002a | 22.6 | 0.4 | 3.3 | 1.7 | 1.3 | 2.8 |
| ko2 | 0.0 | 0.0 | 0.5 | 0.0 | 0.0 | 0.5 |
| ko4 | 0.0 | 0.0 | 0.7 | 0.0 | 0.0 | 0.6 |
| ko8 | 27.8 | 4.5 | 6.0 | 17.2 | 4.4 | 6.0 |

Korean cpCER (spacing ignored):

| clip | A: Gemini | control | B + Nemotron 3 | B + pyannote | D: Soniox | E: + Nemotron 3 | F: + pyannote | G: Daglo | H: + Nemotron 3 | Daglo + pyannote |
|---|---|---|---|---|---|---|---|---|---|---|
| ko2 | 15.7 | 15.5 | 8.6 | 9.2 | 7.9 | 8.1 | 8.9 | 7.8 | 7.8 | 8.4 |
| ko4 | 43.4 | 43.1 | 4.7 | 6.0 | 5.3 | 5.9 | 7.3 | 4.6 | 4.6 | 5.9 |
| ko8 | 21.7 | 21.5 | 14.7 | 17.1 | 57.8 | 15.7 | 18.0 | 34.4 | 14.7 | 17.2 |

Speakers in the words / reference:

| clip | A: Gemini | control | B + Nemotron 3 | B + pyannote |
|---|---|---|---|---|
| ES2004a | 4/4 | 4/4 | 4/4 | 4/4 |
| IS1009c | 3/4 | 3/4 | 3/4 | 2/4 |
| TS3003d | 4/4 | 4/4 | 4/4 | 4/4 |
| EN2002a | 4/4 | 4/4 | 4/4 | 4/4 |
| ko2 | 3/2 | 3/2 | 2/2 | 2/2 |
| ko4 | 3/4 | 3/4 | 4/4 | 4/4 |
| ko8 | 11/8 | 11/8 | 8/8 | 7/8 |

| clip | D: Soniox | E: + Nemotron 3 | F: + pyannote | G: Daglo | H: + Nemotron 3 | Daglo + pyannote |
|---|---|---|---|---|---|---|
| ES2004a | 3/4 | 4/4 | 4/4 | 4/4 | 4/4 | 4/4 |
| IS1009c | 2/4 | 3/4 | 2/4 | 5/4 | 3/4 | 2/4 |
| TS3003d | 3/4 | 4/4 | 4/4 | 4/4 | 4/4 | 4/4 |
| EN2002a | 3/4 | 4/4 | 4/4 | 5/4 | 4/4 | 4/4 |
| ko2 | 2/2 | 2/2 | 2/2 | 2/2 | 2/2 | 2/2 |
| ko4 | 4/4 | 4/4 | 4/4 | 4/4 | 4/4 | 4/4 |
| ko8 | 5/8 | 8/8 | 7/8 | 8/8 | 8/8 | 7/8 |

## Long recordings

| words and speakers | English cpWER | English word speaker error | Korean cpWER | Korean word speaker error |
|---|---|---|---|---|
| Soniox | 81.7 | 42.0 | 24.3 | 1.0 |
| Soniox words + Nemotron 3 | 25.4 | 0.9 | 22.6 | 0.0 |
| Soniox words + pyannote | 34.7 | 3.9 | 22.7 | 0.1 |
| Daglo | 35.8 | 2.4 | 21.2 | 0.2 |
| Daglo words + Nemotron 3 | 35.6 | 1.2 | 20.9 | 0.0 |
| Daglo words + pyannote | 40.3 | 3.2 | 21.0 | 0.1 |

cpWER (%):

| clip | D: Soniox | E: + Nemotron 3 | F: + pyannote | G: Daglo | H: + Nemotron 3 | Daglo + pyannote |
|---|---|---|---|---|---|---|
| EN2002a_full | 84.4 | 30.9 | 40.6 | 41.4 | 41.1 | 45.5 |
| TS3003d_full | 79.1 | 19.9 | 28.9 | 30.1 | 30.1 | 35.0 |
| ko4long | 24.3 | 22.6 | 22.7 | 21.2 | 20.9 | 21.0 |

Word speaker error (%):

| clip | D: Soniox | E: + Nemotron 3 | F: + pyannote | G: Daglo | H: + Nemotron 3 | Daglo + pyannote |
|---|---|---|---|---|---|---|
| EN2002a_full | 42.1 | 1.0 | 3.6 | 2.6 | 1.2 | 2.8 |
| TS3003d_full | 41.9 | 0.8 | 4.3 | 2.2 | 1.2 | 3.6 |
| ko4long | 1.0 | 0.0 | 0.1 | 0.2 | 0.0 | 0.1 |

Speakers in the words / reference:

| clip | D: Soniox | E: + Nemotron 3 | F: + pyannote | G: Daglo | H: + Nemotron 3 | Daglo + pyannote |
|---|---|---|---|---|---|---|
| EN2002a_full | 3/4 | 4/4 | 4/4 | 6/4 | 4/4 | 4/4 |
| TS3003d_full | 2/4 | 4/4 | 4/4 | 4/4 | 4/4 | 4/4 |
| ko4long | 4/4 | 4/4 | 4/4 | 4/4 | 4/4 | 4/4 |

Drift: word speaker error in the first third -> last third, under one speaker mapping for the whole
recording (speakers heard in each third):

| clip | D: Soniox | E: + Nemotron 3 | F: + pyannote | G: Daglo | H: + Nemotron 3 | Daglo + pyannote |
|---|---|---|---|---|---|---|
| EN2002a_full | 30.5 -> 34.4 (2/3) | 0.4 -> 2.1 (4/4) | 3.4 -> 5.4 (4/4) | 1.6 -> 4.2 (5/6) | 0.8 -> 1.8 (4/4) | 3.0 -> 3.9 (4/4) |
| TS3003d_full | 42.0 -> 64.0 (2/2) | 0.5 -> 1.3 (4/4) | 2.0 -> 5.1 (4/4) | 1.3 -> 3.4 (4/4) | 1.0 -> 1.1 (4/4) | 1.6 -> 3.5 (4/4) |
| ko4long | 0.0 -> 1.7 (4/4) | 0.0 -> 0.0 (4/4) | 0.0 -> 0.1 (4/4) | 0.0 -> 0.0 (4/4) | 0.0 -> 0.0 (4/4) | 0.0 -> 0.0 (4/4) |

## Recognition alone

WER / CER (%) against the reference words, speakers ignored.

| clip | gemini A | gemini B | soniox | daglo |
|---|---|---|---|---|
| ES2004a | 20.0 / 15.6 | 20.3 / 16.2 | 22.9 / 18.7 | 30.8 / 25.7 |
| IS1009c | 14.3 / 5.4 | 15.1 / 5.6 | 14.4 / 6.7 | 21.7 / 12.3 |
| TS3003d | 17.3 / 12.9 | 18.0 / 13.3 | 17.8 / 14.0 | 29.7 / 23.8 |
| EN2002a | 24.2 / 19.6 | 25.1 / 20.5 | 28.7 / 22.1 | 36.3 / 29.6 |
| ko2 | 27.0 / 9.3 | 26.4 / 8.7 | 26.4 / 8.0 | 24.9 / 7.9 |
| ko4 | 22.4 / 5.2 | 19.6 / 4.7 | 19.6 / 5.3 | 18.0 / 4.6 |
| ko8 | 24.7 / 6.8 | 23.3 / 6.2 | 22.8 / 7.1 | 21.6 / 6.2 |

| clip | soniox | daglo |
|---|---|---|
| EN2002a_full | 29.6 / 22.7 | 39.2 / 32.4 |
| TS3003d_full | 19.7 / 15.0 | 28.7 / 21.8 |
| ko4long | 22.6 / 6.1 | 20.8 / 5.8 |

## DER

Overlap is scored for every system; miss / false alarm / confusion are in percent. A recogniser's segments
are built from word times, so pauses and second voices are wrong by construction: for those rows only
confusion says something about speakers. Soniox gives every token a 60 ms span, so its word ends are not
real ends; Daglo's and Gemini's words are longer.

Means, collar 0 / 0.25 s on each side:

| timeline | English, only_words | English, forced alignment | Korean, splice positions |
|---|---|---|---|
| Gemini seg. | 32.6 / 25.1 | 49.0 / 34.9 | 17.3 / 12.5 |
| Soniox seg. | 40.6 / 33.4 | 46.1 / 27.9 | 14.5 / 11.3 |
| Daglo seg. | 35.3 / 25.7 | 43.5 / 19.9 | 10.1 / 7.8 |
| Nemotron 3 full | 24.1 / 22.2 | 9.0 / 3.4 | 6.3 / 5.6 |
| Nemotron 3 one-spk | 29.8 / 25.8 | 15.2 / 5.3 | 6.3 / 5.6 |
| pyannote full | 17.3 / 11.1 | 31.4 / 13.0 | 6.9 / 4.6 |
| pyannote one-spk | 22.5 / 15.2 | 32.6 / 13.1 | 6.7 / 4.4 |

Long recordings:

| timeline | English, only_words | English, forced alignment | Korean, splice positions |
|---|---|---|---|
| Soniox seg. | 63.1 / 57.0 | 73.0 / 54.7 | 6.3 / 2.9 |
| Daglo seg. | 43.1 / 32.7 | 53.1 / 28.2 | 3.6 / 1.9 |
| Nemotron 3 full | 30.7 / 29.3 | 11.4 / 4.2 | 3.8 / 3.3 |
| Nemotron 3 one-spk | 37.3 / 33.5 | 18.7 / 7.7 | 3.8 / 3.3 |
| pyannote full | 21.3 / 14.0 | 41.6 / 19.4 | 4.2 / 2.0 |
| pyannote one-spk | 27.9 / 19.4 | 43.5 / 21.0 | 4.1 / 1.9 |

Between Nemotron 3 and pyannote on AMI, `only_words` favours pyannote (most of Nemotron's error is miss)
and forced alignment favours Nemotron 3.

Excerpts, `only_words` / splice reference, collar 0:

| clip | Gemini seg. | Soniox seg. | Daglo seg. | Nemotron 3 full | Nemotron 3 one-spk | pyannote full | pyannote one-spk |
|---|---|---|---|---|---|---|---|
| ES2004a | 42.5 (22.5/17.3/2.7) | 50.2 (33.8/1.9/14.5) | 44.4 (39.2/3.3/1.8) | 30.1 (28.9/0.6/0.6) | 36.9 (36.2/0.2/0.5) | 22.7 (15.0/3.3/4.4) | 26.8 (23.3/1.6/2.0) |
| IS1009c | 24.7 (7.4/16.8/0.5) | 17.4 (10.8/5.7/0.9) | 19.6 (12.0/5.6/1.9) | 14.1 (11.0/2.1/1.1) | 14.9 (13.3/0.6/1.0) | 12.7 (7.1/3.0/2.7) | 13.1 (8.3/1.9/2.9) |
| TS3003d | 27.8 (15.7/9.5/2.6) | 43.9 (25.6/2.0/16.3) | 34.6 (29.7/4.4/0.5) | 29.2 (28.3/0.6/0.2) | 33.1 (32.6/0.3/0.2) | 16.5 (11.2/3.5/1.8) | 21.3 (17.0/2.9/1.4) |
| EN2002a | 35.5 (27.8/5.3/2.4) | 51.1 (34.0/2.3/14.7) | 42.7 (39.1/2.7/0.9) | 23.1 (21.9/0.8/0.4) | 34.4 (34.0/0.1/0.3) | 17.2 (10.1/2.4/4.7) | 28.9 (25.4/1.2/2.3) |
| ko2 | 11.3 (4.8/3.5/3.0) | 6.5 (5.8/0.8/0.0) | 5.9 (4.4/1.5/0.0) | 6.1 (6.0/0.1/0.0) | 6.1 (6.0/0.1/0.0) | 6.4 (3.9/2.0/0.4) | 5.7 (3.9/1.3/0.5) |
| ko4 | 26.1 (2.2/4.7/19.1) | 5.5 (4.5/1.1/0.0) | 3.2 (2.3/0.9/0.0) | 3.4 (3.2/0.1/0.0) | 3.4 (3.2/0.1/0.0) | 4.1 (1.7/1.7/0.7) | 4.1 (1.7/1.7/0.7) |
| ko8 | 14.4 (2.3/4.8/7.4) | 31.5 (5.0/0.8/25.6) | 21.1 (3.0/2.0/16.1) | 9.3 (6.6/0.1/2.6) | 9.3 (6.6/0.1/2.6) | 10.2 (2.4/1.9/5.9) | 10.2 (2.4/1.6/6.2) |

Excerpts, `only_words` / splice reference, collar 0.25:

| clip | Gemini seg. | Soniox seg. | Daglo seg. | Nemotron 3 full | Nemotron 3 one-spk | pyannote full | pyannote one-spk |
|---|---|---|---|---|---|---|---|
| ES2004a | 35.6 (14.6/19.5/1.5) | 42.9 (25.0/1.4/16.5) | 33.8 (30.1/2.6/1.1) | 28.0 (27.6/0.2/0.2) | 32.2 (32.0/0.0/0.2) | 15.2 (10.6/2.1/2.5) | 17.9 (16.0/1.0/0.9) |
| IS1009c | 18.7 (3.7/14.9/0.1) | 10.3 (5.7/4.1/0.5) | 11.2 (7.0/2.9/1.3) | 11.5 (9.9/0.8/0.8) | 11.6 (10.8/0.0/0.8) | 8.2 (5.2/1.0/2.0) | 7.8 (5.5/0.2/2.1) |
| TS3003d | 18.8 (9.2/8.0/1.6) | 36.0 (17.5/1.2/17.3) | 24.0 (21.0/2.9/0.1) | 27.8 (27.6/0.1/0.0) | 29.7 (29.6/0.1/0.0) | 10.2 (7.7/1.8/0.7) | 13.9 (11.6/1.8/0.4) |
| EN2002a | 27.2 (21.3/4.5/1.4) | 44.5 (26.4/1.7/16.4) | 33.9 (31.3/2.2/0.4) | 21.6 (21.3/0.2/0.1) | 29.7 (29.7/0.1/0.0) | 10.9 (7.3/1.0/2.7) | 21.1 (19.5/0.6/0.9) |
| ko2 | 7.2 (3.4/0.8/3.0) | 3.8 (3.8/0.0/0.0) | 3.7 (3.6/0.2/0.0) | 5.6 (5.6/0.0/0.0) | 5.6 (5.6/0.0/0.0) | 4.5 (3.4/0.7/0.5) | 3.8 (3.4/0.0/0.5) |
| ko4 | 20.7 (0.8/1.0/18.8) | 1.8 (1.4/0.4/0.0) | 1.2 (1.2/0.0/0.0) | 2.6 (2.6/0.0/0.0) | 2.6 (2.6/0.0/0.0) | 1.8 (1.1/0.0/0.7) | 1.8 (1.1/0.0/0.7) |
| ko8 | 9.5 (0.8/1.5/7.1) | 28.4 (1.8/0.2/26.4) | 18.4 (2.0/0.3/16.1) | 8.5 (6.0/0.0/2.5) | 8.5 (6.0/0.0/2.5) | 7.6 (1.6/0.3/5.6) | 7.5 (1.6/0.0/5.9) |

Excerpts, forced alignment, collar 0:

| clip | Gemini seg. | Soniox seg. | Daglo seg. | Nemotron 3 full | Nemotron 3 one-spk | pyannote full | pyannote one-spk |
|---|---|---|---|---|---|---|---|
| ES2004a | 63.5 (15.3/43.4/4.8) | 52.4 (21.7/13.7/17.1) | 48.0 (28.5/15.2/4.3) | 11.9 (7.3/4.2/0.5) | 18.9 (16.0/2.4/0.5) | 40.2 (6.7/26.1/7.4) | 38.7 (13.3/19.2/6.2) |
| IS1009c | 34.4 (6.5/27.2/0.7) | 22.8 (8.7/13.4/0.8) | 27.4 (10.5/13.8/3.0) | 7.3 (2.8/3.2/1.3) | 8.1 (5.1/1.4/1.5) | 14.2 (2.7/8.4/3.1) | 14.7 (4.1/7.3/3.3) |
| TS3003d | 54.8 (10.9/40.2/3.8) | 55.9 (15.7/20.9/19.3) | 52.7 (24.0/27.0/1.7) | 7.6 (3.9/3.5/0.3) | 12.1 (9.4/2.6/0.1) | 37.9 (3.7/30.8/3.4) | 38.8 (8.3/26.7/3.8) |
| EN2002a | 43.4 (21.3/18.7/3.4) | 53.1 (25.0/10.8/17.2) | 46.0 (32.3/12.2/1.5) | 9.4 (4.7/3.8/0.9) | 21.6 (19.0/2.1/0.5) | 33.4 (5.0/21.0/7.4) | 38.0 (18.2/13.4/6.4) |

Excerpts, forced alignment, collar 0.25:

| clip | Gemini seg. | Soniox seg. | Daglo seg. | Nemotron 3 full | Nemotron 3 one-spk | pyannote full | pyannote one-spk |
|---|---|---|---|---|---|---|---|
| ES2004a | 57.1 (3.9/52.0/1.2) | 31.6 (5.8/6.5/19.3) | 21.7 (11.0/9.5/1.3) | 4.8 (3.0/1.6/0.2) | 6.4 (5.5/0.7/0.2) | 18.9 (1.2/15.3/2.4) | 16.6 (3.2/11.1/2.3) |
| IS1009c | 22.8 (2.5/20.3/0.0) | 9.5 (2.9/6.1/0.4) | 11.1 (4.8/4.8/1.5) | 4.2 (1.7/1.3/1.1) | 3.6 (2.0/0.4/1.3) | 4.1 (0.9/1.3/1.9) | 3.9 (1.1/0.9/1.9) |
| TS3003d | 36.3 (2.2/32.7/1.4) | 34.2 (2.3/9.8/22.1) | 26.2 (9.1/17.1/0.0) | 1.5 (0.8/0.7/0.0) | 2.4 (1.9/0.5/0.0) | 16.2 (0.4/14.9/0.9) | 16.5 (1.3/14.3/0.9) |
| EN2002a | 23.3 (8.6/13.3/1.5) | 36.3 (8.5/5.7/22.1) | 20.7 (12.6/7.8/0.3) | 2.9 (1.1/1.6/0.3) | 8.6 (7.1/1.5/0.0) | 12.9 (0.4/8.9/3.6) | 15.3 (6.5/6.1/2.7) |

Long, `only_words` / splice reference, collar 0:

| clip | Soniox seg. | Daglo seg. | Nemotron 3 full | Nemotron 3 one-spk | pyannote full | pyannote one-spk |
|---|---|---|---|---|---|---|
| EN2002a_full | 64.7 (37.3/2.0/25.4) | 47.7 (44.1/1.7/1.9) | 30.0 (27.7/1.1/1.2) | 39.3 (38.3/0.3/0.7) | 21.8 (13.4/2.8/5.6) | 31.6 (27.1/1.1/3.3) |
| TS3003d_full | 61.5 (27.8/4.2/29.4) | 38.6 (30.8/6.4/1.3) | 31.5 (30.2/0.9/0.4) | 35.4 (34.6/0.5/0.3) | 20.9 (11.7/4.7/4.5) | 24.2 (16.9/3.7/3.6) |
| ko4long | 6.3 (4.6/0.6/1.0) | 3.6 (2.5/0.9/0.2) | 3.8 (3.6/0.1/0.0) | 3.8 (3.6/0.1/0.0) | 4.2 (2.2/1.8/0.1) | 4.1 (2.2/1.7/0.1) |

Long, `only_words` / splice reference, collar 0.25:

| clip | Soniox seg. | Daglo seg. | Nemotron 3 full | Nemotron 3 one-spk | pyannote full | pyannote one-spk |
|---|---|---|---|---|---|---|
| EN2002a_full | 58.4 (29.3/1.1/28.0) | 38.1 (35.7/1.0/1.3) | 28.2 (26.8/0.5/0.8) | 34.7 (34.1/0.1/0.5) | 15.0 (10.1/1.3/3.6) | 23.4 (21.1/0.5/1.9) |
| TS3003d_full | 55.6 (20.3/3.0/32.2) | 27.2 (22.2/4.6/0.4) | 30.3 (30.1/0.2/0.1) | 32.4 (32.2/0.1/0.1) | 13.0 (8.4/2.1/2.5) | 15.4 (11.5/1.9/2.0) |
| ko4long | 2.9 (1.8/0.1/1.0) | 1.9 (1.7/0.0/0.1) | 3.3 (3.3/0.0/0.0) | 3.3 (3.3/0.0/0.0) | 2.0 (1.8/0.1/0.1) | 1.9 (1.8/0.0/0.1) |

Long, forced alignment, collar 0:

| clip | Soniox seg. | Daglo seg. | Nemotron 3 full | Nemotron 3 one-spk | pyannote full | pyannote one-spk |
|---|---|---|---|---|---|---|
| EN2002a_full | 70.4 (27.0/12.8/30.6) | 49.9 (35.0/11.4/3.4) | 14.3 (7.8/5.1/1.5) | 24.3 (20.6/2.7/1.0) | 39.9 (6.3/25.0/8.6) | 42.4 (18.2/16.4/7.8) |
| TS3003d_full | 75.6 (17.3/23.8/34.6) | 56.3 (24.2/29.6/2.5) | 8.4 (4.7/3.2/0.5) | 13.1 (10.5/2.3/0.4) | 43.4 (3.7/33.4/6.3) | 44.5 (8.7/29.7/6.1) |

Long, forced alignment, collar 0.25:

| clip | Soniox seg. | Daglo seg. | Nemotron 3 full | Nemotron 3 one-spk | pyannote full | pyannote one-spk |
|---|---|---|---|---|---|---|
| EN2002a_full | 51.2 (12.1/5.3/33.9) | 24.0 (17.5/5.3/1.2) | 6.6 (3.3/2.5/0.8) | 11.7 (9.8/1.4/0.5) | 17.3 (1.8/11.4/4.1) | 19.5 (8.2/8.2/3.0) |
| TS3003d_full | 58.2 (3.8/14.2/40.2) | 32.4 (10.7/21.3/0.4) | 1.8 (0.9/0.8/0.1) | 3.7 (3.1/0.5/0.1) | 21.5 (0.4/18.7/2.4) | 22.6 (2.4/17.9/2.2) |

## Denominators

Reference words for cpWER, and words counted for word speaker error (in brackets: without a speaker).

| clip | reference words | A | B | Soniox | Daglo |
|---|---|---|---|---|---|
| ES2004a | 1090 | 737 (0) | 722 (0) | 754 (0) | 677 (0) |
| IS1009c | 926 | 782 (0) | 776 (0) | 803 (0) | 709 (0) |
| TS3003d | 996 | 768 (0) | 763 (0) | 803 (0) | 657 (0) |
| EN2002a | 1667 | 950 (0) | 976 (0) | 948 (0) | 871 (0) |
| ko2 | 481 | 440 (0) | 441 (0) | 440 (0) | 435 (0) |
| ko4 | 710 | 695 (0) | 689 (0) | 700 (0) | 682 (0) |
| ko8 | 935 | 870 (0) | 877 (0) | 887 (0) | 870 (0) |

| clip | reference words | Soniox | Daglo |
|---|---|---|---|
| EN2002a_full | 7632 | 4540 (0) | 3853 (0) |
| TS3003d_full | 5359 | 4153 (0) | 3494 (0) |
| ko4long | 7200 | 6858 (0) | 6737 (0) |

## Cost, deletion and retention

- Gemini: 14 requests, 91.2 audio minutes, about $0.29 at list ($0.0032/min). No pending job or upload left.
- Soniox: 10 files, 185.0 minutes, $0.31 at list ($0.10/hour). All 20 files and transcriptions made here
  answered 404 afterwards, asked for by id; the account was not listed.
- Daglo: 11 requests (10 clips and a 30 s probe), 2,068 KRW with VAT at list (10 KRW/min). **The API has no
  delete endpoint and its documents state no retention period for API uploads**: the 11 uploads and results
  remain at Daglo. The consumer terms say data is used to improve the service only with consent.
- Local runs on an Apple M3 Max took 1-5 s (Nemotron 3) and 10-65 s (pyannote) per clip, no upload.

## Limits

- 4 AMI meetings (2 of them also whole), all with 4 speakers; synthetic Korean; one run per condition.
- Many comparisons on few clips: intervals are uncorrected.
- Still needed for Korean defaults: real Korean meeting audio with a reference.

## Reproducing

```sh
python scripts/compare_gemini_diarization.py prepare OUT --bench BENCH/ami --ami-text AMI_TEXT.json --zeroth zeroth.parquet
python scripts/compare_gemini_diarization.py prepare-long OUT --bench BENCH/ami --ami-text AMI_TEXT.json --zeroth zeroth.parquet
GEMINI_API_KEY=... python scripts/compare_gemini_diarization.py gemini OUT --cap 0.35     # billed
SONIOX_API_KEY=... python scripts/compare_gemini_diarization.py soniox OUT --cap 0.40     # billed
DAGLO_API_KEY=... python scripts/compare_gemini_diarization.py daglo OUT --cap 3000       # billed, KRW
# local systems write OUT/local/<system>/ and OUT/local-exclusive/<system>/
python scripts/compare_gemini_diarization.py score OUT --merge PATH_TO/src/core/speech/local/merge.py --alt-ref diar-forced-alignment
```

`BENCH/ami` is what `benchmark_local.py data` and `mix` of `feat/local-engines` produce. `AMI_TEXT.json`
holds `{"revision": ..., "rows": [{meeting_id, text, begin_time, end_time, speaker_id}]}` from the
`edinburghcstr/ami` ihm test split.
