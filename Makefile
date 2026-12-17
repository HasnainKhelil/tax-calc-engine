check:
	python validate.py
	ruff check
	ruff format --check
	mypy --strict tax_calc_engine tests validate.py
	pytest --cov=tax_calc_engine --cov-branch

build: check
	python -m build
