"""A bounded App Server client for public, text-only foreground workers."""

import hashlib
import json
import os

from cro_app_transport import AppTransport
from cro_release_profile import installed_restricted


DISABLED = (
    "apps", "browser_use", "browser_use_external", "computer_use", "in_app_browser",
    "code_mode", "hooks", "memories", "multi_agent", "multi_agent_v2", "plugins",
    "request_permissions_tool", "shell_tool", "skill_mcp_dependency_install", "view_image",
)
PROFILE = "cro-public-text"


class PublicWorkerTransport(AppTransport):
    """Keep legacy adapters restricted. Activate this connection only after preflight."""

    def __init__(self, executable, workspace, *, deadline, cancelled, governing_check, approved_prompt_sha256):
        self.governing_check = governing_check
        self.approved_prompt_sha256 = approved_prompt_sha256
        self.checked_settings = None
        self.isolated_thread = False
        super().__init__(executable, workspace, deadline=deadline, cancelled=cancelled)

    def _worker_enabled(self, requested):
        return False

    def _initialize(self):
        return super()._initialize() | {"capabilities": {"experimentalApi": True}}

    def _storage_options(self):
        return ['-c', 'sqlite_home=' + json.dumps(str(self.workspace / 'sqlite')),
                '-c', 'log_dir=' + json.dumps(str(self.workspace / 'logs'))]

    def _command(self, binary):
        command = super()._command(binary)
        for name in DISABLED:
            command.extend(("--disable", name))
        return command + ["-c", 'web_search="disabled"', "-c", "agents.enabled=false",
                          "-c", "skills.bundled.enabled=false", "-c", 'analytics.enabled=false',
                          "-c", "check_for_update_on_startup=false", "-c", "features.remote_plugin=false",
                          "-c", "features.plugin_discovery_prefetch=false",
                          *self._storage_options(),
                          "-c", "default_permissions=" + json.dumps(PROFILE),
                          "-c", f'permissions.{PROFILE}={{filesystem={{":minimal"="read"}},network={{enabled=false}}}}']

    def _environment(self):
        names = ("HOME", "CODEX_HOME", "TMPDIR", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE")
        return {key: os.environ[key] for key in names if key in os.environ} | {
            "PATH": "/usr/bin:/bin", "TMPDIR": str(self.workspace)}

    def preflight(self, settings, deadline):
        """Check effective local controls without sending a model prompt."""
        cwd = str(self.workspace)
        configuration = self._request("config/read", {"cwd": cwd}, deadline)
        config = configuration["config"]
        explicit_endpoints = {"openai_base_url", "chatgpt_base_url", "model_providers"} & configuration.get("origins", {}).keys()
        features = config.get("features") or {}
        profile = (config.get("permissions") or {}).get(PROFILE) or {}
        filesystem = {key: value for key, value in (profile.get("filesystem") or {}).items() if value is not None}
        network = {key: value for key, value in (profile.get("network") or {}).items() if value is not None}
        if (config.get("default_permissions") != PROFILE or profile.get("extends") is not None
                or profile.get("workspace_roots") or profile.get("credentials")
                or filesystem != {":minimal": "read"} or network != {"enabled": False}):
            return "unexpected_effective_permission_profile"
        if (not all(features.get(name) is False for name in DISABLED)
                or config.get("web_search") != "disabled"
                or (config.get("agents") or {}).get("enabled") is not False
                or ((config.get("skills") or {}).get("bundled") or {}).get("enabled") is not False
                or explicit_endpoints or config.get("openai_base_url")
                or config.get("model_providers") or config.get("model_provider") not in (None, "openai")):
            return "ambient_capability_or_context"
        hooks = self._request("hooks/list", {"cwds": [cwd]}, deadline)["data"]
        if (len(hooks) != 1 or hooks[0].get("cwd") != cwd
                or hooks[0].get("errors") or any(hook.get("enabled") is not False and hook.get("isManaged") is not False
                                                 for hook in hooks[0]["hooks"])):
            return "ambient_or_unattributed_managed_hooks"
        models = self._request("model/list", {"limit": 100, "includeHidden": False}, deadline)["data"]
        supported = any(model.get("model") == settings["model"] and settings["reasoning"] in {
            effort.get("reasoningEffort") for effort in model.get("supportedReasoningEfforts", [])
        } for model in models)
        if not supported:
            return "sol_or_effort_not_advertised"
        self.checked_settings = settings.copy()
        return None

    def activate(self):
        self.activated_worker = (self.checked_settings is not None and not installed_restricted()
                                 and self.governing_check() is True)
        return self.activated_worker

    def request(self, method, params, deadline):
        if method in ("thread/start", "turn/start"):
            effort = params.get("effort") if method == "turn/start" else params.get("config", {}).get("model_reasoning_effort")
            if self.checked_settings != {"model": params.get("model"), "reasoning": effort} or self.governing_check() is not True:
                raise ValueError("worker launch authorization expired or the settings changed")
        if method == "turn/start":
            if not self.isolated_thread:
                raise ValueError("native isolated thread was not verified")
            inputs = params.get("input")
            if (not isinstance(inputs, list) or len(inputs) != 1 or not isinstance(inputs[0], dict)
                    or not isinstance(inputs[0].get("text"), str)
                    or hashlib.sha256(inputs[0]["text"].encode()).hexdigest() != self.approved_prompt_sha256):
                raise ValueError("turn input does not match the authorized worker prompt")
        result = super().request(method, params, deadline)
        if method == "thread/start":
            if (result.get("cwd") != str(self.workspace) or result.get("approvalPolicy") != "never"
                    or result.get("isolatedDynamicTools") is not True
                    or result.get("sandbox") != {"type": "readOnly", "networkAccess": False}
                    or (result.get("activePermissionProfile") or {}).get("id") != PROFILE
                    or (result.get("activePermissionProfile") or {}).get("extends") is not None
                    or result.get("instructionSources") != []):
                raise ValueError("native worker isolation or permission profile was not verified")
            rows = self._request("hooks/list", {"threadId": self.thread}, deadline)["data"]
            if (len(rows) != 1 or rows[0].get("cwd") != str(self.workspace) or rows[0].get("warnings")
                    or rows[0].get("errors") or any(hook.get("enabled") is not False for hook in rows[0]["hooks"])):
                raise ValueError("unexpected active hook on the owned thread")
            self.isolated_thread = True
        return result

    def _request(self, method, params, deadline, **kwargs):
        if method == "thread/start":
            # AppTransport validates the legacy request first. Replace its broad read-only
            # sandbox with a native allowlist profile and the runtime's tool-free mode.
            params = {key: value for key, value in params.items() if key != "sandbox"}
            params.update({"isolatedDynamicTools": True, "environments": [], "dynamicTools": [],
                           "permissions": PROFILE, "baseInstructions": "Perform the task supplied by the approved host.",
                           "developerInstructions": ""})
        return super()._request(method, params, deadline, **kwargs)
