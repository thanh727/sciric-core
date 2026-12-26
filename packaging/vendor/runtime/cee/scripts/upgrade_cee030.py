"""Install CEE v0.3.0 through the existing migration and rollback journal."""

from scripts import upgrade_cee020, upgrade_cee022

BASELINE = '8d967051feb86fd37e4851e0bed8b5332b68fd12'
SCHEMA = 'cee.030.preflight.v1'
GATES = {'exact_archive','offline_regressions','builder_functional','independent_review',
         'isolated_migration','isolated_native_builders','first_release_recovery'}
PARAMS = upgrade_cee022.PARAMS | {
    'version':'0.3.0',
    'previous_marker':b'<!-- CEE-LAST managed block v7 -->',
    'candidate_marker':b'<!-- CEE-LAST managed block v8 -->',
    'tracked':upgrade_cee022.PARAMS['tracked']+('builder_runs',),
}

if __name__ == '__main__':
    upgrade_cee020.main(params=PARAMS,prior_version='0.2.2',baseline=BASELINE,gates=GATES,schema=SCHEMA)
