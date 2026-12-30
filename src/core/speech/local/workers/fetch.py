"""Download one pinned model revision. Runs only during `local setup`."""
import sys

from huggingface_hub import snapshot_download

repository, revision, cache = sys.argv[1:4]
print(snapshot_download(repository, revision=revision, cache_dir=cache))
