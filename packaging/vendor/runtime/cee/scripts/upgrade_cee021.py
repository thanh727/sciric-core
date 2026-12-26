"""Install the verified CEE v0.2.1 release using the existing CEE upgrade journal."""

from scripts import upgrade_cee020


BASELINE = '5f2c155cb865c5fa8f3367987f76ce54d1053f28'
SCHEMA = 'cee.021.preflight.v1'
GATES = {'exact_archive','offline_regressions','isolated_migration','native_discovery_and_scope',
         'component_prerelease_and_native_runners'}
PARAMS = upgrade_cee020.PARAMS | {
    'version':'0.2.1',
    'previous_marker':b'<!-- CEE-LAST managed block v5 -->',
    'candidate_marker':b'<!-- CEE-LAST managed block v6 -->',
    'tracked':upgrade_cee020.PARAMS['tracked']+('native_topic_sources','native_topic_jobs',
        'native_topic_finalizations','evolution_test_profiles','evolution_source_indexes'),
}


if __name__ == '__main__':
    upgrade_cee020.main(params=PARAMS,prior_version='0.2.0',baseline=BASELINE,gates=GATES,schema=SCHEMA)
