"""Scoped semantic and resource retrieval for a foreground Builder workflow."""

import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlsplit

from . import builder, semantic, targets
from hashlib import sha256
from .store import digest, identifier
from .topic_history import RPC


def topological(dependencies):
    if not all(isinstance(v, list) and all(isinstance(x, str) for x in v) and len(set(v)) == len(v)
               and set(v) <= dependencies.keys() for v in dependencies.values()):
        raise ValueError('invalid component dependencies')
    order = []
    remaining = set(dependencies)
    while remaining:
        ready = sorted(k for k in remaining if set(dependencies[k]) <= set(order))
        if not ready:
            raise ValueError('component dependencies contain a cycle')
        order.extend(ready)
        remaining.difference_update(ready)
    return order


def pin_sources(sources):
    pins = {}
    for channel, source in sources.items():
        if not isinstance(source, dict) or set(source) != {'directory', 'files'}:
            raise ValueError('select a local source root and exact source files')
        directory = targets.source_path(source['directory'])
        selected = source['files']
        if not isinstance(selected, list) or not 1 <= len(selected) <= 24 or len(set(selected)) != len(selected):
            raise ValueError('select 1 to 24 exact source files')
        fingerprints = {}
        for relative in selected:
            path = directory / targets.relative(relative)
            if (path.resolve(strict=True) != path or not path.is_file() or path.stat().st_nlink != 1
                    or path.stat().st_size > 1024 * 1024 or any(part.lower() in builder.PRIVATE_NAMES
                                                              for part in Path(relative).parts)):
                raise ValueError('selected source is not an eligible bounded local file')
            raw = path.read_bytes()
            if builder.PRIVATE_CONTENT.search(raw):
                raise ValueError('selected source contains credential-like material')
            fingerprints[relative] = sha256(raw).hexdigest()
        pin = {'files': fingerprints}
        if channel == 'repository':
            from .builder_release import git
            if Path(git(directory, 'rev-parse', '--show-toplevel')).resolve() != directory:
                raise ValueError('select the exact Git repository root')
            if git(directory, 'status', '--porcelain=v1', '--untracked-files=all', '--', *selected):
                raise ValueError('repository inputs must match the named committed source')
            pin['commit'] = git(directory, 'rev-parse', 'HEAD')
        pins[channel] = pin
    return pins


def inventory(workspace, home):
    """Use the same native discovery surface as CEE release verification."""
    from scripts.deploy_macos import CLI
    with RPC(CLI, workspace, home) as rpc:
        semantic.initialize(rpc)
        rows = rpc.call('skills/list', {'cwds': [str(workspace)], 'forceReload': True})['data']
    return [{'name': item['name'], 'description': item.get('description', '')[:240], 'path': item['path']}
            for row in rows for item in row['skills'] if item.get('enabled')][:256]


def context(registry, workspace, home, thread, position=None):
    """Read exactly one explicitly selected topic. Raw windows are never persisted."""
    from scripts.deploy_macos import DESKTOP
    workspace = builder.exact_directory(workspace)
    home = builder.exact_directory(home)
    if not identifier(thread):
        raise ValueError('select an exact active or explicitly named topic')
    topic = digest([str(workspace), thread])
    with registry.connection() as db:
        prior = db.execute('SELECT session,summary FROM semantic_topics WHERE id=?', (topic,)).fetchone()
    try:
        with RPC(DESKTOP, workspace, home) as rpc:
            semantic.initialize(rpc)
            selected = semantic.verified_topic(rpc, str(workspace), thread)
            session = selected.get('sessionId') or selected.get('id')
            if selected.get('id') != thread or not identifier(session) or prior and prior[0] != session:
                raise ValueError('topic identity cannot be linked to the selected session')
            plan = semantic.plan_turns(rpc, thread, {}, None)
            anchor = digest([str(workspace), str(home), thread, session, plan])
            if position and position.get('origin') != anchor:
                raise ValueError('topic changed since the previous Builder window')
            start = position or {'index': 0, 'after': None, 'last': None, 'origin': anchor, 'fragment': None}
            rows, cursor, _ = semantic.build_window(rpc, thread, plan, start, {})
    except (ValueError, RuntimeError, OSError, TimeoutError) as problem:
        # Never return a cached summary when the current native subject could not be authenticated.
        active = thread == os.environ.get('CODEX_THREAD_ID')
        return {'purpose': 'builder', 'coverage': 'visible-only' if active else 'unavailable',
                'items': [], 'topic': topic, 'reason': type(problem).__name__}
    return {'purpose': 'builder', 'coverage': 'partial-native' if cursor['index'] < len(plan) else 'native-reviewed',
            'topic': topic, 'items': rows, 'cursor': cursor if cursor['index'] < len(plan) else None,
            'previous_semantic_context': json.loads(prior[1]) if prior else None}


