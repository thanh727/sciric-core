---
name: bioinformatics-maintenance
description: "Maintain and update existing bioinformatics software over time: tool/database/version upgrades, security fixes, scientific method changes, workflow migration, reference replacement, dependency repair, platform compatibility, reproducibility and project-library preservation. Use for upgrade requests, regressions after upstream releases, deprecations and scientific capability lifecycle management."
---

# Bioinformatics Software Maintenance

Maintenance includes **scientific compatibility**, not just new dependency versions.

## Controlled update workflow

1. Inventory the installed app, source commit, data schemas, projects/runs, pinned tools, containers and reference databases. Read recent accepted validation and changelogs.
2. State change purpose and compatibility scope. Verify upstream releases, breaking changes, scientific result impact, security advisories and licenses from current primary sources.
3. Freeze old behavior and scientific fixture results. Establish an isolated migration/upgrade branch and a clean disposable test environment.
4. Update one coherent dependency/capability group. Preserve original databases, input data, project IDs, tool versions and previous result provenance. New tool/database outputs belong in a new execution record, never silently rewrite old science.
5. Run adapter and pipeline contract tests. Compare old/new outputs scientifically with explained discrepancies and legitimate method differences; do not assume numerical identity is always expected.
6. For storage growth, invoke `scientific-data-lifecycle`; eliminate redundant managed scratch after verified results-only archiving, preserve immutable historical results, and require explicit per-study consent for user-owned data.
7. Verify GUI compatibility, saved study reopening, schema migration, rollback, clean install and regression. Run novice GUI tests if user-facing behavior changes materially.
8. Document release notes, version bump, deprecations, compatibility matrix, altered scientific interpretation and any remaining migration risk.

## Hard boundaries

No silent major database replacement, deletion of old results, unapproved remote data transfer, destructive migration or indefinite audit loops. A controlled rollback is preferable to publishing uncertain results. Unknown experimental compatibility must be recorded as limited.

For an actual upgrade, hand off to `scientific-release-qa`; when updating this Plugin's own skill instructions or packaging, invoke `studio-plugin-maintenance` instead.
