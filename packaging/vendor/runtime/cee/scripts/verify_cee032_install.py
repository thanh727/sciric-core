"""Exercise exact CEE v0.3.2 native installation, rollback and failure recovery."""

import argparse
import json
from pathlib import Path

from scripts.upgrade_cee032 import BASELINE, PARAMS, SCHEMA
from scripts.verify_cee004_install import exercise

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('prior',type=Path)
    parser.add_argument('candidate',type=Path)
    parser.add_argument('archive',type=Path)
    args = parser.parse_args()
    paths = [p.resolve(strict=True) for p in (args.prior,args.candidate,args.archive)]
    print(json.dumps({'isolated':[exercise(*paths,inject,options=PARAMS,baseline=BASELINE,prior_version='0.3.1',
                        schema=SCHEMA,gates={'isolated_exact_archive'}) for inject in (False,True)],
                      'external_model_calls':0},indent=2))
