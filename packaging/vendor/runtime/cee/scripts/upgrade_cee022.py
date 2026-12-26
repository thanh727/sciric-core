"""Install CEE v0.2.2 with the established upgrade and rollback journal."""

from scripts import upgrade_cee020, upgrade_cee021


BASELINE='b71360d1df7450227b01f12bb29dacba39376d0f'
SCHEMA='cee.022.preflight.v1'
GATES={'exact_archive','offline_regressions','isolated_migration','foreground_topic_contract','no_mass_discovery'}
PARAMS=upgrade_cee021.PARAMS | {
    'version':'0.2.2',
    'previous_marker':b'<!-- CEE-LAST managed block v6 -->',
    'candidate_marker':b'<!-- CEE-LAST managed block v7 -->',
    'tracked':upgrade_cee021.PARAMS['tracked']+('semantic_topics','semantic_runs','semantic_windows',
                    'semantic_findings','semantic_target_checkpoints','semantic_boundaries','semantic_foreground'),
}


if __name__ == '__main__':
    upgrade_cee020.main(params=PARAMS,prior_version='0.2.1',baseline=BASELINE,gates=GATES,schema=SCHEMA)
