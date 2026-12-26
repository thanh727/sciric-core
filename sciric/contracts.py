"""Versioned, JSON-compatible contracts used across module boundaries."""

import hashlib
import json
import re
from pathlib import Path

SCHEMA = "1.0"
VISIBILITY = {"local", "project", "public"}
SEMVER = r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def json_digest(value):
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


def string(value):
    return isinstance(value, str) and bool(value.strip())


def identifier(value):
    return type(value) is str and re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,127}", value) is not None


def version(value):
    if type(value) is not str or re.fullmatch(SEMVER, value) is None:
        return False
    prerelease = value.split("+", 1)[0].partition("-")[2]
    return all(not part.isdigit() or len(part) == 1 or not part.startswith("0")
               for part in prerelease.split("."))


def sha256(value):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def choice(*options):
    return lambda value: type(value) is str and value in options


def list_of(check):
    return lambda value: type(value) is list and all(check(item) for item in value)


def fields(name, data, spec):
    if type(data) is not dict or data.get("schema") != SCHEMA:
        raise ValueError(f"{name} requires schema {SCHEMA}")
    unexpected = data.keys() - spec.keys() - {"schema"}
    if unexpected:
        raise ValueError(f"{name} has unsupported fields: {', '.join(sorted(unexpected))}")
    for key, check in spec.items():
        if key not in data or not check(data[key]):
            raise ValueError(f"{name}.{key} is invalid")
    return data


def artifact_ref(data):
    return fields("ArtifactRef", data, {
        "id": identifier, "kind": identifier, "version": version, "sha256": sha256,
        "source": string, "path": string, "visibility": choice(*VISIBILITY),
    })


def nested(check):
    def validate(value):
        try:
            check(value)
        except ValueError:
            return False
        return True
    return validate


def module_manifest(data):
    result = fields("ModuleManifest", data, {
        "id": identifier, "version": version, "capabilities": list_of(identifier),
        "entrypoints": lambda value: type(value) is dict and bool(value)
        and all(identifier(key) and string(target) for key, target in value.items()),
        "dependencies": list_of(identifier), "visibility": choice(*VISIBILITY),
        "host_requires": list_of(identifier),
    })
    if set(result["capabilities"]) != result["entrypoints"].keys():
        raise ValueError("capabilities must match entrypoints")
    if len(set(result["capabilities"])) != len(result["capabilities"]):
        raise ValueError("duplicate capability")
    return result


def host_capabilities(data):
    flag = lambda value: type(value) is bool
    return fields("HostCapabilities", data, {
        "host": choice("codex-cli", "codex-desktop", "standalone"),
        "topics": flag, "tools": flag, "model_selection": flag,
        "install": flag, "usage": flag, "workers": flag, "limits": list_of(string),
    })


def task_request(data):
    return fields("TaskRequest", data, {
        "id": identifier, "goal": string, "module": lambda value: value is None or identifier(value),
        "capability": identifier, "inputs": list_of(nested(artifact_ref)),
        "acceptance": list_of(string), "permissions": list_of(identifier),
        "limits": lambda value: type(value) is dict
        and all(identifier(key) and type(limit) is int and limit >= 0 for key, limit in value.items()),
    })


def task_result(data):
    return fields("TaskResult", data, {
        "id": identifier, "status": choice("routed", "pending", "blocked", "failed", "completed"),
        "outputs": list_of(nested(artifact_ref)), "evidence": list_of(string),
        "open_findings": list_of(identifier),
        "usage": lambda value: type(value) is dict and all(
            identifier(key) and (amount is None or type(amount) is int and amount >= 0)
            for key, amount in value.items()
        ),
        "resume": lambda value: value is None or string(value),
    })
