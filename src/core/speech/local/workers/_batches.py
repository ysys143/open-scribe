"""Halving a community-1 stage that ran out of memory. Needs no model; only the diarizer's cache key includes it."""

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
