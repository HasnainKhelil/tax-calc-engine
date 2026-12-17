# Add a jurisdiction

1. Branch from main. Install with `python -m pip install -e ".[dev]"`.
2. Copy a domestic pack under tax_calc_engine/packs or a treaty under tax_calc_engine/treaties. Give each revision a unique version, inclusive period and enactment date. Keep effective periods contiguous. Preserve superseded revisions.
3. Cite the statutory provision and official source URL. Record the review date, input conventions and exceptions. Start with illustrative status and follow DISCLAIMER.md.
4. Quote decimals and dates. Use only declared operators. Include a domestic base for each kind and document exception precedence.
5. Add independent golden calculations including each threshold, missing evidence, date transitions and currency mismatch. Test receipt replay.
6. Run python validate.py, pytest, ruff check, ruff format --check and mypy --strict tax_calc_engine tests validate.py. Regenerate schemas with python validate.py --write only when changing the model.
7. Open a PR with evidence, remaining limitations and example outputs. Never contribute real taxpayer records.
