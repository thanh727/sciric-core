#!/usr/bin/env python3
"""Offline static validation of a portable, skills-only scientific software Plugin.

This is packaging validation, not OpenAI directory approval or runtime scientific QA.
"""
from __future__ import annotations
import argparse
import json
import re
import sys
from pathlib import Path

EXPECTED_SKILLS = {
    'scientific-studio-orchestrator', 'scientific-product-blueprint',
    'bioinformatics-tool-integration', 'scientific-workbench-ux',
    'scientific-validation', 'novice-usability-lab',
    'scientific-release-qa', 'bioinformatics-maintenance',
    'studio-plugin-maintenance', 'scientific-data-lifecycle',
    'bioinformatics-pipeline-research', 'scientific-workflow-composition',
    'scientific-campaign-orchestrator',
}
NAME = re.compile(r'^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$')
FRONT = re.compile(r'^---\r?\n(.*?)\r?\n---\r?\n', re.S)


def validate(root: Path) -> list[str]:
    errors = []
    if not root.is_dir():
        return ['Plugin root does not exist']
    path = root / 'plugin.json'
    try:
        manifest = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        return [f'Missing or invalid portable plugin.json: {exc}']
    if manifest.get('$schema') != 'https://agent-plugins.org/schemas/1.0.0/plugin.schema.json':
        errors.append('Portable $schema is missing/incorrect')
    if not NAME.fullmatch(manifest.get('name', '')):
        errors.append('Plugin name must be lowercase kebab-case')
    if manifest.get('version') is None or not re.fullmatch(r'\d+\.\d+\.\d+', str(manifest.get('version'))):
        errors.append('Missing semantic version')
    if not manifest.get('description'):
        errors.append('Missing plugin description')
    ext = manifest.get('extensions', {}).get('com.openai', {})
    ui = ext.get('interface', {})
    for key in ('displayName', 'shortDescription', 'longDescription', 'developerName', 'category'):
        if not ui.get(key):
            errors.append(f'Missing presentation metadata: {key}')
    for key in ('logo', 'composerIcon'):
        rel = ui.get(key, '')
        if not isinstance(rel, str) or not rel.startswith('./') or '..' in Path(rel).parts or not (root / rel).is_file():
            errors.append(f'Icon file missing/unsafe: {key}={rel}')
    onboard = ext.get('onboardingSkill', '')
    if onboard and (not onboard.startswith('./') or not (root / onboard).is_file()):
        errors.append('Invalid onboarding skill path')
    if 'mcpServers' in manifest or (root/'mcp.json').exists():
        errors.append('Package is declared skills-only; do not silently add MCP')
    skills = root/'skills'
    names = {p.name for p in skills.iterdir() if p.is_dir()} if skills.is_dir() else set()
    missing, extra = EXPECTED_SKILLS-names, names-EXPECTED_SKILLS
    if missing:
        errors.append('Missing skills: '+', '.join(sorted(missing)))
    if extra:
        errors.append('Unexpected skill folders: '+', '.join(sorted(extra)))
    for name in sorted(names):
        entry = skills/name/'SKILL.md'
        try:
            source=entry.read_text(encoding='utf-8')
        except OSError:
            errors.append(f'{name}: SKILL.md missing')
            continue
        match=FRONT.match(source)
        if not match:
            errors.append(f'{name}: invalid YAML frontmatter boundary')
            continue
        fm=match.group(1)
        nameset=[m.group(1) for m in re.finditer(r'^name:\s*([^\r\n]+)',fm,re.M)]
        desc=[m.group(1) for m in re.finditer(r'^description:\s*(.+)$',fm,re.M)]
        if nameset!=[name] or len(desc)!=1 or len(desc[0].strip())<30:
            errors.append(f'{name}: missing/mismatched name or short description')
        if '[TODO' in source or 'TODO:' in source:
            errors.append(f'{name}: placeholder in SKILL.md')
        if not (skills/name/'agents/openai.yaml').is_file():
            errors.append(f'{name}: missing agent UI metadata')
    try:
        compatibility=json.loads((root/'.codex-plugin/plugin.json').read_text(encoding='utf-8'))
        if compatibility.get('name') != manifest.get('name') or compatibility.get('version') != manifest.get('version') or compatibility.get('skills') != './skills/':
            errors.append('Codex fallback manifest mismatches portable manifest')
    except (OSError,ValueError):
        errors.append('Missing/invalid .codex-plugin/plugin.json')
    for p in root.rglob('*'):
        if p.is_symlink():
            errors.append(f'Symlink not permitted: {p.relative_to(root)}')
        if p.is_file() and p.stat().st_size > 5_000_000:
            errors.append(f'Unexpected oversized file: {p.relative_to(root)}')
    return errors


def main() -> int:
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', nargs='?', default='.')
    args=parser.parse_args()
    root=Path(args.root).expanduser().resolve()
    errors=validate(root)
    if errors:
        for msg in errors: print('ERROR:',msg)
        return 1
    print(f'PLUGIN_STRUCTURE_PASS: {root.name}, {len(EXPECTED_SKILLS)} skills, manifest and icons present')
    print('NOTE: Local structural checks only. Installation and official review remain separate.')
    return 0

if __name__=='__main__':
    raise SystemExit(main())
