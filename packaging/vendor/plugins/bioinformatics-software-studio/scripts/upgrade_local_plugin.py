#!/usr/bin/env python3
"""Explicit, backup-first upgrade of an existing local plugin; dry-run by default.

Never modifies project data, agent templates or marketplace identities. Does not manage
public directory publication. Run only when no Codex session is using the plugin.
"""
from __future__ import annotations
import argparse
import json
import shutil
from datetime import datetime,timezone
from pathlib import Path
from install_local_plugin import NAME,plan,read_catalog
from validate_plugin import validate


def ver(text:str)->tuple[int,int,int]:
    parts=text.split('.')
    if len(parts)!=3 or not all(x.isdigit() for x in parts):
        raise ValueError(f'Expected semantic x.y.z version, got {text}')
    return tuple(map(int,parts))


def run(root:Path,scope:str,repo:Path|None,home:Path,apply:bool,stamp:str|None=None)->dict:
    problems=validate(root)
    if problems:raise ValueError('Source failed validation: '+'; '.join(problems))
    dest,marketplace,_=plan(root,scope,repo,home)
    if not dest.is_dir():raise FileNotFoundError(f'No existing plugin installation: {dest}')
    catalog=read_catalog(marketplace)
    if not any(x.get('name')==NAME for x in catalog['plugins']):raise ValueError('Marketplace does not contain the installed plugin; refusing silent registration')
    old=json.loads((dest/'plugin.json').read_text(encoding='utf-8'))
    new=json.loads((root/'plugin.json').read_text(encoding='utf-8'))
    if old.get('name')!=new.get('name'):raise ValueError('Plugin identity mismatch')
    if ver(new['version'])<=ver(old['version']):raise ValueError('Refusing same-version upgrade/downgrade')
    if dest==root or dest in root.parents or root in dest.parents:raise ValueError('Nested/same source and destination')
    stamp=stamp or datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    backup=dest.parent/f'{NAME}.backup-{old["version"]}-{stamp}'
    stage=dest.parent/f'.{NAME}.upgrade-stage-{stamp}'
    if backup.exists() or stage.exists():raise FileExistsError('Upgrade backup/staging path already exists')
    result={'mode':'APPLY' if apply else 'DRY_RUN','old':old['version'],'new':new['version'],'installed':str(dest),'backup':str(backup),'marketplace_unchanged':str(marketplace)}
    if not apply:return result
    shutil.copytree(root,stage)
    if validate(stage):
        shutil.rmtree(stage);raise ValueError('Staged plugin failed validation')
    try:
        dest.rename(backup)
        try:stage.rename(dest)
        except Exception:
            backup.rename(dest)
            raise
    finally:
        if stage.exists():shutil.rmtree(stage)
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--scope',choices=['personal','repo'],default='personal')
    parser.add_argument('--repo')
    parser.add_argument('--apply',action='store_true')
    parser.add_argument('--plugin-root',help='New plugin source; default is enclosing package')
    args=parser.parse_args()
    root=Path(args.plugin_root).expanduser().resolve() if args.plugin_root else Path(__file__).resolve().parents[1]
    repo=Path(args.repo).expanduser().resolve() if args.repo else None
    try:print(json.dumps(run(root,args.scope,repo,Path.home(),args.apply),indent=2))
    except Exception as exc:parser.exit(2,f'UPGRADE_BLOCKED: {exc}\n')

if __name__=='__main__':main()
