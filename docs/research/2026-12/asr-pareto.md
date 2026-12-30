# Cost and error of the compared recognisers (2026-12-30)

![Cost per recorded hour against error](asr-pareto.png)

Points: [asr-pareto.json](asr-pareto.json). Redraw: `python scripts/plot_asr_pareto.py docs/research/2026-12/asr-pareto.json OUT.png`.
Measurements: [speaker-diarization-comparison.md](speaker-diarization-comparison.md) and
[long-korean-meeting-comparison.md](long-korean-meeting-comparison.md); the local recognisers' English points come from the
runs described in `docs/local-engines.md`, and Cohere Transcribe 2 was also run on the four English excerpts.

- Hosted cost is the list price ($1 = 1,333 KRW); Daglo includes VAT. No service sells speaker separation alone, so that
  column uses the full price.
- Local cost is the rent of a comparable cloud Mac ($1 an hour, bar $0.57 to $1.97) divided by the measured speed. It
  assumes a fully used machine and leaves out clearing other work from the machine, idle time and minimum rental periods, so
  it flatters the local points.
- One run per condition. The meeting's reference is edited text, so its error rates are high for every system.
- OpenAI is `openai/gpt-transcribe`, the default model of `scr` when this was measured, sent the way `scr` sends it: pieces of 30 seconds, with the
  language given. It returns neither speakers nor word times, so it is in the first column only. Error rates: meeting CER 12.1,
  English excerpts WER 25.9, whole English meeting WER 36.1, Korean composites CER 7.1. In the whole English meeting 2 of 72
  pieces came back empty and count as errors. 209.6 minutes at $0.0045 a minute, $0.94. Whether longer pieces do better was
  not measured.
