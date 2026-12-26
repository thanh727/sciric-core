"""Version-bound context selection for a trusted domain workflow host."""

from dataclasses import asdict, dataclass
from hashlib import sha256
import json

from cro_app_transport import MAX_FRAME
from cro_manifest import private_dir
from cro_observe_store import atomic_write


def digest(text):
    return sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Evidence:
    id: str
    artifact: str
    revision: str
    section: str
    content_sha256: str
    scope: str
    uses: tuple[str, ...]
    validation: str
    validation_basis: tuple[tuple[str, str, str], ...] = ()


@dataclass(frozen=True)
class Section:
    revision: str
    text: str


class ContextIndex:
    """Use the trusted host's current section resolver and existing authority.

    The index stores metadata only. The resolver supplies the authoritative
    section in the current revision. A validation basis lists all declared
    sections on which the plugin's validation depends.
    """

    def __init__(self, scope, records, current_section, authorize):
        self.scope = scope
        records = tuple(records)
        self.records = {item.id: item for item in records}
        if len(self.records) != len(records) or any(item.scope != scope for item in records):
            raise ValueError("Duplicate or out-of-scope evidence")
        self.current_section, self.authorize = current_section, authorize

    def checkpoint(self, state_directory):
        """Store scope-bound provenance in the existing private workflow state."""
        state = private_dir(state_directory)
        atomic_write(state / "context-index.json", json.dumps(
            {"scope": self.scope, "evidence": [asdict(row) for row in self.records.values()]},
            sort_keys=True, ensure_ascii=False,
        ).encode())

    def construct(self, *, actor, task, instructions, required, validated=(), complete_artifacts=None):
        required, validated = tuple(required), frozenset(validated)
        complete_artifacts = complete_artifacts or {}
        cache, sources, blocks = {}, [], {}
        for artifact, sections in complete_artifacts.items():
            if not sections:
                raise ValueError("Full-source coverage requires the host's complete inventory")
            if len(sections) != len(set(sections)):
                raise ValueError("Duplicate section in the full-source inventory")
            for section in sections:
                current = self._read(cache, actor, task, artifact, section)
                blocks.setdefault((artifact, section), current.text)
                sources.append({"artifact": artifact, "section": section,
                                "revision": current.revision, "sha256": digest(current.text)})
        projections, seen = [], set()
        for identifier in required:
            if identifier in seen:
                continue
            seen.add(identifier)
            item = self.records.get(identifier)
            if item is None or task not in item.uses:
                raise ValueError(f"Evidence is missing or outside this task: {identifier}")
            current = self._read(cache, actor, task, item.artifact, item.section)
            if digest(current.text) != item.content_sha256:
                raise ValueError(f"Evidence content changed: {identifier}")
            validation = item.validation
            if identifier in validated:
                if item.validation != "validated":
                    raise ValueError(f"Plugin validation required: {identifier}")
                if current.revision != item.revision and not item.validation_basis:
                    raise ValueError(f"Plugin validation is bound to an earlier revision: {identifier}")
                for artifact, section, fingerprint in item.validation_basis:
                    if digest(self._read(cache, actor, task, artifact, section).text) != fingerprint:
                        raise ValueError(f"Plugin validation basis changed: {identifier}")
            elif current.revision != item.revision:
                validation = "requires_plugin_verification"
            blocks.setdefault((item.artifact, item.section), current.text)
            projections.append({"id": identifier, "artifact": item.artifact, "section": item.section,
                                "recorded_revision": item.revision, "revision": current.revision,
                                "sha256": item.content_sha256, "validation": validation,
                                "validation_basis": item.validation_basis})
        revisions = {}
        for (artifact, _), current in cache.items():
            if revisions.setdefault(artifact, current.revision) != current.revision:
                raise ValueError("Artifact revision changed during context assembly")
        if not validated <= seen:
            raise ValueError("Validated evidence IDs must be required inputs")
        return {
            "text": instructions + "".join(f"\n\n### {artifact} / {section}\n{text}"
                                           for (artifact, section), text in blocks.items()),
            "evidence": projections, "required_source_sections": sources,
            "duplicate_section_loads_avoided": len(projections) + len(sources) - len(blocks),
        }

    def _read(self, cache, actor, task, artifact, section):
        key = (artifact, section)
        if key not in cache:
            if self.authorize(self.scope, actor, task, artifact, section) is not True:
                raise PermissionError("Host evidence scope does not cover this read")
            cache[key] = self.current_section(self.scope, artifact, section)
            if not isinstance(cache[key], Section) or not cache[key].revision:
                raise ValueError("Missing current version or section")
        return cache[key]


def capacity_budget(text, *, capacity, reserved_output, ambient, history=0, tool_output=0,
                    tokenize=None, wire_bytes=MAX_FRAME):
    """Plan model context separately from the unchanged JSON-RPC frame boundary."""
    reservations = (reserved_output, ambient, history, tool_output)
    if (type(capacity) is not int or capacity <= 0
            or any(type(x) is not int or x < 0 for x in reservations)):
        raise ValueError("Supply the runtime's context window and nonnegative reserves")
    ascii_chars = sum(c.isascii() for c in text)
    estimate = (ascii_chars + 1) // 2 + len(text.encode()) - ascii_chars
    tokens = estimate if tokenize is None else tokenize(text)
    if type(tokens) is not int or tokens < 0 or tokens + sum(reservations) > capacity:
        raise ValueError("Complete evidence and response reserve exceed available context tokens")
    frame = json.dumps({"jsonrpc":"2.0","id":99999,"method":"turn/start","params":{
        "threadId":"0"*80,"input":[{"type":"text","text":text,"text_elements":[]}],
        "model":"gpt-6.2-sol","effort":"xhigh"}}, separators=(",", ":")).encode()
    if len(frame) + 1 > wire_bytes:
        raise ValueError("Complete evidence exceeds the transport frame boundary")
    return {"estimated_input_tokens": tokens, "token_count_basis": "estimate" if tokenize is None else "host_tokenizer",
            "reserved_output_tokens": reserved_output, "ambient_tokens": ambient, "history_tokens": history,
            "tool_output_tokens": tool_output, "context_window": capacity, "frame_bytes": len(frame)+1}
