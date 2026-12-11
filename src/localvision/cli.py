"""Command-line entry point for LocalVision."""

import argparse
import json
import sys
from pathlib import Path

from .demo_data import demo_inputs, list_profiles, load_profile
from .ocr import OCRError
from .pipeline import LocalVision


def _arguments():
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument('--data-dir', type=Path, help='Use a separate local image and result store.')
    shared.add_argument('--backend', choices=['auto', 'apple', 'tesseract'], default='auto')
    shared.add_argument('--language', action='append', default=[], metavar='CODE',
                        help='Recognition language. Repeat to set several.')
    parser = argparse.ArgumentParser(prog='localvision', description='Read photos locally and extract structured fields.')
    commands = parser.add_subparsers(dest='command', required=True)

    scan = commands.add_parser('scan', parents=[shared], help='Read one or more files, folders or public image URLs.')
    profile = scan.add_mutually_exclusive_group()
    profile.add_argument('--profile', metavar='ID', help='Use a bundled extraction profile.')
    profile.add_argument('--rules', type=Path, help='Use your own JSON rules file.')
    scan.add_argument('--force', action='store_true', help='Repeat recognition even when OCR has been cached.')
    scan.add_argument('sources', nargs='+', metavar='SOURCE')

    demo = commands.add_parser('demo', parents=[shared], help='Process the bundled synthetic photos.')
    demo.add_argument('batch', nargs='?', default='all', metavar='PROFILE_ID')
    demo.add_argument('--force', action='store_true')
    commands.add_parser('profiles', help='List the sample extraction profiles.')

    search = commands.add_parser('search', parents=[shared], help='Search past results.')
    _filters(search)
    search.add_argument('--limit', type=int, default=200)
    export = commands.add_parser('export', parents=[shared], help='Export past results as CSV or JSON.')
    _filters(export)
    export.add_argument('--format', choices=['json', 'csv'], required=True)
    export.add_argument('--output', type=Path, help='Write to this path instead of standard output.')

    serve = commands.add_parser('serve', parents=[shared], help='Start the visual workspace in a local browser.')
    serve.add_argument('--host', default='127.0.0.1')
    serve.add_argument('--port', type=int, default=8765)
    serve.add_argument('--open', action='store_true', help='Open the workspace in the default browser.')
    return parser


def _filters(parser):
    parser.add_argument('--query', default='', help='Find a phrase in OCR, extracted fields, or decisions.')
    parser.add_argument('--status', choices=['ok', 'review', 'failed'])


def _display(value):
    print(json.dumps(value, ensure_ascii=False, indent=2))


def main(argv=None):
    args = _arguments().parse_args(argv)
    try:
        if args.command == 'profiles':
            _display(list_profiles())
            return 0
        app = LocalVision(args.data_dir, args.backend, args.language)
        if args.command == 'scan':
            config = load_profile(args.profile) if args.profile else args.rules
            results = app.process(args.sources, config, force=args.force)
        elif args.command == 'demo':
            results = [app.process(path, config, force=args.force)[0] for path, config in demo_inputs(args.batch)]
        elif args.command == 'search':
            _display(app.list_results(args.query, args.status, args.limit))
            return 0
        elif args.command == 'export':
            exported = app.export(args.format, args.query, args.status)
            if args.output:
                with args.output.open('w', encoding='utf-8', newline='') as file:
                    file.write(exported)
            else:
                sys.stdout.write(exported)
            return 0
        elif args.command == 'serve':
            from .web import serve

            serve(app, args.host, args.port, open_browser=args.open)
            return 0
        _display(results)
        return 1 if any(result['status'] == 'failed' for result in results) else 0
    except (OSError, ValueError, OCRError) as error:
        print(f'LocalVision: {error}', file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
