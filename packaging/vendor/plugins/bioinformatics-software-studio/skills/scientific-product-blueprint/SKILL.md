---
name: scientific-product-blueprint
description: "Turn a bioinformatics software idea or scientific research need into an implementable, finite product contract. Use when defining a pipeline, research application, experimental dataset, user personas, method assumptions, tool capability gaps, safe benchmark, project data model, or scientific acceptance criteria before coding."
---

# Scientific Product Blueprint

Produce a contract short enough to build, but precise enough to reject misleading scientific output. Do not write a speculative multi-phase roadmap unless requested.

## Process

1. If the pipeline was selected through `bioinformatics-pipeline-research`, inspect its frozen research dossier and source register; independently verify any uncertain scientific or dataset claims before converting them into a product requirement. Record unresolved gaps; a research `BUILD_READY` status alone is not scientific validation. Identify the *research question* and intended operator (undergraduate, computational biologist, lab scientist, etc.). Distinguish what the software must compute from what the scientist must interpret.
2. Confirm assay/data modality: FASTQ, assembled genome, mass spectra, expression matrix, imaging, amplicon, clinical or synthetic. Declare read/sample/replicate identities and critical metadata.
3. Verify acceptable source data: reference URL/accession/version, rights, files, checksums, experimental conditions, sample layout, controls, restrictions and computational size. Do not invent absent details.
4. Inspect validated reference pipeline applicability profiles **first**; reuse the whole verified recipe when it fits the question and experimental design. Otherwise inspect existing Scientific Harness capabilities and use `scientific-workflow-composition` to adapt or compose verified adapters before proposing new integration. Specify genuinely missing tools; identify data-type and method boundaries.
5. Sketch a readable Manual-first journey: import → inspect → configure → execute → interpret → export → save/reopen. Give each block user-facing biological meaning and a defined input/output contract.
6. Define acceptance: reproducible computation on permitted data, scientific consistency, independent benchmark where available, visible warnings, end-user workflow, data persistence and regression.
7. Define data lifecycle with `scientific-data-lifecycle`: specify retained results/viewer dependencies, raw ownership, shared reference strategy, archive/reopen behavior and what requires restoring inputs to rerun. Never make test/raw retention an accidental product default.
8. Define excluded scope and validation maturity; distinguish synthetic engineering fixtures from experimental real-data validation.

## Required output: Goal contract

Create `TASK.md` with: `Scientific question`, `Intended user`, `Supported input/output`, `Verified dataset and design`, `Workflow blocks`, `Reusable versus missing capabilities`, `Independent checks`, `UX acceptance`, `Scientific limitations`, `Owner authorization boundaries`, `Non-goals`, and `Done means`.

## Scientific rules

Separate reference truth from discovery in benchmarks. Do not conflate reads with samples, technical with biological replicates, relative abundance with absolute abundance, a bin with a closed genome, or a model prediction with experimental verification. When method applicability is uncertain, record a scientific gate rather than confidently selecting a tool from name similarity alone.

See `references/DATASET_CONTRACT.md` for minimum source-manifest fields.

## Dual-track blueprint fields

In addition to the Goal contract, record `Delivery route` (reused reference, adapted reference, existing-capability composition, new tool and/or new reference), `Scientific applicability profile`, `Manual pipeline coverage contribution`, `Reusable capability coverage contribution`, `Composition graph and acceptance`, and `Validation inheritance/reset`. Reference-pipeline reuse inherits *only the demonstrated applicable scope*. Adapted/new compositions have no inherited end-to-end validation. One execution harness and one scientific graph model must serve Manual reference workflows and user-defined workflows.
