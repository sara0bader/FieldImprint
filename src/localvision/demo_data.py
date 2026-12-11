"""Access the small, synthetic demo set included with the package."""

import json
from pathlib import Path

DEMO_DIR = Path(__file__).with_name('demo')


def manifest():
    with (DEMO_DIR / 'manifest.json').open(encoding='utf-8') as file:
        return json.load(file)


def load_profile(profile_id):
    if profile_id in {'text', '', None}:
        return None
    if profile_id not in manifest()['profiles']:
        raise ValueError(f'Unknown profile: {profile_id}')
    with (DEMO_DIR / 'profiles' / f'{profile_id}.json').open(encoding='utf-8') as file:
        return json.load(file)


def list_profiles():
    profiles = [{'id': 'text', 'name': 'Text only', 'description': 'Read and search all visible text.'}]
    for profile_id, description in manifest()['profiles'].items():
        profiles.append({'id': profile_id, 'name': load_profile(profile_id)['name'], 'description': description})
    return profiles


def demo_batches():
    return [{'id': 'all', 'name': 'All sample photos',
             'description': 'Try receipts, equipment, labels, and inspection photos together.'}, *list_profiles()[1:]]


def demo_inputs(batch_id):
    if batch_id != 'all' and batch_id not in manifest()['profiles']:
        raise ValueError(f'Unknown sample batch: {batch_id}')
    return [(DEMO_DIR / case['file'], load_profile(case['profile']))
            for case in manifest()['cases'] if batch_id in {'all', case['profile']}]
