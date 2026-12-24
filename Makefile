.PHONY: test seed links serve preflight live verify-evidence record verify-recording replay package

test:
	python3 -m unittest discover -s tests -v
seed:
	python3 -m lost_property.seed
links:
	python3 -m lost_property.seed --links-only
serve:
	python3 -m lost_property.server
preflight:
	python3 -m scripts.preflight
live:
	LP_RUNNER=live python3 -m scripts.run_live
verify-evidence:
	python3 -m scripts.verify_evidence
record:
	LP_RUNNER=live python3 -m scripts.run_live --record
verify-recording:
	python3 -c "from scripts.verify_evidence import verify; print(verify('docs/live-capture'))"
replay:
	python3 -m scripts.replay
package: test
	python3 -m scripts.package
