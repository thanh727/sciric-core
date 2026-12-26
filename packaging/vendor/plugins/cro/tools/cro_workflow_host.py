"""Scoped public text worker for an explicitly authorized plugin workflow."""

from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, time

from cro_active_runtime import PublicWorkerTransport
from cro_app_transport import WorkerCancelled
from cro_app_worker import run
from cro_execution_authority import authorized, intent_digest
from cro_plugin_workflow import Execution
from cro_workflow import opaque

CONTRACT = 'cro.plugin.workflow.v2'
NATIVE_CLIENTS = (Path('/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex'),
                  Path('/opt/homebrew/lib/node_modules/@openai/codex/node_modules/@openai/codex-darwin-arm64'
                       '/vendor/aarch64-apple-darwin/bin/codex'))


class WorkflowTransport(PublicWorkerTransport):
    """Keep the installed Observe marker for all existing entry points."""

    def __init__(self, *args, **kwargs):
        self.turn_attempted = False
        super().__init__(*args, **kwargs)

    def _storage_options(self):
        # Ephemeral public workflows leave Codex's state location to the host.
        # Moving the production home to a fresh SQLite root can block initialize.
        return ['-c','log_dir='+json.dumps(str(self.workspace/'logs'))]

    def request(self,method,params,deadline):
        result = super().request(method,params,deadline)
        if method == 'thread/start' and result['thread'].get('ephemeral') is not True:
            self.isolated_thread = False
            raise ValueError('native host did not confirm an ephemeral thread')
        return result

    def _environment(self):
        return super()._environment() | {"CEE_CRO_WORKER":"1"}

    def activate(self):
        self.activated_worker = self.checked_settings is not None and self.governing_check() is True
        return self.activated_worker

    def _request(self, method, params, deadline, **kwargs):
        if method == 'turn/start':
            self.turn_attempted = True
        return super()._request(method, params, deadline, **kwargs)


def public_worker(decision, *, workflow, prompt, authority, work_root, deadline, cancelled,
                  accept, transport=WorkflowTransport, clients=NATIVE_CLIENTS, simulated=False):
    """Dispatch once after exact foreground authority and native isolated-thread preflight.

    `authority` comes from trusted plugin code. Returned text is consumed by that
    code, never retained in CRO telemetry. No credential copying or provider override.
    """
    blocked = lambda reason: Execution('BLOCKED', {}, {'reason': reason})
    if (not opaque(workflow) or decision.method != 'model' or not decision.settings
            or not isinstance(prompt, str) or not 0 < len(prompt.encode()) <= 32 * 1024):
        return blocked('invalid_public_worker_packet')
    remaining = min(300, int(deadline - time()))
    if remaining < 1 or cancelled():
        return blocked('cancelled_or_expired')
    # An empty working directory cannot load project-local instructions. The
    # native isolation handshake independently rejects ambient tools and hooks.
    with TemporaryDirectory(dir=work_root, prefix='cro-public-worker-') as folder:
        cwd = Path(folder).resolve()
        intent = {'schema':'cro.execution.intent.v1','workspace':str(cwd),'task':decision.task,
                  'execution':f'{workflow[:32]}-{decision.task[:40]}-{decision.attempt}',
                  'adapter':'codex_app_server','resource':'public-builder','operation':'codex_worker',
                  'sensitivity':'public','input':[],'prompt_sha256':sha256(prompt.encode()).hexdigest(),
                  'settings':decision.settings,'budget_seconds':remaining}
        key = intent_digest(intent)
        def govern():
            return (not cancelled() and time() < deadline and authorized(
                intent,workspace=cwd,governing_lookup=lambda digest: authority(intent,digest) if digest == key else None,
                available=lambda adapter,resource,settings: adapter == intent['adapter'] and resource == intent['resource']
                and settings == decision.settings,now=datetime.now(timezone.utc),prompt=prompt))
        if not govern():
            return blocked('foreground_public_transfer_not_authorized')
        boundary = monotonic() + remaining
        reason = 'isolated_app_server_unavailable'
        for client in clients:
            if not client.is_file() or cancelled() or monotonic() >= boundary:
                continue
            connection = None
            try:
                with transport(client,cwd,deadline=boundary,cancelled=cancelled,governing_check=govern,
                               approved_prompt_sha256=intent['prompt_sha256']) as connection:
                    reason = connection.preflight(decision.settings,boundary)
                    if reason or not connection.activate():
                        continue
                    result = run(connection,workspace=cwd,prompt=prompt,model=decision.settings['model'],
                                 reasoning=decision.settings['reasoning'],timeout=max(.001,boundary-monotonic()),
                                 authorize=lambda *_:govern(),cancelled=cancelled,text_only=True)
                if not connection.turn_attempted:
                    reason = result.get('failure_kind','native_isolated_thread_rejected')
                    continue
                receipt = {k:result[k] for k in ('requested','configured','turn_id','usage','terminal_status',
                           'runtime_error_code','native_isolation_confirmed') if k in result}
                receipt.update(actor=decision.actor,method=decision.method,workflow=workflow,task=decision.task,
                               context_bytes=len(prompt.encode()),usage_basis='simulated' if simulated else 'native',
                               provider_effective_reasoning=None,provider_reported_model=None,account_allowance=None)
                if result['status'] != 'COMPLETED' or not isinstance(result.get('answer'),str):
                    return Execution('UNCERTAIN',{},receipt | {'reason':result['status']})
                try:
                    artifacts = accept(result['answer'])
                except (OSError,ValueError,KeyError,TypeError) as problem:
                    artifacts = {'rejected':type(problem).__name__}
                return Execution('COMPLETED',artifacts,receipt)
            except (OSError, ValueError, KeyError, TypeError, TimeoutError, WorkerCancelled):
                if connection is not None and connection.turn_attempted:
                    return Execution('UNCERTAIN',{}, {'reason':'native_or_return_outcome_uncertain',
                                     'workflow':workflow,'task':decision.task})
                reason = 'native_preflight_rejected'
        return blocked(reason or 'native_activation_unavailable')
