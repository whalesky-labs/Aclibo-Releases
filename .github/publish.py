"""Publish a verified Desktop handoff using this repository's Actions identity."""

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile


REPO = os.environ['GITHUB_REPOSITORY']
RELEASES = f'repos/{REPO}/releases'
BOT = 'github-actions[bot]'
TARGETS = ('darwin-universal', 'windows-amd64', 'windows-arm64')


def api(path, method='GET', **fields):
    command = ['gh', 'api', '--method', method, path]
    if fields:
        command.extend(['--input', '-'])
    result = subprocess.check_output(command, input=json.dumps(fields) if fields else None, text=True)
    return json.loads(result) if result else None


def check_files(folder, tag, assets):
    version = tag[1:]
    expected = {'SHA256SUMS', 'install.sh', 'install.ps1', f'aclibo-create-{version}.dmg',
                f'aclibo-create-setup-{version}-amd64.exe', f'aclibo-create-setup-{version}-arm64.exe'}
    for target in TARGETS:
        expected.update([f'update-{target}.json', f'aclibo-create-{version}-{target}.tar.gz'])
    files = {}
    for asset in assets:
        name = asset['name']
        if name not in expected and not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._-]*\.delta', name):
            raise ValueError(f'Unexpected asset {name}')
        path = folder / name
        with path.open('xb') as stream:
            subprocess.run(['gh', 'api', f"{RELEASES}/assets/{asset['id']}",
                            '-H', 'Accept: application/octet-stream'], stdout=stream, check=True)
        digest = 'sha256:' + hashlib.sha256(path.read_bytes()).hexdigest()
        if not asset['size'] or path.stat().st_size != asset['size'] or digest != asset['digest']:
            raise ValueError(f'Invalid upload for {name}')
        files[name] = digest
    if expected - files.keys():
        raise ValueError(f'Missing release files: {expected - files.keys()}')
    notes = None
    for target in TARGETS:
        update = json.loads((folder / f'update-{target}.json').read_text())
        archive = folder / f'aclibo-create-{version}-{target}.tar.gz'
        url = f'https://github.com/{REPO}/releases/download/{tag}/{archive.name}'
        if (update['version'] != version or update['url'] != url or not update['signature']
                or update['size'] != archive.stat().st_size or (notes and update['notes'] != notes)):
            raise ValueError(f'Invalid update for {target}')
        notes = update['notes']
        if not notes.startswith('### 中文') or '\n---\n\n### English' not in notes:
            raise ValueError('Expected bilingual desktop release notes')
    return files, notes


def verify_upload(release, files, notes):
    uploaded = {asset['name']: asset['digest'] for asset in release['assets']}
    if (release['author']['login'] != BOT or uploaded != files or release['body'] != notes
            or any(asset['uploader']['login'] != BOT for asset in release['assets'])):
        raise ValueError('Check release author, uploaders, notes and asset digests')
    print(f"Verified {BOT} as author and uploader of all {len(files)} assets (SHA-256).")


def main():
    request = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text())['client_payload']
    tag, mode, source_id = request['tag'], request['mode'], request['source_id']
    if not re.fullmatch(r'v\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?', tag) or not isinstance(source_id, int):
        raise ValueError('Invalid release request')
    if mode not in ('draft', 'publish', 'verify'):
        raise ValueError('Invalid publication mode')
    source_path = f'{RELEASES}/{source_id}'
    source = api(source_path)
    if not source['draft'] or not re.fullmatch(f'handoff-{re.escape(tag)}-[0-9a-f]{{32}}', source['tag_name']):
        raise ValueError('Expected a temporary desktop handoff draft')
    target = f'check-{source_id}' if mode == 'verify' else tag
    prerelease = '-' in tag
    with tempfile.TemporaryDirectory() as directory:
        folder = Path(directory)
        files, notes = check_files(folder, tag, source['assets'])
        tags = subprocess.check_output(['gh', 'api', '--paginate', RELEASES, '--jq', '.[].tag_name'], text=True)
        if target in tags.splitlines():
            raise ValueError(f'Review the existing release for {target} before retrying')
        draft = api(RELEASES, 'POST', tag_name=target, name=f'Aclibo {tag[1:]}', body=notes,
                    draft=True, prerelease=prerelease)
        path = f"{RELEASES}/{draft['id']}"
        try:
            subprocess.run(['gh', 'release', 'upload', target, '--repo', REPO,
                            *(folder / name for name in files)], check=True)
            result = api(path)
            verify_upload(result, files, notes)
            if mode == 'publish':
                result = api(path, 'PATCH', draft=False, prerelease=prerelease,
                             make_latest='false' if prerelease else 'true')
                verify_upload(result, files, notes)
            if result['draft'] != (mode != 'publish') or result['prerelease'] != prerelease:
                raise ValueError('Unexpected release state')
            print(result['html_url'])
        except Exception:
            if api(path)['draft']:
                api(path, 'DELETE')
            raise
        if mode == 'verify':
            api(path, 'DELETE')
        if api(source_path)['draft']:
            api(source_path, 'DELETE')


if __name__ == '__main__':
    main()
