"""Run from the repository root after installing the dev extra."""

import json
import sys
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator
from pydantic import BaseModel

from tax_calc_engine.returns import TREATIES, Treaty
from tax_calc_engine.rules import PACKS, Pack, catalogue

formats: list[tuple[type[BaseModel], Path, str]] = [
    (Pack, PACKS, "pack"),
    (Treaty, TREATIES, "treaty"),
]
for model, folder, filename in formats:
    schema = model.model_json_schema()
    target = Path(f"schemas/{filename}.json")
    if sys.argv[1:] == ["--write"]:
        target.write_text(json.dumps(schema, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if json.loads(target.read_bytes()) != schema:
        raise SystemExit("Schema drift. Run python validate.py --write and review the diff.")
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)
    for file in folder.rglob("*.yaml"):
        model.model_validate_json(json.dumps(yaml.safe_load(file.read_bytes())))
        validator.validate(yaml.safe_load(file.read_bytes()))
for pack, sha in catalogue():
    print(pack.version, pack.effective_from, pack.effective_to, sha)
