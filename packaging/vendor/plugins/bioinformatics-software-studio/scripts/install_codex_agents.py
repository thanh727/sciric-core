#!/usr/bin/env python3
"""Install optional Codex custom agents into a chosen scope; explicit --apply required."""
from __future__ import annotations
import argparse
import json
import shutil
from pathlib import Path


def run(root:Path,scope:str,repo:Path|None,home:Path,apply:bool)->dict:
    src=root/'templates/codex-agents'
    if not src.is_dir(): raise ValueError('Agent templates missing')
    if scope=='repo':
        if repo is None or not repo.is_dir(): raise ValueError('--repo must be an existing directory')
        dest=repo/'.codex/agents'
    else:
        dest=home/'.codex/agents'
    templates=sorted(src.glob('*.toml'))
    if len(templates)!=5: raise ValueError('Expected five agent templates')
    collisions=[x.name for x in templates if (dest/x.name).exists()]
    if collisions: raise FileExistsError('Will not overwrite existing agents: '+', '.join(collisions))
    out={'mode':'APPLY' if apply else 'DRY_RUN','destination':str(dest),'agents':[p.name for p in templates]}
    if not apply:return out
    dest.mkdir(parents=True,exist_ok=True)
    copied=[]
    try:
        for file in templates:
            shutil.copyfile(file,dest/file.name)
            copied.append(dest/file.name)
    except Exception:
        for file in copied:file.unlink(missing_ok=True)
        raise
    return out


def main()->None:
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--scope',choices=['personal','repo'],default='personal')
    parser.add_argument('--repo')
    parser.add_argument('--apply',action='store_true')
    args=parser.parse_args()
    try:
        print(json.dumps(run(Path(__file__).resolve().parents[1],args.scope,Path(args.repo).expanduser().resolve() if args.repo else None,Path.home(),args.apply),indent=2))
    except Exception as e:
        parser.exit(2,f'AGENT_INSTALL_BLOCKED: {e}\n')

if __name__=='__main__':main()
