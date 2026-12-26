# Codex Goal — Start and maintain the local scientific campaign

Use Bioinformatics Software Studio v0.5.0 `scientific-campaign-orchestrator` to start a resumable, token-efficient, long-running AMBP pipeline development campaign **on this Mac**. This is separate from installing/upgrading the Plugin.

1. Confirm the actual installed Plugin version, Codex CLI availability/authentication and AMBP repository/workspace. Confirm user projects, protected inputs and saved results are intact. Establish an isolated git development branch without overwriting work.
2. Choose **`batch20`**, which runs autonomously without approvals between pipelines and pauses after each 20 **new independent-QA-accepted** reference pipelines. If the Owner explicitly chooses continuous-until-STOP, initialize **`continuous`** instead. Do not initialize over an existing campaign; use status/resume.
3. Use the Plugin's `scientific-campaign-orchestrator/scripts/campaign.py` commands `init`, `run --detach`, `status`, `stop` and `resume`. The CLI worker must actually launch on this Mac; do not claim this chat or the Plugin installation itself is running indefinitely.
4. One-time broad landscape; persistent shortlist, capability gap map and evidence cache; each detailed research dossier and each build remains a separate finite Goal. Sequentially build and QA only one scientific pipeline at a time, with Manual GUI validation, real independent benchmark, Results-Only archive and source/Owner preservation.
5. Honor disk floor, scratch capacity, token/call budget and independent scientific evidence gates. If blocked, preserve state and pause rather than asking for routine micro-approvals or faking completion.
6. Show the Owner the installed Plugin path, actual local worker PID and exact STOP/status commands, plus campaign checkpoint location. Do not claim any new pipeline is complete until the real build and independent QA pass.

Do not modify unrelated repositories, delete Owner data, merge to main, deploy or purchase external services.
