"""`local setup` and `local status`: the only commands that install or download anything."""
import argparse
import subprocess
import sys

from src.core.speech.local import runtime
from src.core.speech.local.engines import ENGINES


def main(argv):
    names = [engine.name for engine in ENGINES.values()] + [runtime.DIARIZE, runtime.NEMOTRON]
    parser = argparse.ArgumentParser(prog='scr local', description='Prepare on-device engines')
    commands = parser.add_subparsers(dest='action', required=True)
    commands.add_parser('status', help='show which engines are ready')
    prepare = commands.add_parser('setup', help='install one runtime and download its model (diarize: community-1, gated)')
    prepare.add_argument('name', choices=names)
    prepare.add_argument('--language', action='append', default=[],
                         help='tinyasr and apple-speech: language to install (repeatable; default en and ko)')
    prepare.add_argument('--from', dest='source', help='diarize (community-1): copy an existing model directory instead of downloading')
    args = parser.parse_args(argv)
    try:
        if args.action == 'status':
            for name in names:
                try:
                    runtime.ready(name)
                    state = 'ready'
                except runtime.LocalRuntimeError:
                    state = 'run: ' + runtime.setup_command(name)
                print(f'{name}\t{state}')
            print('location\t' + str(runtime.root()))
            return 0
        runtime.setup(args.name, [code.lower() for code in args.language], args.source)
        return 0
    except (runtime.LocalRuntimeError, subprocess.CalledProcessError, OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1
