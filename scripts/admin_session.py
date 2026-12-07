#!/usr/bin/env python3
import argparse
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import httpx


def read_token(path):
    info = path.lstat()
    if not info.st_mode & 0o077 == 0:
        raise ValueError('token file must be 0600')
    value = path.read_text().strip()
    if len(value) != 64 or any(c not in '0123456789abcdef' for c in value):
        raise ValueError('invalid token shape')
    return value


def save_token(path, token):
    with NamedTemporaryFile(mode='w', dir=path.parent, prefix='.admin-session-', delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(token + '\n')
            handle.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description='Independent admin session login/current/renew/revoke; never prints credentials.')
    parser.add_argument('--base-url', required=True)
    parser.add_argument('--token-file', type=Path, required=True)
    parser.add_argument('--state-dir', type=Path, required=True)
    parser.add_argument('--identifier')
    parser.add_argument('--password-file', type=Path)
    parser.add_argument('action', choices=['login', 'exchange', 'current', 'renew', 'revoke'])
    args = parser.parse_args()
    args.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    args.state_dir.chmod(0o700)
    try:
        with httpx.Client(base_url=args.base_url, timeout=20) as client:
            if args.action == 'login':
                if not args.identifier or not args.password_file:
                    raise RuntimeError('identifier and password file required')
                if args.password_file.lstat().st_mode & 0o077:
                    raise RuntimeError('password file must be 0600')
                response = client.post('/api/admin/session/login', json={'identifier': args.identifier, 'password': args.password_file.read_text().rstrip('\n')})
                if response.status_code >= 400:
                    raise RuntimeError(response.json().get('detail', 'login failed'))
                result = response.json()
                save_token(args.token_file, result['token'])
                output = {'status': 'authenticated', 'expiresAt': result['expiresAt']}
            elif args.action == 'exchange':
                raise RuntimeError('old sessions cannot be exchanged; use login with identifier and password file')
            else:
                token = read_token(args.token_file)
                headers = {'Authorization': 'Bearer ' + token}
                response = client.get('/api/admin/session/current', headers=headers) if args.action == 'current' else client.post('/api/admin/session/' + args.action, headers=headers)
                if response.status_code >= 400:
                    raise RuntimeError(response.json().get('detail', args.action + ' failed'))
                result = response.json()
                output = {key: value for key, value in result.items() if key != 'token'}
        (args.state_dir / (args.action + '-result.json')).write_text(json.dumps(output, ensure_ascii=False, indent=2) + '\n')
        print(json.dumps(output, ensure_ascii=False))
    except (httpx.HTTPError, OSError, RuntimeError, ValueError, KeyError) as error:
        print('admin session stopped:', type(error).__name__, str(error) if isinstance(error, RuntimeError) else '')
        raise SystemExit(1)


if __name__ == '__main__':
    main()
