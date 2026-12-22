# Contributing to proactive-layer

Thanks for your interest in contributing!

## Local Setup

```bash
git clone https://github.com/appbuilder2k/proactive-agent.git
cd proactive-agent
python -m venv .venv
source .venv/bin/activate  # On Windows: .\.venv\Scripts\activate
pip install -e ".[dev]"
pytest -v
```

## Guidelines

- Keep core runtime dependencies at **zero** (Python 3.10+ stdlib only).
- Add unit tests in `tests/` for any new rule, store, policy, or adapter.
- Run `pytest -v` before opening a pull request.
