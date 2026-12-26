"""Verify the linked, archived evidence for a shared-engine reference build."""

import reference_storage as storage

RECEIPT = 'reference-build.json'
IDENTITY = ('study_id', 'run_id', 'reference_sha256')
REVIEW = ('scientific_execution_verified', 'shared_engine_verified', 'registered_capabilities_verified',
          'workflow_reproducible', 'existing_evidence_preserved', 'campaign_artifacts_accounted_for')
ROLES = {'execution': 'provenance', 'configuration': 'provenance', 'workflow': 'provenance',
         'trace': 'provenance', 'result': 'result', 'registry': 'provenance', 'science': 'provenance'}
EXECUTION_FILES = ('configuration', 'workflow', 'trace', 'result')


def versioned(record):
    return isinstance(record, dict) and all(
        isinstance(record.get(key), str) and record[key].strip() for key in ('id', 'version'))


def typed_ports(ports):
    return isinstance(ports, dict) and all(
        isinstance(port, dict) and any(isinstance(port.get(key), str) and port[key].strip()
                                       for key in ('type', 'format')) for port in ports.values())


def validate(project, archive_name):
    archive_path = storage.workspace_file(project, archive_name)
    root = archive_path.parent
    archive = storage.read(archive_path)
    retained = {entry['path']: entry for entry in archive['retained']}

    def asset(name, role):
        path = storage.file_within(root, name)
        entry = retained.get(name)
        storage.require(entry and entry['role'] == role and storage.digest(path) == entry['sha256'],
                        f'Reference evidence is absent from the verified archive or changed: {name}')
        return path, entry['sha256']

    reference_path, fingerprint = asset(RECEIPT, 'provenance')
    build = storage.read(reference_path)
    ids = {key: archive[key] for key in ('study_id', 'run_id')}
    storage.require(build.get('schema_version') == 1 and all(build.get(key) == value for key, value in ids.items()),
                    'Reference evidence must identify the archived study and run')
    files = build.get('files')
    storage.require(isinstance(files, dict) and set(files) == set(ROLES), 'Reference evidence files are incomplete')
    evidence = {key: asset(files[key], role) for key, role in ROLES.items()}
    storage.require(len({path for path, _ in evidence.values()}) == len(ROLES),
                    'Reference evidence requires distinct execution and artifact files')
    execution = storage.read(evidence['execution'][0])
    storage.require(all(execution.get(key) == value for key, value in ids.items()) and
                    execution.get('status') == 'succeeded' and execution.get('shared_engine') is True and
                    versioned(execution.get('engine')), 'Completed shared-engine execution evidence is missing')
    storage.require(execution.get('sha256') == {key: evidence[key][1] for key in EXECUTION_FILES},
                    'Execution does not match the saved workflow, configuration, trace and result')
    storage.require(bool(storage.read(evidence['configuration'][0])), 'Executable workflow configuration is empty')
    science = storage.read(evidence['science'][0])
    checks = science.get('checks')
    storage.require(science.get('status') == 'PASS' and science.get('run_id') == ids['run_id'] and
                    science.get('result_sha256') == evidence['result'][1] and isinstance(checks, list) and
                    checks and all(isinstance(check, str) and check.strip() for check in checks),
                    'Scientific checks must establish agreement for the published run and result')
    capabilities = build.get('capabilities')
    tools = execution.get('tools')
    registered = storage.read(evidence['registry'][0]).get('capabilities')
    for entries in (capabilities, tools, registered):
        storage.require(isinstance(entries, list) and entries and all(map(versioned, entries)) and
                        len({row['id'] for row in entries}) == len(entries),
                        'Execution, registry and capability evidence need unique versioned tool IDs')
    selected = {row['id']: row['version'] for row in capabilities}
    storage.require(selected == {row['id']: row['version'] for row in tools},
                    'Every capability claimed must be present in the executed workflow')
    registered_by_id = {row['id']: row for row in registered}
    for entry in capabilities:
        identifier = entry['id']
        descriptor_path, descriptor_sha = asset(entry.get('descriptor'), 'provenance')
        descriptor = storage.read(descriptor_path)
        registered_tool = registered_by_id.get(identifier, {})
        storage.require(entry.get('mode') in ('new', 'reused') and descriptor.get('id') == identifier and
                        descriptor.get('version') == entry['version'] == registered_tool.get('version') and
                        registered_tool.get('sha256') == descriptor_sha and typed_ports(descriptor.get('inputs')) and
                        typed_ports(descriptor.get('outputs')) and descriptor['outputs'],
                        f'Registered capability is missing, changed, or lacks typed ports: {identifier}')
    return {**ids, 'reference_sha256': fingerprint, 'engine': execution['engine'], 'capabilities': selected}


def require_review(review, reference):
    storage.require(isinstance(review, dict) and all(review.get(key) == reference[key] for key in IDENTITY) and
                    all(review.get(key) is True for key in REVIEW),
                    'Independent shared-engine, capability, science or reproduction review is incomplete')
