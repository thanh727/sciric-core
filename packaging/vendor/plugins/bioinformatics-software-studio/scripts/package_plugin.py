#!/usr/bin/env python3
"""Deterministically validate and package a portable multi-skill plugin ZIP (single top-level folder)."""
from __future__ import annotations
import argparse
import hashlib
import json
import zipfile
from pathlib import Path
from validate_plugin import validate

EXCLUDED={'__pycache__','.DS_Store','.pytest_cache','.git'}

def package(root:Path,out_dir:Path)->tuple[Path,str]:
    problems=validate(root)
    if problems: raise ValueError('; '.join(problems))
    meta=json.loads((root/'plugin.json').read_text(encoding='utf-8'))
    out_dir.mkdir(parents=True,exist_ok=True)
    path=out_dir/f"{meta['name']}-plugin-{meta['version']}.zip"
    if path.exists(): raise FileExistsError(f'Refusing to overwrite existing release ZIP: {path}')
    with zipfile.ZipFile(path,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=9) as z:
        for file in sorted(root.rglob('*')):
            if not file.is_file() or any(p in EXCLUDED for p in file.relative_to(root).parts):continue
            if out_dir==root or out_dir in file.parents:continue
            rel=(Path(root.name)/file.relative_to(root)).as_posix()
            info=zipfile.ZipInfo(rel,date_time=(2020,1,1,0,0,0))
            info.compress_type=zipfile.ZIP_DEFLATED
            info.external_attr=(0o644&0xffff)<<16
            z.writestr(info,file.read_bytes(),compress_type=zipfile.ZIP_DEFLATED,compresslevel=9)
    h=hashlib.sha256(path.read_bytes()).hexdigest()
    sha=out_dir/(path.name+'.sha256')
    sha.write_text(f'{h}  {path.name}\n',encoding='ascii')
    return path,h


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('root',nargs='?',default='.')
    p.add_argument('--output-dir',default='./dist')
    a=p.parse_args()
    try:
        path,h=package(Path(a.root).expanduser().resolve(),Path(a.output_dir).expanduser().resolve())
        print(f'PLUGIN_ZIP={path}\nSHA256={h}')
    except Exception as e:p.exit(2,f'PACKAGE_BLOCKED: {e}\n')

if __name__=='__main__':main()
