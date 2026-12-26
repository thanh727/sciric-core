"""Install the integrated CEE release using the existing upgrade journal."""

from scripts import upgrade_cee020, upgrade_cee030

BASELINE = '4179918885ed966a23afa3b66a21264c50ffe693'
SCHEMA = 'cee.031.preflight.v1'
GATES = {'exact_archive','offline_regressions','isolated_migration','paired_cro_native_loopback','preserve_scoped_hooks'}
PARAMS = upgrade_cee030.PARAMS | {'version':'0.3.1','previous_marker':b'<!-- CEE-LAST managed block v8 -->',
                                  'candidate_marker':b'<!-- CEE-LAST managed block v9 -->'}

if __name__ == '__main__':
    upgrade_cee020.main(params=PARAMS,prior_version='0.3.0',baseline=BASELINE,gates=GATES,schema=SCHEMA)
