"""Install the exact CEE Open Beta using the existing scoped upgrade journal."""

from scripts import upgrade_cee020, upgrade_cee032

BASELINE = "25e1c7bb77d1f7f0ffaeb2d00e57f48b4dc95ce3"
SCHEMA = "cee.033.preflight.v1"
PARAMS = upgrade_cee032.PARAMS | {
    "version": "0.3.3",
    "previous_marker": b"<!-- CEE-LAST managed block v10 -->",
    "candidate_marker": b"<!-- CEE-LAST managed block v11 -->",
}
GATES = {
    "exact_archive", "offline_regressions", "isolated_migration",
    "paired_cro_native_loopback", "preserve_scoped_hooks", "verified_default_cro_host",
}

if __name__ == "__main__":
    upgrade_cee020.main(params=PARAMS, prior_version="0.3.2", baseline=BASELINE,
                        gates=GATES, schema=SCHEMA)
