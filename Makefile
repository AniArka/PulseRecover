.PHONY: test eval-dev eval-heldout eval-investigator run-api run-frontend docker-up

test:
	.\.venv\Scripts\python.exe -m pytest -v

eval-dev:
	.\.venv\Scripts\python.exe -m evaluation.run_phase4_dev

eval-heldout:
	.\.venv\Scripts\python.exe -m evaluation.run_phase5_heldout

eval-investigator:
	.\.venv\Scripts\python.exe -m evaluation.investigator_benchmark

run-api:
	.\.venv\Scripts\python.exe -m uvicorn backend.app.main:app --reload --port 8000

run-frontend:
	cd frontend && npm.cmd run dev

docker-up:
	docker compose up --build
