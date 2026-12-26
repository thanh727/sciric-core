"""Install the CEE host compatibility release through the existing upgrade journal."""

from scripts import upgrade_cee020, upgrade_cee031

BASELINE = 'f5b088c3db9812dd9c80acbc9331fd6dd47a05be'
SCHEMA = 'cee.032.preflight.v1'
GATES = upgrade_cee031.GATES | {'verified_default_cro_host'}
PARAMS = upgrade_cee031.PARAMS | {'version':'0.3.2','previous_marker':b'<!-- CEE-LAST managed block v9 -->',
                                  'candidate_marker':b'<!-- CEE-LAST managed block v10 -->'}

if __name__ == '__main__':
    upgrade_cee020.main(params=PARAMS,prior_version='0.3.1',baseline=BASELINE,gates=GATES,schema=SCHEMA)
