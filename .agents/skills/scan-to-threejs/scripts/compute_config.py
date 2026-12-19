#!/usr/bin/env python3
"""Resolve compute endpoints (LLM, vision model, reconstruction worker) for the helpers.

Same rules as tools/compute/config.mjs in the companion repository:
compute.config.example.json → compute.config.json → MA_COMPUTE_PROFILE → MA_* overrides.
Secrets come only from the environment variable a profile names (apiKeyEnv/tokenEnv) or
MA_LLM_API_KEY / MA_VISION_API_KEY / MA_WORKER_TOKEN. Standard library only.

usage: compute_config.py [--profile NAME] [--json]
"""
import argparse
import json
import os
import re
from pathlib import Path

PLACEHOLDER = re.compile(r'NEO_MAC_PRO_HOST|SERVED_(?:VISION_)?MODEL_NAME|OPENAI_(?:VISION_)?MODEL_NAME')
KINDS = ('llm', 'vision', 'worker')


def project_root(start=None):
    """Nearest directory holding compute.config(.example).json, from start or the working dir."""
    env = os.environ.get('MA_PROJECT_ROOT')
    if env:
        return Path(env)
    here = Path(start or os.getcwd()).resolve()
    for d in (here, *here.parents):
        if (d / 'compute.config.example.json').exists() or (d / 'compute.config.json').exists():
            return d
    return None


def load_file(env=None, root=None):
    env = os.environ if env is None else env
    root = Path(root) if root else project_root()
    if env.get('MA_COMPUTE_CONFIG'):
        path = Path(env['MA_COMPUTE_CONFIG'])
        if not path.is_absolute() and root:
            path = root / path
    else:
        path = (root / 'compute.config.json') if root else None
    if path and path.exists():
        return path, json.loads(path.read_text())
    example = root / 'compute.config.example.json' if root else None
    if example and example.exists():
        return example, json.loads(example.read_text())
    return None, {'activeProfile': 'local', 'profiles': {'local': {'llm': None, 'vision': None, 'worker': None}}}


def resolve(profile=None, env=None, root=None):
    env = os.environ if env is None else env
    path, data = load_file(env, root)
    profiles = data.get('profiles') or {}
    name = profile or env.get('MA_COMPUTE_PROFILE') or data.get('activeProfile') or 'local'
    if name not in profiles:
        raise ValueError(f'unknown compute profile {name!r}; known: {", ".join(profiles)}')
    p = profiles[name]
    endpoints = {}
    for kind in KINDS:
        base = p.get(kind)
        up = kind.upper()
        url = env.get('MA_WORKER_URL') if kind == 'worker' else env.get(f'MA_{up}_BASE_URL')
        if not url and not base:
            endpoints[kind] = None
            continue
        ep = dict(base or {})
        if url:
            ep['baseUrl'] = url
            if kind == 'vision':
                ep['enabled'] = True
        if kind != 'worker' and env.get(f'MA_{up}_MODEL'):
            ep['model'] = env[f'MA_{up}_MODEL']
        ep['baseUrl'] = str(ep.get('baseUrl') or '').rstrip('/')
        ep['configured'] = bool(ep['baseUrl']) and not PLACEHOLDER.search(ep['baseUrl']) \
            and not (ep.get('model') and PLACEHOLDER.search(ep['model']))
        if kind == 'vision' and ep.get('enabled') is False:
            ep['configured'] = False
        if kind == 'worker':
            ep['secret'] = env.get('MA_WORKER_TOKEN') or (env.get(ep['tokenEnv']) if ep.get('tokenEnv') else None)
        else:
            ep['secret'] = env.get(f'MA_{up}_API_KEY') or (env.get(ep['apiKeyEnv']) if ep.get('apiKeyEnv') else None)
        endpoints[kind] = ep
    return {'name': name, 'label': p.get('label', name), 'file': str(path) if path else None, 'endpoints': endpoints}


def public(resolved):
    out = dict(resolved)
    out['endpoints'] = {k: (None if ep is None else {**{a: b for a, b in ep.items() if a != 'secret'}, 'hasSecret': bool(ep.get('secret'))})
                        for k, ep in resolved['endpoints'].items()}
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--profile')
    ap.add_argument('--json', action='store_true')
    a = ap.parse_args()
    r = public(resolve(a.profile))
    if a.json:
        print(json.dumps(r, indent=1))
        return
    print(f"profile {r['name']} ({r['label']}) from {r['file']}")
    for kind, ep in r['endpoints'].items():
        if ep is None:
            print(f'  {kind:7s} not used')
        else:
            state = 'ready' if ep['configured'] else 'not configured'
            print(f"  {kind:7s} {state:15s} {ep['baseUrl']} {ep.get('model') or ''}")


if __name__ == '__main__':
    main()
