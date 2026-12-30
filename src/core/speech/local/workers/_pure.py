"""The parts of the workers that need no model: loaded by file path, and tested without MLX or torch."""
# A piece is trusted to have its own language only this surely; otherwise it follows the recording.
CONFIDENT = 0.8


def pick_languages(detections):
    """(language of each piece, dominant language, None | 'mixed' | 'uncertain').

    detections: [(seconds, code, probability)] for each piece.
    """
    if not detections:
        return [], None, None
    weight = {}
    for seconds, code, probability in detections:
        weight[code] = weight.get(code, 0) + seconds * probability
    dominant = max(weight, key=weight.get)
    chosen = [code if probability >= CONFIDENT else dominant for _, code, probability in detections]
    sure = sum(seconds for seconds, _, probability in detections if probability >= CONFIDENT)
    if len(set(chosen)) > 1:
        warning = 'mixed'
    elif sure < sum(seconds for seconds, _, _ in detections) / 2:
        warning = 'uncertain'
    else:
        warning = None
    return chosen, dominant, warning


def timelines(rows, threshold, frame):
    """(one speaker at a time, everyone active, channels used) from frame x speaker probabilities."""
    speakers = len(rows[0]) if rows else 0
    everyone = [[] for _ in range(speakers)]
    single = [[] for _ in range(speakers)]

    def extend(runs, index):
        if runs and runs[-1][1] == index:
            runs[-1][1] = index + 1
        else:
            runs.append([index, index + 1])

    for index, row in enumerate(rows):
        loudest = max(range(speakers), key=row.__getitem__)
        for speaker, probability in enumerate(row):
            if probability > threshold:
                extend(everyone[speaker], index)
                if speaker == loudest:
                    extend(single[speaker], index)

    def turns(columns):
        result = [{'start': round(first * frame, 3), 'end': round(end * frame, 3), 'speaker': f'SPEAKER_{speaker:02d}'}
                  for speaker, runs in enumerate(columns) for first, end in runs]
        return sorted(result, key=lambda turn: turn['start'])

    return turns(single), turns(everyone), sum(1 for runs in everyone if runs)


def smaller_batches(stage, pipeline, key, fixed, free):
    """`stage` of a pipeline, run again with half of pipeline.<key> when it runs out of memory, down to 1.

    Only this stage is repeated: what earlier stages found stays. A size the user chose is left alone.
    """
    def run(*args, **kwargs):
        while True:
            try:
                return stage(*args, **kwargs)
            except (RuntimeError, MemoryError) as error:
                size = getattr(pipeline, key)
                # MPS says it in a RuntimeError, which pyannote does not turn into a MemoryError.
                short = isinstance(error, MemoryError) or 'out of memory' in str(error).lower()
                if fixed or size <= 1 or not short:
                    raise
            # Outside the handler: the traceback, which holds the failed tensors, is gone.
            free()
            setattr(pipeline, key, size // 2)
    return run
