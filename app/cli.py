"""Explicit administrator ingestion. The web upload route never calls this."""
import argparse
import json
from pathlib import Path

import httpx

from .config import ROOT, Settings
from .database import dataset_stats, ingest, initialize_permanent, permanent_connection
from .netcdf import parse_netcdf


def main():
    parser = argparse.ArgumentParser(description='FloatChat permanent collection management')
    sub = parser.add_subparsers(dest='command', required=True)
    ingest_parser = sub.add_parser('ingest', help='Permanently ingest files or a folder of Argo profile files')
    ingest_parser.add_argument('paths', nargs='+')
    sub.add_parser('seed', help='Download the curated public GDAC starter collection and permanently ingest it')
    sub.add_parser('stats', help='Show permanent collection coverage')
    args = parser.parse_args()
    settings = Settings()
    initialize_permanent(settings.database)
    if args.command == 'stats':
        with permanent_connection(settings.database) as conn:
            print(json.dumps(dataset_stats(conn), indent=2))
        return
    items = []
    if args.command == 'seed':
        manifest = json.loads((ROOT / 'data' / 'seed-manifest.json').read_text())
        cache = ROOT / 'data' / 'downloads'
        cache.mkdir(parents=True, exist_ok=True)
        for entry in manifest['files']:
            path = cache / entry['url'].rsplit('/', 1)[1]
            if not path.exists():
                print(f'Downloading {path.name} ...', flush=True)
                with httpx.Client(timeout=120, follow_redirects=True) as client:
                    response = client.get(entry['url'])
                    response.raise_for_status()
                    path.write_bytes(response.content)
            items.append((path, entry['url']))
    else:
        for arg in args.paths:
            path = Path(arg)
            candidates = sorted(path.rglob('*.nc')) if path.is_dir() else [path]
            items.extend((p, 'administrator import') for p in candidates)
    failures = []
    for path, origin in items:
        try:
            parsed = parse_netcdf(path.read_bytes(), path.name, max_rows=5_000_000)
            changed = ingest(settings.database, parsed, origin)
            print(f'{path.name}: {len(parsed.rows):,} rows; {"imported" if changed else "already imported"}', flush=True)
            for warning in parsed.warnings:
                print('  ' + warning)
        except Exception as exc:
            failures.append(path.name)
            print(f'{path.name}: FAILED: {exc}', flush=True)
    with permanent_connection(settings.database) as conn:
        print(json.dumps(dataset_stats(conn), indent=2))
    if failures:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
