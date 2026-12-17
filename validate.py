"""Run from the repository root after installing the dev extra."""

import json
import sys
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

from tax_calc_engine.rules import PACKS, Pack, catalogue

schema = Pack.model_json_schema()
target = Path("schemas/pack.json")
if sys.argv[1:] == ["--write"]:
    target.write_text(json.dumps(schema, indent=2, sort_keys=True) + "\n", encoding="utf-8")
if json.loads(target.read_bytes()) != schema:
    raise SystemExit("Schema drift. Run python validate.py --write and review the diff.")
Draft202012Validator.check_schema(schema)
validator = Draft202012Validator(schema)
for pack, sha in catalogue():
    print(pack.version, pack.effective_from, pack.effective_to, sha)
for file in PACKS.rglob("*.yaml"):
    validator.validate(yaml.safe_load(file.read_bytes()))
