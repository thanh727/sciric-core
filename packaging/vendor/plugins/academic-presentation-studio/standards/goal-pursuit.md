# Presentation goal and handoff

The Presentation Director owns the assignment until the agreed package passes review or a material condition blocks it. Read the request, inspect the allowed material and recover known preferences and event rules first. Use the existing briefing observations and natural-language requirement capture. Present one focused set of questions only if an essential answer remains missing or conflicting. Record the interruption when it is actually presented. The owner_attention field lists previously unreported material issues. An interruption records those issues together. A recurring question is available only if the unresolved condition changes. Routine design, corrections, analysis of an already supported claim and production decisions within the brief are delegated. Explicit requirements, audience constraints, transfer permissions and requested human acceptance belong to the Owner.

## Start and resume

Create a workspace-local goal for a new presentation assignment. The original request file is the verbatim instruction. The briefing context is the existing APS briefing input with source-bound observations. `sources` lists authorized local files. If a required file is unavailable, describe its missing scope in the `missing_sources` array. Write the goal's objective in terms of the audience and the intended result.

```json
{
  "original_request": "request.txt",
  "brief_context": "briefing-input.json",
  "objective": "Explain the descriptive comparison to the methods seminar.",
  "sources": ["results.csv"],
  "deliverables": {"powerpoint": "delivery", "presenter_script": "delivery", "pdf": "projection"},
  "bounds": {"correction_cycles": 2}
}
```

Run these through the discovered installed APS CLI. Retain the same goal directory for later turns and explicit resumed sessions.

```sh
python "$APS" goal-start --workspace . --goal .aps/presentation --spec goal-input.json
python "$APS" goal-status --workspace . --goal .aps/presentation
python "$APS" goal-advance --workspace . --goal .aps/presentation --event event.json
```

Use the returned brief path in `direct`. Substantive REFINE and UPDATE use the same checkpointed delivery and review as CREATE. Set `substantial: false` for targeted minor work. DECORATE plans only input inspection, slides, projection and final content-preservation review by default. Use `{"powerpoint":"slides","pdf":"projection"}` for a limited deck with PDF. Add `presenter_script: "script"` to limited work only when requested. Explicit audio or video uses the `media` stage and the existing narrated presentation skill. Record an explicit rehearsal opt-out with `rehearsal: false`. Set `human_acceptance: true` only when the assignment requires the Owner to accept the final version.

Where the host exposes supported native Goals with authorization for this assignment, read the current native goal. Use the existing one for this objective, or create it through the host's supported goal command or tool when the user has authorized goal creation. Identify the workspace checkpoint in that objective. Record the actual returned thread and objective with the `native` action. Leave other active goals in their existing threads. Restore the workspace state first on resume and reconcile it with a native goal if available. Update native completion only after final APS acceptance and handoff. Without a supported native goal, continue in the current turn or in an explicitly resumed session using the persisted checkpoint. These commands manage local records during the current host turn.

## Execute and verify

Every event carries the latest `revision` from goal-status. Claim a runnable stage with `{"action":"claim","revision":0,"stage":"evidence","host":"CURRENT_HOST_SESSION"}`. Persist and reuse that stage's lease token. Work through the existing tools and inspect the actual results. A checkpoint contains `action: "checkpoint"`, the stage, lease token, deliverable or stage artifact paths by ID, and each named gate with `outcome` (pass or fail), `reason` and an array of workspace-local `evidence` paths. Record underlying scientific checks and host-observed visual findings in review artifacts. Successful file generation alone cannot pass a content or playback gate.

Use the existing local checks for evidence, slides, Presenter Script, media, rehearsal, adaptive requirements and layout. For substantive work, bind the source editable deck as `deck` during slides. In delivery, bind `presenter_manifest` to the final `presenter.json` and the requested `powerpoint` and `presenter_script` to the verified outputs. For a requested final native-animated PowerPoint, map `powerpoint` to `rehearsal` and bind the verified `Animated-Delivery.pptx` there. Bind projection to the reviewed `render_manifest`, and bind rehearsal to its `rehearsal_record`. Read the actual renders. Verify native PowerPoint playback when it is part of the assignment and the environment supports it. When static rendering is the authorized playback substitute, acknowledge its limits in the gate evidence and handoff. A requested narrated delivery binds the original `Narration-Timing.json` as `narration_timing`. If the automated speech review is limited, also bind `media_review` with reviewer, observations, accepted_media_sha256 keyed by the actual file names, and the resolved issue list (unresolved as an empty array). Human acceptance uses an owner_response file and accepted_sha256 keyed by the final deliverable IDs. Protect the user's evidence from generalizations the data cannot support.

For explicit SEB tasks add `external.seb` with `job` pointing to one stable workspace-relative SEB job and `authorization` describing the actual permission or the unresolved external condition. The Director invokes SEB only through its existing authorized entrypoint and retains the original receipts. On resume read that same job. An existing authorization or dispatch receipt is an execution checkpoint, not a reason to start a second job. The SEB stage requires the native completed status and the exact `reviewed_script` artifact. Final delivery must reproduce the accepted words. For authorized BSS work bind the scoped computation and real contribution in the evidence stage. Keep its reasoning and integration local unless the user authorized sharing. Neither handoff finishes the presentation.

When there is a defect, use `correct` with the affected stage and reason. Rebuild the affected versions and descendants and rerun their gates. Keep other stages and usable rendered slides or media segments. `invalidate` resets stale outputs detected by hash; changed original sources require reconciliation before reuse. A stage lease prevents overlapping host runs. After interruption, `recover` takes the prior lease and recorded confirmation that its worker stopped. Inspect any native execution receipts first. Use atomic checkpoints and a new local output version. Reuse the bound model submission and receipt.

Use `block` with the active lease, kind, reason and alternatives considered when a material limit remains. Continue stages whose dependencies are ready. Use `interrupt` to log the actual consolidated Owner question only when clarification is necessary. After new evidence or authorization, `unblock` records the changed condition. A `brief` event binds a revised briefing context after a consolidated response, or a mapping of resolved source-gap descriptions to local files. Explicit requirements outside the open issue remain bound. Record significant decisions with `decide` and classification `APS_DELEGATED`, `OWNER_CONTROLLED` or `MATERIAL_ESCALATION_REQUIRED`. Owner-controlled changes carry the actual response as evidence.

## Hand off the exact package

Run the final gate on all agreed current artifacts and a fresh reread of the original request. For CREATE and substantive REFINE/UPDATE, set `require_art_direction: true` in the goal spec and bind the passing [scientific and creative gate report](scientific-art-direction.md) as `integrity_report` in final review; legacy goal records retain their declared stage checks. A `finish` event states `COMPLETED`, `PARTIALLY_COMPLETED`, `BLOCKED` or `CANCELLED`, with the reason and material limitations. Use `COMPLETED` after the applicable scientific, timing, review, acceptance and availability gates pass. If a requested human approval is pending or a required check remains blocked, give the actual incomplete outcome. Cancellation requires the Owner's instruction. Surface the objective, final file links, consequential delegated choices and remaining issues. The checkpoint holds detailed records, hashes and execution history for future work.
