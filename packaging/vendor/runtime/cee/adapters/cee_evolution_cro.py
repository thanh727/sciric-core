"""Offer an admitted source-edit request to the existing CRO-governed host.

The host owns model dispatch, data transfer, workspace isolation and execution
attestation. Transport metadata from a worker cannot authorize its own edits.
"""

import hashlib
import json
from pathlib import Path
import subprocess
import sys

from cee import component, evolution, runtime
from cee.store import digest, identifier, scope_key


SOL = 'gpt-6.2-sol'
EFFORTS = {'low','medium','high','xhigh'}


def prepare_with_cro(registry, target, proposal, paths, distribution, *, complexity, risk):
    """Reuse the installed CRO policy in a foreground host without starting a worker."""
    if complexity not in ('low','medium','high') or risk not in ('low','medium','high'):
        raise ValueError('supply bounded technical complexity and risk')
    root = Path(distribution).resolve(strict=True)
    identity = json.loads((root/'.codex-plugin/plugin.json').read_text())
    if (identity.get('name'),identity.get('version')) != ('cro','0.2.1'):
        raise ValueError('this host contract requires CRO v0.2.1')
    script = '''
import json, sys
sys.path.insert(0,sys.argv[1])
from cro_model_policy import SOL, execution_effort, POLICY
from cro_release_profile import installed_restricted
print(json.dumps({"policy": POLICY, "settings":{"model":SOL,
    "reasoning":execution_effort({"complexity":sys.argv[2],"risk":sys.argv[3]})},
    "restricted":installed_restricted()}))
'''
    selection = json.loads(subprocess.check_output([sys.executable,'-I','-S','-B','-c',script,
                                                    str(root/'tools'),complexity,risk],timeout=5))
    intent = request(registry,target,proposal,paths,selection['settings'])
    return {'status':'installed_cro_dispatch_restricted' if selection['restricted'] else 'awaiting_authorized_host',
            'policy':selection['policy'],'intent':intent,'external_model_calls':0}


def request(registry, target, proposal, paths, settings):
    """Project only versioned facts and file digests for the trusted host."""
    if (not isinstance(settings,dict) or set(settings) != {'model','reasoning'}
            or settings['model'] != SOL or settings['reasoning'] not in EFFORTS):
        raise ValueError('a permitted CRO-selected Sol setting is required')
    if not isinstance(paths,list) or not 1 <= len(paths) <= 8 or len(set(paths)) != len(paths):
        raise ValueError('a bounded source subset is required')
    with registry.connection() as db:
        spec = evolution.target(db,target)
        improvement, lesson, revision = evolution.validated(db,scope_key(spec['scope']),proposal)
        allowed = set(spec['source']['paths'])
        if not set(paths) <= allowed:
            raise ValueError('worker files must be within the registered source scope')
    files = component.select(registry,spec,paths)
    if any(path not in files for path in paths):
        raise ValueError('worker input is absent from the pinned source')
    body = {'schema':'cee.evolution-cro.v1','target':target,'scope':spec['scope'],'proposal':proposal,
            'lesson':lesson,'revision':revision,'change':improvement['change'],'settings':settings,
            'files':{path:hashlib.sha256(files[path]).hexdigest() for path in sorted(paths)}}
    return body | {'id':digest(body)}


def accept(registry, intent, edits_file, receipt, *, host_verify):
    """Bind a host-verified CRO result to an existing deterministic plan contract."""
    verified = request(registry,intent['target'],intent['proposal'],list(intent['files']),intent['settings'])
    if verified != intent:
        raise ValueError('CRO edit request no longer matches the planned scope')
    raw = runtime.private_file(Path(edits_file),65536)
    artifact = hashlib.sha256(raw).hexdigest()
    if (not isinstance(receipt,dict) or set(receipt) != {'intent','artifact','settings','execution','status'}
            or receipt['intent'] != intent['id'] or receipt['artifact'] != artifact
            or receipt['settings'] != intent['settings'] or receipt['status'] != 'COMPLETED'
            or not identifier(receipt['execution']) or host_verify(intent,receipt) is not True):
        raise ValueError('exact independent host execution and artifact evidence are required')
    edits = json.loads(raw)
    if not isinstance(edits,list) or any(not isinstance(edit,dict) or edit.get('path') not in intent['files'] for edit in edits):
        raise ValueError('model edits exceeded the admitted source subset')
    result = evolution.plan(registry,intent['target'],intent['proposal'],edits,
                            host_evidence=receipt['execution'])
    return result | {'execution_reference':receipt['execution'],'host_verified':True,'actual_model_calls':None}
