---
name: scientific-validation
description: "Independently evaluate the scientific correctness, dataset provenance, benchmark integrity and evidence of a bioinformatics pipeline or scientific software feature. Use when verifying actual computational results, methodology, sample design, reference comparison, FDR/statistical interpretation, uncertainty, validation levels or claims that a feature is scientifically ready."
---

# Scientific Validation

For a pipeline discovered by `bioinformatics-pipeline-research`, challenge the source dossier and independently verify scientific applicability, dataset permission, benchmark independence and real-data acceptance. A traceable literature dossier or passing JSON validation is not a substitute for empirical science.

Independent scientific verification is separate from code tests and should not accept claims solely from implementation reports.

## Workflow reuse is not inherited scientific correctness

- An existing validated recipe can be reused only **within its documented Scientific Applicability Profile**: assay, organism, input, replicates, study design, reference resources, parameter bounds and output expectations.
- Adapting that recipe, recombining validated adapters or changing experimental context creates a **new scientific validation obligation**. Typed I/O, graph acyclicity and source-diff checks are necessary engineering checks, not biological verification.
- For `COMPOSE_EXISTING` specifically verify the same result is generated through the shared harness using real permitted test data; do not treat a successful mock or unchanged source as biological validation.

## Procedure

1. Freeze the exact dataset, software versions, parameters and reference resources. Verify independent metadata, accessions and hashes as available.
2. Reconstruct what method actually ran from receipts and outputs. Distinguish source FASTQ, assembly, spectra, count matrix, simulations and cached results.
3. Check method applicability to assay modality, sample design, reference choice, mapping/normalization/statistics, sequencing chemistry, biological versus technical replicates, missingness and uncertainty.
4. Use independent scientific consistency checks and reference comparisons where scientifically appropriate. Keep benchmark labels out of discovery stages; freeze predictions before evaluating them.
5. Inspect output values, coordinate/identifier integrity, totals, quality metrics, edge cases and interpretation. Never equate a strong score in one metric with complete biological validation.
6. Assign explicit validation level: `A_SYNTHETIC`, `B_EXPERIMENTAL`, `C_MULTI_CONTEXT` or `UNVERIFIED`. A single real dataset is not broad generalization.
7. When a completed run is archived to results-only, verify that essential scientific outputs, warnings, method versions and input provenance still open independently of deleted scratch; disclose reduced rerun reproducibility. Use `scientific-data-lifecycle` for safety checks.
8. Produce evidence-linked `PASS`, `PASS_WITH_LIMITS`, `FAIL` or `NOT_TESTED` per scientific acceptance gate, with corrective actions.

## Important distinctions

Reference recovery is not genome closure; genome bin marker completeness is an estimate; matched calls are not sensitivity without known true positives/negatives; 16S abundance is not absolute cell abundance; predicted cell type is not experimentally verified identity. Preserve genuine disagreement and unexpected results.

## Output

A reproducible scientific evaluation with source citations, exact files/metrics, validation level, limitations and a concise methodological remediation list. Do not assert a tool was run if only its GUI was rendered.
