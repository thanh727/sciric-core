---
name: cee-build-skill
description: Build a new reusable Codex skill from requirements, a selected conversation, an authorized project or repository, or an existing skill that needs reengineering. Use for a single skill with working instructions, tools, tests, and a local first release.
---

Start the CEE run with the selected scope, then use `builder orchestrate RUN DESCRIPTOR.json` throughout the workflow. Follow `${SCIRIC_RELEASE_DIR}/runtime/cee/docs/CEE-CRO-WORKFLOW.md` for inputs, public worker scope, recovery and actual execution status. When CRO holds, supply the authorized missing evidence or report the native limitation. Use explicit standalone fallback when required.

Use the CEE Builder foreground workflow in `${SCIRIC_RELEASE_DIR}/runtime/cee/docs/CEE-BUILDER.md`. Start with the actual task requirements and any selected topic. Reconstruct verified corrections and outcomes when building from experience. Create and checkpoint the working raw skill before searching public sources.

Choose `kind: skill`. Keep the skill directory independently usable. Wrap it in the local release container only for installation with version tracking and CEE registration. Apply CRO-FIRST and use foreground execution when workers are restricted. Use the existing independent reviewer role and exact release gates. Build and test in the authorized workspace. Install or publish a generated package only within the scope the owner granted.
