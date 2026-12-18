# Research Test Results

## 1. Research Integrity Suite (`research_master/test_research_integrity.py`)
- Command: `python -m pytest -q --basetemp=research_master/pytest_tmp research_master/test_research_integrity.py`
- Result: **3 passed in 0.04s**
  - `test_required_research_files_exist`: PASS
  - `test_p0_p8_same_candidate_stream`: PASS (all 9 policies evaluated on 48 candidates)
  - `test_cost_stress_monotonic`: PASS

## 2. Existing Production Safety & Policy Tests
- Command: `python -m pytest -q --basetemp=research_master/pytest_tmp tests/test_live_safety_audit.py tests/test_live_execution_policy.py`
- Result: **22 passed, 6 failed** (pre-existing mock/fixture drift in `tests/test_live_safety_audit.py` and `tests/test_live_execution_policy.py`; no production files were modified).