def validate(spec, data):
    records, selected = data['sources'], data['capabilities']
    if (not isinstance(records, list) or len(records) > 40 or not isinstance(selected, dict)
            or set(selected) != set(spec['requirements'])):
        raise ValueError('research must include a decision for every required capability')
    sources = {}
    for row in records:
        channel, label, status = row['channel'], row['id'], row['status']
        if (channel not in builder.RESEARCH or not identifier(label) or label in sources
                or status not in {'inspected', 'unavailable', 'recorded'} or not builder.text(row['finding'])):
            raise ValueError('invalid research source or coverage')
        if status != 'unavailable':
            if not builder.text(row['source']) or not builder.text(row['evidence']):
                raise ValueError('source location and inspected evidence are required')
            if channel in {'github', 'external', 'domain'}:
                url = urlsplit(row['source'])
                if url.scheme != 'https' or not url.hostname or url.username or url.password:
                    raise ValueError('public research must reference a public HTTPS source')
                if channel == 'github' and (url.hostname != 'github.com' or '/blob/' not in url.path):
                    raise ValueError('reference the exact inspected GitHub source file')
        sources[label] = row
    for key, entry in selected.items():
        action = entry['action']
        if (action not in builder.ACTIONS or not builder.text(entry['rationale']) or not isinstance(entry['sources'], list)
                or any(ref not in sources or sources[ref]['status'] == 'unavailable' for ref in entry['sources'])
                or action in {'REUSE', 'INTEGRATE', 'ADAPT', 'REFERENCE'} and not entry['sources']
                or action in {'REUSE', 'ADAPT'} and not builder.text(entry.get('reuse_permission'))):
            raise ValueError(f'missing capability decision, evidence or reuse permission: {key}')
    return {'sources': sources, 'capabilities': selected, 'coverage': {
            channel: sorted({item['status'] for item in records if item['channel'] == channel})
            for channel in sorted(builder.RESEARCH)}}


CRO = '''
from dataclasses import asdict
import json, sys
from cro_plugin_workflow import Task, Capability, validate_graph
from cro_targeted_retry import plan_retry
from cro_release_profile import installed_restricted
from cro_model_policy import execution_effort

data = json.load(sys.stdin)
roles = tuple(data['roles'])
caps = {
  'native': Capability('native','foreground','foreground',roles),
  'checks': Capability('checks','local','independent-review',roles, True),
  'local': Capability('local','local','local-checks',roles),
}
graph = []
for task_id, requirements, independent, method in data['stages']:
    graph.append(Task(task_id, task_id, tuple(requirements), (method,), roles, ('evidence',),
                      complexity=data['complexity'], independent=independent,
                      correction='native' if independent else None))
validate_graph(graph, caps)
parts = data['components']
retry = plan_retry(parts, data['repair'], resolve_component=parts.__getitem__,
                   authorize=lambda selected: set(selected) <= parts.keys()) if data['repair'] else None
print(json.dumps({'status':'validated-by-cro','profile':'observe-advisory' if installed_restricted() else 'local',
                  'steps':[asdict(task) for task in graph], 'retry':retry,
                  'reasoning_advice':execution_effort({'complexity':data['complexity'],'risk':'medium'},None),
                  'dispatch':'foreground-only'}))
'''


def cro_plan(data, repair=()):
    fallback = {'status': 'native-fallback', 'dispatch': 'foreground-only', 'retry': sorted(repair)}
    if os.environ.get('CEE_BUILDER_CRO') == 'off':
        return fallback | {'reason': 'disabled'}
    from .builder_orchestration import active_cro_tools
    home = Path.home()
    try:
        tools = active_cro_tools(home)
    except (OSError, KeyError, ValueError, TypeError):
        tools = home/'.codex/plugins/cache/cro-local/cro/0.2.1/tools'
    if not (tools / 'cro_plugin_workflow.py').is_file():
        return fallback | {'reason': 'unavailable'}
    stages = [
        ('analysis', [], False, 'native'), ('raw', ['analysis'], False, 'native'),
        ('research', ['raw'], False, 'native'), ('architecture', ['research'], False, 'native'),
        ('architecture-review', ['architecture'], True, 'checks'),
    ]
    components = [(f'build-{key}', ['architecture-review', *(f'build-{prior}' for prior in value['needs'])], False, 'native')
                  for key, value in data['components'].items()]
    stages.extend(components)
    stages.extend([('review', [entry[0] for entry in components], True, 'checks'),
                   ('verify', ['review'], False, 'local'), ('final-review', ['verify'], True, 'checks'),
                   ('package', ['final-review'], False, 'local'), ('install', ['package'], False, 'local'),
                   ('register', ['install'], False, 'local'), ('evolution', ['register'], False, 'local')])
    arguments = {'stages': stages, 'components': data['components'], 'repair': sorted(repair), 'roles': data['roles'],
                 'complexity': 'low' if data['level'] <= 2 else 'medium' if data['level'] <= 4 else 'high'}
    try:
        result = subprocess.run([sys.executable, '-I', '-B', '-c', 'import sys;sys.path.insert(0,sys.argv[1]);' + CRO,
                                str(tools)], input=json.dumps(arguments), text=True, capture_output=True, timeout=6,
                                check=True, cwd=tools)
        return json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return fallback | {'reason': 'installed-interface-unavailable'}
