.PHONY: help install test run web parity publish demo check

help:
	@echo "install   install backend dependencies"
	@echo "test      run the pytest suite (174 tests)"
	@echo "check     lint + tests"
	@echo "run       start the API + dashboard on :8000"
	@echo "parity    verify the browser mirror against the Python engine"
	@echo "publish   copy web/ to docs/ for GitHub Pages"
	@echo "demo      render the 60s walkthrough video (needs ffmpeg)"

install:
	cd backend && python3 -m pip install -r requirements.txt

check:
	python3 -m ruff check backend scripts
	cd backend && python3 -m pytest

test:
	cd backend && python3 -m pytest

run:
	cd backend && uvicorn app.main:app --reload --port 8000

parity:
	python3 scripts/export_web_data.py
	python3 scripts/check_web_parity.py

publish:
	python3 scripts/publish_web.py

demo:
	python3 scripts/make_demo_video.py
