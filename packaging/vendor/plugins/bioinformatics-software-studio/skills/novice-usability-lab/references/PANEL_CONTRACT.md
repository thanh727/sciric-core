# Five-person simulated usability panel contract

## Reviewer assignments

Create five distinct undergraduate personas with beginner-level knowledge from different biological domains relevant to the actual product. For each, set `id`, `domain`, `task`, and `pipeline`. Do not reuse a pipeline unless the Owner specifically asks for repeated-task studies. Record all assignments in `panel_manifest.json`; there are **no hardcoded AMBP pipeline numbers**.

## Required manifest

```json
{
  "panel_type": "AI_SIMULATED_UNDERGRAD_NONCODERS",
  "actual_human_participants": 0,
  "app_version": "observed version or unknown",
  "local_ai": "OFF",
  "library_isolation": "VERIFIED_COPY",
  "students": [
    {"id":"U01", "domain":"example", "pipeline":"user-defined", "task":"example", "session_status":"COMPLETED", "review":"reviews/U01.md"}
  ]
}
```

Use all five IDs U01–U05. `local_ai` may be `NOT_APPLICABLE` if the evaluated application has no AI feature. State-changing journeys require `VERIFIED_COPY` isolation. `READ_ONLY_ONLY` and `NOT_ESTABLISHED` cannot claim full new-project or execution tests.

## Findings CSV

Columns: `id,reviewer,pipeline,task,severity,category,observation_type,title,steps_to_reproduce,expected,actual,evidence,proposed_fix,acceptance_criteria,status`.

An `OBSERVED` issue must point to an existing screenshot, trace or other in-scope evidence file. A simulated student's *impression* is a role-based interpretation, not external user testimony. Preserve unedited original reviews after code diagnosis.

## Privacy

Use non-sensitive licensed datasets. Never expose private project content as screenshots or transcripts without authorization. Do not share results externally without permission.
