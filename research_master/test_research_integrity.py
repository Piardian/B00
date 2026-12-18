import csv
import json
import os


def test_required_research_files_exist():
    required = [
        'BINANCE_RAW_MANIFEST.csv',
        'BINANCE_RECONCILIATION.csv',
        'CANONICAL_TRADE_LEDGER.csv',
        'HISTORICAL_20R_RECONSTRUCTION.csv',
        'HISTORICAL_PNL_ATTRIBUTION.csv',
        'DATA_GAPS_REGISTER.csv',
        'SIGNAL_PIPELINE_MAP.md',
        'TELEMETRY_SCHEMA.md',
        'TELEMETRY_EVENTS.jsonl',
        'TELEMETRY_COMPLETENESS.csv',
        'FEATURE_PROVENANCE_AUDIT.csv',
        'COLLECTOR_HEALTH.json',
        'FROZEN_POLICY_REGISTRY.json',
        'VARIATION_HYPOTHESIS_REGISTER.csv',
        'SHADOW_CANDIDATES.csv',
        'POLICY_COMPARISON.csv',
        'COUNTERFACTUAL_VETO_ANALYSIS.csv',
        'SHADOW_TRADE_LEDGER.csv',
        'EXECUTION_COST_STRESS.csv',
        'WALK_FORWARD_RESULTS.csv',
        'OOS_VALIDATION.csv',
        'MULTIPLE_TESTING_RESULTS.csv',
    ]
    for fn in required:
        assert os.path.exists(os.path.join('research_master', fn)), f"Missing {fn}"


def test_p0_p8_same_candidate_stream():
    with open('research_master/POLICY_COMPARISON.csv', 'r', encoding='utf-8') as f:
        rows = [r for r in csv.DictReader(f) if r['dataset'] == 'FORWARD_SHADOW_48']
    assert len(rows) == 9
    totals = {int(r['candidates_total']) for r in rows}
    assert totals == {48}


def test_cost_stress_monotonic():
    with open('research_master/EXECUTION_COST_STRESS.csv', 'r', encoding='utf-8') as f:
        rows = list(csv.DictReader(f))
    nets = [float(r['net_r']) for r in rows]
    assert nets == sorted(nets, reverse=True)
