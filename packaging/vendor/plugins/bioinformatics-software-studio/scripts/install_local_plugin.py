#!/usr/bin/env python3
"""Add this skills-only Plugin to a personal or repository Codex marketplace; dry-run by default.

Never overwrite an installed Plugin or existing marketplace entry.
"""
from __future__ import annotations
import argparse
import json
import shutil
from pathlib import Path

NAME='bioinformatics-software-studio'


def plan(root:Path, scope:str, repo:Path|None, home:Path) -> tuple[Path,Path,str]:
    if scope=='repo':
        if repo is None or not repo.is_dir():
            raise ValueError('--repo must name an existing directory for repo scope')
        dest=repo/'plugins'/NAME
        marketplace=repo/'.agents/plugins/marketplace.json'
        source_path='./plugins/'+NAME
    else:
        dest=home/'.codex/plugins'/NAME
        marketplace=home/'.agents/plugins/marketplace.json'
        source_path='./.codex/plugins/'+NAME
    return dest,marketplace,source_path


def read_catalog(path:Path) -> dict:
    if path.exists():
        obj=json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(obj,dict) or not isinstance(obj.get('plugins'),list):
            raise ValueError(f'Invalid marketplace catalog: {path}')
        return obj
    return {'name':'bioinformatics-local','interface':{'displayName':'Local Scientific Plugins'},'plugins':[]}


def run(root:Path,scope:str,repo:Path|None,home:Path,apply:bool)->dict:
    from validate_plugin import validate
    problems=validate(root)
    if problems:
        raise ValueError('Plugin package failed validation: '+', '.join(problems))
    dest,mp,source_path=plan(root,scope,repo,home)
    if dest.exists():
        raise FileExistsError(f'Refusing overwrite; plugin already installed: {dest}')
    if root==dest or root in dest.parents or dest in root.parents:
        raise ValueError('Source/destination are nested or identical; choose another installation path')
    cat=read_catalog(mp)
    if any(x.get('name')==NAME for x in cat['plugins']):
        raise FileExistsError(f'Refusing duplicate marketplace entry in {mp}')
    entry={'name':NAME,'source':{'source':'local','path':source_path},'policy':{'installation':'AVAILABLE','authentication':'ON_INSTALL'},'category':'Developer Tools'}
    result={'mode':'APPLY' if apply else 'DRY_RUN','source':str(root),'destination':str(dest),'marketplace':str(mp),'entry':entry}
    if not apply:
        return result
    dest.parent.mkdir(parents=True,exist_ok=True)
    shutil.copytree(root,dest,symlinks=False)
    cat['plugins'].append(entry)
    try:
        mp.parent.mkdir(parents=True,exist_ok=True)
        tmp=mp.with_name(mp.name+'.tmp-bioinformatics-studio')
        tmp.write_text(json.dumps(cat,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        tmp.replace(mp)
    except Exception:
        shutil.rmtree(dest)
        raise
    return result


def main()->None:
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--scope',choices=['personal','repo'],default='personal')
    p.add_argument('--repo',help='Existing research repository for repo scope')
    p.add_argument('--apply',action='store_true',help='Make changes; otherwise dry-run only')
    p.add_argument('--plugin-root',help='Override source package directory (normally parent of scripts/)')
    args=p.parse_args()
    root=Path(args.plugin_root).expanduser().resolve() if args.plugin_root else Path(__file__).resolve().parents[1]
    repo=Path(args.repo).expanduser().resolve() if args.repo else None
    try:
        print(json.dumps(run(root,args.scope,repo,Path.home(),args.apply),indent=2,ensure_ascii=False))
    except Exception as exc:
        p.exit(2,f'INSTALL_BLOCKED: {exc}\n')

if __name__=='__main__':
    main()
