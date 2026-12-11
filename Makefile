# ZenP2P harness. Fill in the targets marked TODO. Keep the others as they are: our grading calls them.
# Settings come from the environment (see .env.example).

.PHONY: setup migrate erp erp-reset run replay eval test

INVOICES ?= data/invoices/dev
OUT ?= out/decisions.jsonl

setup:      ## create a virtual environment and install everything
	python -m venv .venv
	.venv/bin/pip install --upgrade pip
	.venv/bin/pip install -r requirements-tools.txt -r requirements.txt

migrate:    ## create trace tables on the database
	python -c "from harness.tracing import migrate; migrate()"

erp:        ## start the mock ERP on port 8100 (CHAOS=0.1 make erp for chaos mode)
	python -m mock_erp

erp-reset:  ## clear actions and the call log in the running ERP, reload the seed data
	curl -s -X POST http://127.0.0.1:8100/_admin/reset && echo

run:        ## process every invoice in $(INVOICES) and write one decision line each to $(OUT)
	python -m harness.runner $(INVOICES) $(OUT)

replay:     ## replay $(INVOICE) from run $(RUN): print the decision line, then {"model_calls": n, "erp_calls": n}
	RUN=$(RUN) INVOICE=$(INVOICE) python -m harness.replay

eval:       ## run the dev invoices and score them
	$(MAKE) run INVOICES=data/invoices/dev OUT=out/dev.jsonl
	python eval/score.py --decisions out/dev.jsonl --labels data/labels/dev.csv --erp-url $${ERP_URL:-http://127.0.0.1:8100}

test:       ## run unit and integration tests (no API key needed)
	python -m pytest tests/unit -v
