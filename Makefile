PYTHON ?= python3

.PHONY: compile test package clean

compile:
	$(PYTHON) -m compileall -q src scripts tests

test:
	PYTHON=$(PYTHON) ./scripts/run_regression.sh

package:
	$(PYTHON) -m build

clean:
	rm -rf build dist *.egg-info
