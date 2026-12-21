"""Unit tests for the BigLawBench verifier (blb-core rubric scorer + blb-spa 29-field scorer)."""
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / "src" / "biglawbench"
TESTS_DIR = ROOT / "task-template" / "tests"

judge_spec = importlib.util.spec_from_file_location("judge", TESTS_DIR / "judge.py")
judge = importlib.util.module_from_spec(judge_spec)
sys.modules["judge"] = judge
judge_spec.loader.exec_module(judge)

adapter_spec = importlib.util.spec_from_file_location("blb_adapter", ROOT / "adapter.py")
blb_adapter = importlib.util.module_from_spec(adapter_spec)
sys.modules["blb_adapter"] = blb_adapter
adapter_spec.loader.exec_module(blb_adapter)

RUBRIC = """Affirmative Points:

1. Structure:
        a. Does the response give background? (1 point)
2. Substance:
        a. Does the response state X? (2 points)
        b. Does the response state Y? (1 point)

Negative Points:

1. -1 point for every hallucination
2. -0.5 points for every statement of accurate but extraneous or irrelevant information
"""


def _sample_spa_gt() -> dict:
    return {
        "effective_date": "2021-03-08",
        "purchaser": {"name": "HealthEquity, Inc.", "entity_type": "corporation", "jurisdiction": "Delaware"},
        "seller": {"name": "Seller Corp.", "entity_type": "corporation", "jurisdiction": "Delaware"},
        "company": {"name": "Target Co.", "entity_type": "corporation", "jurisdiction": "Washington"},
        "price": {
            "base_purchase_price": "$50,000,000.00",
            "price_per_share": "N/A",
            "number_of_shares": "13,316,799",
        },
        "closing_deliverables": ["Share Certificates", "FIRPTA Certificate"],
        "purchase_price_adjustments": "Final Consideration Adjustment\nEarn-Out",
        "capitalization": {
            "shares_outstanding": "13,316,799",
            "pro_forma_percentage": "100%",
        },
        "transaction_agreements": ["Escrow Agreement"],
        "indemnification": {
            "by_buyer": {"survival": "12 months", "liability_cap": "$250,000", "basket": "$250,000"},
            "by_seller": {"survival": "12 months", "liability_cap": "$50,000,000", "basket": "$250,000"},
        },
        "conditions_to_sellers_obligations": ["HSR waiting period expired"],
        "conditions_to_buyers_obligations": ["HSR waiting period expired", "No Company MAE"],
        "governing_law": "Delaware",
        "dispute_resolution_jurisdiction": "Court of Chancery of the State of Delaware",
        "termination_rights": {"by_buyer": "Mutual written consent", "by_seller": "N/A"},
        "effect_of_termination": ["Agreement becomes void except survival provisions"],
        "transfer_taxes": "Transfer Taxes split equally between Buyer and Seller",
        "fees_and_expenses": "Each party pays their own expenses",
        "notices": {"to_buyer": "HealthEquity, Inc., Draper, UT", "to_seller_or_company": "Seller Corp., Seattle, WA"},
    }


def test_parse():
    pos, neg = judge.parse_rubric(RUBRIC)
    assert [p["points"] for p in pos] == [1, 2, 1]
    assert [n["penalty"] for n in neg] == [1, 0.5]


def test_scores():
    pos, neg = judge.parse_rubric(RUBRIC)
    allv = {"criteria": {"p1": True, "p2": True, "p3": True}, "negatives": {"n1": 0, "n2": 0}}
    assert judge.compute_score(pos, neg, allv) == 1.0
    part = {"criteria": {"p1": True, "p2": False, "p3": True}, "negatives": {"n1": 1, "n2": 1}}
    assert judge.compute_score(pos, neg, part) == 0.125


def test_partial_and_clamp():
    pos, neg = judge.parse_rubric(RUBRIC)
    v = {"criteria": {"p1": True, "p2": True, "p3": False}, "negatives": {"n1": 1, "n2": 0}}
    assert judge.compute_score(pos, neg, v) == (3 - 1) / 4
    v = {"criteria": {}, "negatives": {"n1": 5}}
    assert judge.compute_score(pos, neg, v) == 0.0


def test_core_main_mocked(tmp_path, monkeypatch):
    rubric_p = tmp_path / "rubric.md"
    answer_p = tmp_path / "answer.md"
    out_p = tmp_path / "reward.txt"
    rubric_p.write_text(RUBRIC)
    answer_p.write_text("Background. X and Y.")
    monkeypatch.setattr(
        sys, "argv",
        ["judge.py", "--mode", "core", "--rubric", str(rubric_p), "--answer", str(answer_p), "--out", str(out_p)],
    )
    rc = judge.main(judge=lambda _p: {"criteria": {"p1": True, "p2": True, "p3": True}, "negatives": {"n1": 0, "n2": 0}})
    assert rc == 0
    assert float(out_p.read_text().strip()) == 1.0


def test_spa_field_count():
    assert len(judge.SPA_FIELDS) == 29


def test_spa_exact_and_normalized_no_judge():
    gt = _sample_spa_gt()
    pred = json.loads(json.dumps(gt))
    pred["effective_date"] = "03/08/2021"
    pred["purchaser"] = {"name": "HealthEquity Inc", "entity_type": "Corporation", "jurisdiction": "delaware."}
    pred["price"]["base_purchase_price"] = "$50000000"
    pred["price"]["price_per_share"] = ""
    pred["closing_deliverables"] = ["- FIRPTA Certificate", "Share Certificates"]
    pred["termination_rights"]["by_seller"] = "None"

    def fail_if_called(_prompt):
        raise AssertionError("Judge should not be called when all 29 fields match deterministically")

    score, results = judge.score_spa(gt, pred, judge=fail_if_called)
    assert score == 1.0
    assert all(results.values())


def _find_generated_spa_gts() -> list[tuple[str, dict]]:
    for ds_root in (
        Path(__file__).resolve().parents[4] / "datasets" / "biglawbench",
        Path(__file__).resolve().parents[3] / "datasets" / "biglawbench",
    ):
        if ds_root.is_dir():
            paths = sorted(ds_root.glob("blb-spa-*/tests/ground_truth.json"))
            if paths:
                return [(p.parents[1].name, json.loads(p.read_text(encoding="utf-8"))) for p in paths]
    return []


def _format_party_positive_variant(party: dict, idx: int) -> dict:
    na_variants = ["", "none", "N/A", None]
    out = {}
    for j, attr in enumerate(judge.PARTY_ATTRS):
        val = party.get(attr)
        if judge._is_na(val):
            out[attr] = na_variants[(idx + j) % len(na_variants)]
        elif attr == "name":
            # Intra-attribute punctuation/case normalization only (preserves token boundaries and order)
            out[attr] = re.sub(r"\.(?=\s|$)", "", val.replace(", ", " ")).upper()
        elif attr == "entity_type":
            out[attr] = f"  {val.upper()}.  "
        else:
            out[attr] = f"{val.lower()}."
    return out


def test_spa_party_positive_formatting_controls():
    assert not hasattr(judge, "_party_tokens")

    def fail_if_called(_prompt):
        raise AssertionError("Judge should not be called on valid intra-attribute formatting variants")

    gt = _sample_spa_gt()
    gt["seller"] = {"name": "Pfizer, Inc.", "entity_type": "corporation", "jurisdiction": "Delaware"}
    gt["company"] = {"name": "Stockholders on Schedule A", "entity_type": "N/A", "jurisdiction": "N/A"}

    pred = json.loads(json.dumps(gt))
    pred["purchaser"] = {"name": "HealthEquity Inc", "entity_type": "Corporation", "jurisdiction": "delaware."}
    pred["seller"] = {"name": "Pfizer Inc.", "entity_type": "CORPORATION", "jurisdiction": "Delaware"}
    pred["company"] = {"name": "stockholders on schedule a.", "entity_type": "", "jurisdiction": None}

    score, results = judge.score_spa(gt, pred, judge=fail_if_called)
    assert score == 1.0
    assert all(results.values())

    # Additional punctuation/order checks
    assert judge._fields_match_deterministic(
        "purchaser",
        {"name": "AT&T Inc.", "entity_type": "corporation", "jurisdiction": "Delaware"},
        {"name": "AT&T, Inc.", "entity_type": "Corporation", "jurisdiction": "DELAWARE"},
    )
    assert judge._fields_match_deterministic(
        "company",
        {"name": "Fort Effect Corp. d/b/a Luum", "entity_type": "Corporation", "jurisdiction": "Washington"},
        {"name": "Fort Effect Corp d/b/a Luum", "entity_type": "corporation", "jurisdiction": "washington."},
    )
    assert not judge._fields_match_deterministic(
        "seller",
        {"name": "Pfizer, Inc.", "entity_type": "corporation", "jurisdiction": "Delaware"},
        {"name": "Inc. Pfizer", "entity_type": "corporation", "jurisdiction": "Delaware"},
    )

    # All 10 generated SPA tasks (when present in workspace)
    generated = _find_generated_spa_gts()
    for idx, (tid, task_gt) in enumerate(generated):
        task_pred = json.loads(json.dumps(task_gt))
        for field_idx, pf in enumerate(("purchaser", "seller", "company")):
            task_pred[pf] = _format_party_positive_variant(task_gt[pf], idx + field_idx)
        task_score, task_results = judge.score_spa(task_gt, task_pred, judge=fail_if_called)
        assert task_score == 1.0, tid
        assert all(task_results.values()), tid


def test_spa_party_cross_field_swap_deterministic_false():
    def fail_if_called(_prompt):
        raise AssertionError("Judge should not be called for deterministic cross-field party swaps")

    gt = _sample_spa_gt()
    # Include an N/A jurisdiction + entity_type party (mirrors blb-spa-008/010)
    gt["seller"] = {"name": "Pfizer, Inc.", "entity_type": "corporation", "jurisdiction": "Delaware"}
    gt["company"] = {"name": "Stockholders on Schedule A", "entity_type": "N/A", "jurisdiction": "N/A"}

    # 1) name <-> jurisdiction on all 3 parties (including N/A jurisdiction)
    pred_nj = json.loads(json.dumps(gt))
    for pf in ("purchaser", "seller", "company"):
        p = pred_nj[pf]
        p["name"], p["jurisdiction"] = p["jurisdiction"], p["name"]
    score, results = judge.score_spa(gt, pred_nj, judge=fail_if_called)
    assert abs(score - (26 / 29)) < 1e-9
    assert results["purchaser"] is False
    assert results["seller"] is False
    assert results["company"] is False

    # 2) name <-> entity_type on all 3 parties
    pred_ne = json.loads(json.dumps(gt))
    for pf in ("purchaser", "seller", "company"):
        p = pred_ne[pf]
        p["name"], p["entity_type"] = p["entity_type"], p["name"]
    score, results = judge.score_spa(gt, pred_ne, judge=fail_if_called)
    assert abs(score - (26 / 29)) < 1e-9
    assert not results["purchaser"] and not results["seller"] and not results["company"]

    # 3) entity_type <-> jurisdiction: distinct attrs fail deterministically; N/A <-> N/A is a no-op match
    pred_ej = json.loads(json.dumps(gt))
    for pf in ("purchaser", "seller", "company"):
        p = pred_ej[pf]
        p["entity_type"], p["jurisdiction"] = p["jurisdiction"], p["entity_type"]
    score, results = judge.score_spa(gt, pred_ej, judge=fail_if_called)
    assert abs(score - (27 / 29)) < 1e-9
    assert results["purchaser"] is False
    assert results["seller"] is False
    assert results["company"] is True

    # 4) Left and right 3-cycle rotations
    for direction in ("left", "right"):
        pred_rot = json.loads(json.dumps(gt))
        for pf in ("purchaser", "seller", "company"):
            p = gt[pf]
            if direction == "left":
                pred_rot[pf] = {
                    "name": p["entity_type"],
                    "entity_type": p["jurisdiction"],
                    "jurisdiction": p["name"],
                }
            else:
                pred_rot[pf] = {
                    "name": p["jurisdiction"],
                    "entity_type": p["name"],
                    "jurisdiction": p["entity_type"],
                }
        score, results = judge.score_spa(gt, pred_rot, judge=fail_if_called)
        assert abs(score - (26 / 29)) < 1e-9, direction
        assert not results["purchaser"] and not results["seller"] and not results["company"]

    # 5) Swap + intra-attribute formatting drift
    pred_drift = json.loads(json.dumps(gt))
    pred_drift["seller"] = {"name": "delaware", "entity_type": "Corporation", "jurisdiction": "Pfizer Inc"}
    score, results = judge.score_spa(gt, pred_drift, judge=fail_if_called)
    assert abs(score - (28 / 29)) < 1e-9
    assert results["seller"] is False

    # 6) All 10 generated SPA tasks (when present in workspace)
    generated = _find_generated_spa_gts()
    for tid, task_gt in generated:
        # name <-> jurisdiction across all 10 SPA tasks -> 26/29 each, zero judge calls
        swapped = json.loads(json.dumps(task_gt))
        for pf in ("purchaser", "seller", "company"):
            swapped[pf]["name"], swapped[pf]["jurisdiction"] = (
                swapped[pf]["jurisdiction"],
                swapped[pf]["name"],
            )
        task_score, task_results = judge.score_spa(task_gt, swapped, judge=fail_if_called)
        assert abs(task_score - (26 / 29)) < 1e-9, tid
        assert task_results["purchaser"] is False, tid
        assert task_results["seller"] is False, tid
        assert task_results["company"] is False, tid

        # entity_type <-> jurisdiction on distinct attrs
        swapped_ej = json.loads(json.dumps(task_gt))
        expected_false = 0
        for pf in ("purchaser", "seller", "company"):
            swapped_ej[pf]["entity_type"], swapped_ej[pf]["jurisdiction"] = (
                swapped_ej[pf]["jurisdiction"],
                swapped_ej[pf]["entity_type"],
            )
            if judge._party_attr_norm(task_gt[pf]["entity_type"]) != judge._party_attr_norm(
                task_gt[pf]["jurisdiction"]
            ):
                expected_false += 1
        ej_score, _ = judge.score_spa(task_gt, swapped_ej, judge=fail_if_called)
        assert abs(ej_score - ((29 - expected_false) / 29)) < 1e-9, tid


def test_spa_party_non_swap_judge_fallback_and_prompt_guardrail():
    # Case A: Redundant jurisdiction in entity_type routes to judge (neither det_true nor swap)
    gt = _sample_spa_gt()
    pred = json.loads(json.dumps(gt))
    pred["purchaser"] = {
        "name": "HealthEquity, Inc.",
        "entity_type": "Delaware corporation",
        "jurisdiction": "Delaware",
    }
    assert not judge._fields_match_deterministic("purchaser", gt["purchaser"], pred["purchaser"])
    assert not judge._is_party_cross_field_swap(gt["purchaser"], pred["purchaser"])
    calls = []

    def judge_true(prompt):
        calls.append(prompt)
        return {"fields": {"purchaser": True}}

    score, results = judge.score_spa(gt, pred, judge=judge_true)
    assert len(calls) == 1
    assert score == 1.0 and results["purchaser"] is True

    # Case B: Company name containing jurisdiction truncated to jurisdiction while jurisdiction is intact
    gt_del = _sample_spa_gt()
    gt_del["company"] = {"name": "Delaware Corp.", "entity_type": "corporation", "jurisdiction": "Delaware"}
    pred_del = json.loads(json.dumps(gt_del))
    pred_del["company"] = {"name": "Delaware", "entity_type": "corporation", "jurisdiction": "Delaware"}
    assert not judge._fields_match_deterministic("company", gt_del["company"], pred_del["company"])
    assert not judge._is_party_cross_field_swap(gt_del["company"], pred_del["company"])
    del_calls = []
    score, results = judge.score_spa(
        gt_del,
        pred_del,
        judge=lambda p: (del_calls.append(p), {"fields": {"company": False}})[1],
    )
    assert len(del_calls) == 1
    assert results["company"] is False

    # Case C: Flat string prediction vs dict party routes to judge (no deterministic pass)
    pred_flat = json.loads(json.dumps(gt))
    pred_flat["purchaser"] = "HealthEquity, Inc. Delaware corporation"
    assert not judge._fields_match_deterministic("purchaser", gt["purchaser"], pred_flat["purchaser"])
    assert not judge._is_party_cross_field_swap(gt["purchaser"], pred_flat["purchaser"])
    flat_calls = []
    score, results = judge.score_spa(
        gt,
        pred_flat,
        judge=lambda p: (flat_calls.append(p), {"fields": {"purchaser": False}})[1],
    )
    assert len(flat_calls) == 1
    assert results["purchaser"] is False

    # Case D: Punctuation-only "???" vs "N/A" must NOT match N/A deterministically
    gt_na = _sample_spa_gt()
    gt_na["seller"] = {"name": "Seller Corp.", "entity_type": "N/A", "jurisdiction": "N/A"}
    pred_q = json.loads(json.dumps(gt_na))
    pred_q["seller"] = {"name": "Seller Corp.", "entity_type": "???", "jurisdiction": "N/A"}
    assert not judge._fields_match_deterministic("seller", gt_na["seller"], pred_q["seller"])
    assert not judge._is_party_cross_field_swap(gt_na["seller"], pred_q["seller"])
    q_calls = []
    score, results = judge.score_spa(
        gt_na,
        pred_q,
        judge=lambda p: (q_calls.append(p), {"fields": {"seller": False}})[1],
    )
    assert len(q_calls) == 1
    assert results["seller"] is False

    # Case E: Non-string attribute value type guard (never coerced to string)
    assert judge._party_attr_norm(["HealthEquity, Inc."]) is None
    assert not judge._party_attrs_match(
        {"name": "HealthEquity, Inc.", "entity_type": "corporation", "jurisdiction": "Delaware"},
        {"name": ["HealthEquity, Inc."], "entity_type": "corporation", "jurisdiction": "Delaware"},
    )

    # Case F: Paraphrased swap routes to judge AND prompt contains explicit attribute-boundary instruction
    pred_para = json.loads(json.dumps(gt))
    pred_para["purchaser"] = {
        "name": "State of Delaware",
        "entity_type": "corporation",
        "jurisdiction": "HealthEquity Incorporated",
    }
    assert not judge._fields_match_deterministic("purchaser", gt["purchaser"], pred_para["purchaser"])
    assert not judge._is_party_cross_field_swap(gt["purchaser"], pred_para["purchaser"])
    para_calls = []
    score, results = judge.score_spa(
        gt,
        pred_para,
        judge=lambda p: (para_calls.append(p), {"fields": {"purchaser": False}})[1],
    )
    assert len(para_calls) == 1
    assert results["purchaser"] is False
    expected_sentence = (
        "For structured party objects (purchaser, seller, company), enforce attribute boundaries: "
        "name, entity_type, and jurisdiction must each hold the right attribute; mark false if "
        "values are swapped across attributes, placed in the wrong attribute, or not structured into those fields."
    )
    assert expected_sentence in para_calls[0]


def test_spa_llm_fallback_and_partial_score():
    gt = _sample_spa_gt()
    pred = json.loads(json.dumps(gt))
    pred["transfer_taxes"] = "Buyer and Seller share all transfer taxes 50/50."
    pred["fees_and_expenses"] = "Buyer pays all seller transaction costs."
    pred["governing_law"] = ""  # missing/empty when GT has "Delaware" -> deterministic False

    calls = []

    def mock_judge(prompt):
        calls.append(prompt)
        return {
            "fields": {
                "transfer_taxes": True,
                "fees_and_expenses": False,
            }
        }

    score, results = judge.score_spa(gt, pred, judge=mock_judge)
    assert len(calls) == 1
    assert results["transfer_taxes"] is True
    assert results["fees_and_expenses"] is False
    assert results["governing_law"] is False
    assert abs(score - (27 / 29)) < 1e-9


def test_spa_main_invalid_or_missing_json(tmp_path, monkeypatch):
    gt_p = tmp_path / "gt.json"
    ans_p = tmp_path / "answer.json"
    out_p = tmp_path / "reward.txt"
    gt_p.write_text(json.dumps(_sample_spa_gt()))

    # Missing answer
    monkeypatch.setattr(
        sys, "argv",
        ["judge.py", "--mode", "spa", "--ground-truth", str(gt_p), "--answer", str(ans_p), "--out", str(out_p)],
    )
    assert judge.main(judge=lambda _p: {}) == 0
    assert float(out_p.read_text().strip()) == 0.0

    # Invalid JSON
    ans_p.write_text("{not valid json")
    assert judge.main(judge=lambda _p: {}) == 0
    assert float(out_p.read_text().strip()) == 0.0


def test_spa_row_to_json_conversion():
    row = {
        "Documents": "Example.pdf",
        "Effective Date": "2021-03-08",
        "Purchaser (Name + entity type)": "Acme Corp. (Delaware corporation)",
        "Seller (name + entity)": "Stockholders identified on Schedule A (not in the pdf)",
        "Company (Name, jurisdiction and entity type)": "Target LLC (California limited liability company)",
        "Base Purchase Price": "$10,000,000",
        "Price Per Share": "N/A",
        "Number of Shares": "1000",
        "Closing Deliverables List": "Share Certificates\nFIRPTA Certificate",
        "Post-Closing Payments Adjustments": "Working capital adjustment",
        "Shares Outstanding": "1000",
        "Pro Forma Ownership Percentage": "100%",
        "List of Other Transaction Agreements": "Escrow Agreement",
        "Indemnification by Buyer Survival Period": "12 months",
        "Indemnification by Buyer Liability Cap": "$1M",
        "Indemnification by Buyer Basket": "$100K",
        "Indemnification by Seller or Company Survival Period": "12 months",
        "Indemnification by Seller or Company  Liability Cap": "$1M",
        "Indemnification by Seller or Company  Basket": "$100K",
        "Conditions Precedent to Closing Transaction": "Mutual:\nHSR expired\n\nBuyer:\nNo MAE\n\nSeller:\nBuyer cert",
        "Governing Law": "Delaware",
        "Dispute Resolution Jurisdiction": "Delaware courts",
        "Termination Rights by Buyer": "Mutual consent",
        "Termination Rights by Seller": "Mutual consent",
        "Effect of Termination": "Void except survival",
        "Transfer Taxes": "Split 50/50",
        "Fees and Expenses": "Each pays own",
        "Notices to Buyer": "Acme Corp.",
        "Notices to Seller/Company": "Target LLC",
    }
    parsed = blb_adapter.spa_row_to_json(row)
    assert parsed["purchaser"] == {"name": "Acme Corp.", "entity_type": "corporation", "jurisdiction": "Delaware"}
    assert parsed["seller"]["name"] == "Stockholders identified on Schedule A (not in the pdf)"
    assert parsed["seller"]["entity_type"] == "N/A"
    assert parsed["company"] == {"name": "Target LLC", "entity_type": "limited liability company", "jurisdiction": "California"}
    assert parsed["conditions_to_buyers_obligations"] == ["HSR expired", "No MAE"]
    assert parsed["conditions_to_sellers_obligations"] == ["HSR expired", "Buyer cert"]
    score, _ = judge.score_spa(parsed, parsed)
    assert score == 1.0


def test_all_generated_tasks_if_present():
    ds_root = Path(__file__).resolve().parents[4] / "datasets" / "biglawbench"
    if not ds_root.is_dir():
        return
    for f in ds_root.glob("blb-core-*/tests/rubric.md"):
        pos, neg = judge.parse_rubric(f.read_text())
        expected_neg = 3 if f.parents[1].name == "blb-core-019" else 2
        assert pos and len(neg) == expected_neg, f.parents[1].name
    for f in ds_root.glob("blb-spa-*/tests/ground_truth.json"):
        gt = json.loads(f.read_text())
        score, results = judge.score_spa(gt, gt)
        assert score == 1.0 and len(results) == 29


def test_spa_incomplete_or_invalid_verdicts_retry_and_fail(monkeypatch):
    monkeypatch.setattr(judge.time, "sleep", lambda _s: None)
    gt = _sample_spa_gt()
    pred = json.loads(json.dumps(gt))
    pred["transfer_taxes"] = "Buyer and Seller share all transfer taxes 50/50."
    pred["fees_and_expenses"] = "Buyer pays all seller transaction costs."

    invalid_verdicts = [
        [],
        None,
        "ok",
        42,
        {"fields": {}},
        {"fields": {"transfer_taxes": True}},  # missing fees_and_expenses
        {"fields": {"transfer_taxes": True, "fees_and_expenses": False, "extra_field": True}},
        {"fields": {"transfer_taxes": "true", "fees_and_expenses": False}},
        {"fields": {"transfer_taxes": 1, "fees_and_expenses": False}},
        {"fields": {"transfer_taxes": None, "fees_and_expenses": False}},
    ]
    for bad_verdict in invalid_verdicts:
        calls = 0

        def bad_judge(_prompt, _v=bad_verdict):
            nonlocal calls
            calls += 1
            return _v

        with pytest.raises(RuntimeError, match="judge unavailable"):
            judge.score_spa(gt, pred, judge=bad_judge)
        assert calls == 16

    # Retry recovery: attempt 1 returns empty fields, attempt 2 returns complete boolean dict
    attempts = 0

    def recovering_judge(_prompt):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return {"fields": {}}
        return {"fields": {"transfer_taxes": True, "fees_and_expenses": False}}

    score, results = judge.score_spa(gt, pred, judge=recovering_judge)
    assert attempts == 2
    assert results["transfer_taxes"] is True
    assert results["fees_and_expenses"] is False
    assert abs(score - (28 / 29)) < 1e-9


def test_spa_and_core_main_judge_failure_writes_no_reward(tmp_path, monkeypatch):
    monkeypatch.setattr(judge.time, "sleep", lambda _s: None)

    # SPA mode: empty fields and raised exception both exit 1 without writing reward.txt
    gt = _sample_spa_gt()
    pred = json.loads(json.dumps(gt))
    pred["transfer_taxes"] = "Split 50/50."
    gt_p = tmp_path / "gt.json"
    ans_p = tmp_path / "answer.json"
    gt_p.write_text(json.dumps(gt))
    ans_p.write_text(json.dumps(pred))

    for idx, bad_judge in enumerate(
        [
            lambda _p: {"fields": {}},
            lambda _p: (_ for _ in ()).throw(RuntimeError("gateway down")),
        ]
    ):
        out_p = tmp_path / f"spa_reward_{idx}.txt"
        monkeypatch.setattr(
            sys,
            "argv",
            ["judge.py", "--mode", "spa", "--ground-truth", str(gt_p), "--answer", str(ans_p), "--out", str(out_p)],
        )
        assert judge.main(judge=bad_judge) == 1
        assert not out_p.exists()

    # Core mode: raised exception and incomplete criteria/negatives exit 1 without writing reward.txt
    rubric_p = tmp_path / "rubric.md"
    core_ans_p = tmp_path / "answer.md"
    rubric_p.write_text(RUBRIC)
    core_ans_p.write_text("Background. X and Y.")

    full_criteria = {"p1": True, "p2": True, "p3": True}
    full_negatives = {"n1": 0, "n2": 0}
    bad_core_judges = [
        lambda _p: (_ for _ in ()).throw(RuntimeError("gateway down")),
        lambda _p: [],
        lambda _p: None,
        lambda _p: "ok",
        lambda _p: 42,
        lambda _p: {"criteria": {"p1": True}, "negatives": full_negatives},
        lambda _p: {"criteria": {**full_criteria, "p_extra": True}, "negatives": full_negatives},
        lambda _p: {"criteria": full_criteria, "negatives": {"n1": 0}},
        lambda _p: {"criteria": full_criteria, "negatives": {**full_negatives, "n_extra": 0}},
        lambda _p: {"criteria": {"p1": 1, "p2": True, "p3": True}, "negatives": full_negatives},
        lambda _p: {"criteria": full_criteria, "negatives": {"n1": 1.5, "n2": 0}},
        lambda _p: {"criteria": full_criteria, "negatives": {"n1": -1, "n2": 0}},
        lambda _p: {"criteria": full_criteria, "negatives": {"n1": True, "n2": 0}},
        lambda _p: {"criteria": full_criteria, "negatives": {"n1": False, "n2": 0}},
        lambda _p: {"criteria": full_criteria, "negatives": {"n1": float("nan"), "n2": 0}},
        lambda _p: {"criteria": full_criteria, "negatives": {"n1": float("inf"), "n2": 0}},
        lambda _p: {"criteria": full_criteria, "negatives": {"n1": float("-inf"), "n2": 0}},
        lambda _p: {"criteria": full_criteria, "negatives": {"n1": "bad", "n2": 0}},
        lambda _p: {"criteria": full_criteria, "negatives": {"n1": None, "n2": 0}},
    ]
    for idx, bad_judge in enumerate(bad_core_judges):
        out_p = tmp_path / f"core_reward_{idx}.txt"
        monkeypatch.setattr(
            sys,
            "argv",
            ["judge.py", "--mode", "core", "--rubric", str(rubric_p), "--answer", str(core_ans_p), "--out", str(out_p)],
        )
        assert judge.main(judge=bad_judge) == 1
        assert not out_p.exists()


def test_missing_judge_api_key_fails_fast_without_retries_or_reward(tmp_path, monkeypatch):
    monkeypatch.delenv("JUDGE_API_KEY", raising=False)
    sleep_calls = []
    monkeypatch.setattr(judge.time, "sleep", lambda s: sleep_calls.append(s))

    # Core mode: single attempt, no sleep, exit 1, no reward.txt
    rubric_p = tmp_path / "rubric.md"
    core_ans_p = tmp_path / "answer.md"
    core_out_p = tmp_path / "core_reward.txt"
    rubric_p.write_text(RUBRIC)
    core_ans_p.write_text("Background. X and Y.")

    core_calls = 0

    def counting_call_judge_core(prompt):
        nonlocal core_calls
        core_calls += 1
        return judge.call_judge(prompt)

    monkeypatch.setattr(
        sys,
        "argv",
        ["judge.py", "--mode", "core", "--rubric", str(rubric_p), "--answer", str(core_ans_p), "--out", str(core_out_p)],
    )
    assert judge.main(judge=counting_call_judge_core) == 1
    assert core_calls == 1
    assert sleep_calls == []
    assert not core_out_p.exists()

    # SPA mode: single attempt, no sleep, exit 1, no reward.txt
    gt = _sample_spa_gt()
    pred = json.loads(json.dumps(gt))
    pred["transfer_taxes"] = "Split 50/50."
    gt_p = tmp_path / "gt.json"
    spa_ans_p = tmp_path / "answer.json"
    spa_out_p = tmp_path / "spa_reward.txt"
    gt_p.write_text(json.dumps(gt))
    spa_ans_p.write_text(json.dumps(pred))

    spa_calls = 0

    def counting_call_judge_spa(prompt):
        nonlocal spa_calls
        spa_calls += 1
        return judge.call_judge(prompt)

    monkeypatch.setattr(
        sys,
        "argv",
        ["judge.py", "--mode", "spa", "--ground-truth", str(gt_p), "--answer", str(spa_ans_p), "--out", str(spa_out_p)],
    )
    assert judge.main(judge=counting_call_judge_spa) == 1
    assert spa_calls == 1
    assert sleep_calls == []
    assert not spa_out_p.exists()


def test_test_sh_preserves_judge_failure_without_writing_reward(tmp_path):
    core_test_sh = (TESTS_DIR / "test.sh").read_text(encoding="utf-8")

    spa_out_dir = tmp_path / "spa_generated"
    sample_row = {
        "_kind": "spa",
        "_index": 1,
        "_id": "blb-spa-001",
        "Documents": "Example.pdf",
        "Effective Date": "2021-03-08",
        "Purchaser (Name + entity type)": "Acme Corp. (Delaware corporation)",
        "Seller (name + entity)": "Seller Corp.",
        "Company (Name, jurisdiction and entity type)": "Target LLC (California limited liability company)",
        "Base Purchase Price": "$10,000,000",
        "Price Per Share": "N/A",
        "Number of Shares": "1000",
        "Closing Deliverables List": "Share Certificates",
        "Post-Closing Payments Adjustments": "N/A",
        "Shares Outstanding": "1000",
        "Pro Forma Ownership Percentage": "100%",
        "List of Other Transaction Agreements": "N/A",
        "Indemnification by Buyer Survival Period": "12 months",
        "Indemnification by Buyer Liability Cap": "$1M",
        "Indemnification by Buyer Basket": "$100K",
        "Indemnification by Seller or Company Survival Period": "12 months",
        "Indemnification by Seller or Company  Liability Cap": "$1M",
        "Indemnification by Seller or Company  Basket": "$100K",
        "Conditions Precedent to Closing Transaction": "Mutual:\nHSR expired",
        "Governing Law": "Delaware",
        "Dispute Resolution Jurisdiction": "Delaware courts",
        "Termination Rights by Buyer": "Mutual consent",
        "Termination Rights by Seller": "Mutual consent",
        "Effect of Termination": "Void except survival",
        "Transfer Taxes": "Split 50/50",
        "Fees and Expenses": "Each pays own",
        "Notices to Buyer": "Acme Corp.",
        "Notices to Seller/Company": "Target LLC",
    }
    blb_adapter.BigLawBenchAdapter(spa_out_dir, overwrite=True)._generate_spa(sample_row, b"{}")
    spa_test_sh = (spa_out_dir / "blb-spa-001" / "tests" / "test.sh").read_text(encoding="utf-8")

    for name, script in [("core template test.sh", core_test_sh), ("generated spa test.sh", spa_test_sh)]:
        assert "exec python3 /tests/judge.py" in script, name
        assert "rm -f /logs/verifier/reward.txt" in script, name
        assert "/logs/verifier/reward.txt" in script, name
        assert "echo 0 > /logs/verifier/reward.txt" not in script, name
        assert "status=$?" not in script, name

        sandbox = tmp_path / name.replace(" ", "_")
        (sandbox / "tests").mkdir(parents=True)
        (sandbox / "app").mkdir(parents=True)
        (sandbox / "logs" / "artifacts" / "app").mkdir(parents=True)
        (sandbox / "logs" / "verifier").mkdir(parents=True)
        stale_reward = sandbox / "logs" / "verifier" / "reward.txt"
        stale_reward.write_text("1.0\n", encoding="utf-8")
        (sandbox / "tests" / "judge.py").write_text("import sys\nsys.exit(1)\n", encoding="utf-8")
        (sandbox / "tests" / "rubric.md").write_text(RUBRIC, encoding="utf-8")
        (sandbox / "tests" / "ground_truth.json").write_text("{}", encoding="utf-8")
        (sandbox / "app" / "answer.md").write_text("answer", encoding="utf-8")
        (sandbox / "app" / "answer.json").write_text("{}", encoding="utf-8")

        rewritten = (
            script.replace("/logs/verifier", str(sandbox / "logs" / "verifier"))
            .replace("/logs/artifacts/app", str(sandbox / "logs" / "artifacts" / "app"))
            .replace("/tests", str(sandbox / "tests"))
            .replace("/app", str(sandbox / "app"))
        )
        run_script = sandbox / "run_test.sh"
        run_script.write_text(rewritten, encoding="utf-8")
        proc = subprocess.run(["bash", str(run_script)], capture_output=True, text=True)
        assert proc.returncode == 1, name
        assert not stale_reward.exists(), name


def test_core_rubric_word_min_negative_and_unparsed_error(tmp_path, monkeypatch, capsys):
    rubric_with_word_min = (
        RUBRIC.rstrip()
        + "\n3. -1 point for ever 100 words under the 800-word minimum\n"
    )
    pos, neg = judge.parse_rubric(rubric_with_word_min)
    assert len(neg) == 3
    assert neg[2]["id"] == "n3"
    assert neg[2]["penalty"] == 1.0
    assert "100 words under the 800-word minimum" in neg[2]["text"]

    # Unparsed non-empty line under Negative Points must raise ValueError (never silently drop)
    bad_rubric = RUBRIC.rstrip() + "\n3. Lose one point if late\n"
    with pytest.raises(ValueError, match="Unparsed negative rubric criterion"):
        judge.parse_rubric(bad_rubric)

    # Deterministic word-minimum penalty counts
    for n_words, expected_count in [(550, 2), (750, 0), (800, 0), (1217, 0)]:
        text = " ".join(["word"] * n_words)
        assert judge._word_min_penalty_count(neg[2], text) == expected_count

    # judge.main() excludes n3 from LLM prompt, validates LLM verdict against n1/n2 without mutating caller dict,
    # emits n3 in stdout JSON, and applies n3 penalty to reward.txt
    rubric_p = tmp_path / "rubric.md"
    answer_p = tmp_path / "answer.md"
    out_p = tmp_path / "reward.txt"
    rubric_p.write_text(rubric_with_word_min, encoding="utf-8")
    answer_p.write_text(" ".join(["word"] * 550), encoding="utf-8")  # 250 words under 800 -> n3 = 2

    captured_prompts = []
    mock_verdict = {
        "criteria": {"p1": True, "p2": True, "p3": True},  # 4 / 4 points
        "negatives": {"n1": 0, "n2": 0},
    }

    def fake_judge(prompt):
        captured_prompts.append(prompt)
        return mock_verdict

    monkeypatch.setattr(
        sys,
        "argv",
        ["judge.py", "--mode", "core", "--rubric", str(rubric_p), "--answer", str(answer_p), "--out", str(out_p)],
    )
    rc = judge.main(judge=fake_judge)
    assert rc == 0
    assert len(captured_prompts) == 1
    assert "n1:" in captured_prompts[0] and "n2:" in captured_prompts[0]
    assert "n3:" not in captured_prompts[0]
    # Caller's mock dict must not be mutated
    assert set(mock_verdict["negatives"].keys()) == {"n1", "n2"}

    stdout_payload = json.loads(capsys.readouterr().out)
    assert stdout_payload["verdict"]["negatives"] == {"n1": 0, "n2": 0, "n3": 2}
    # (4 - 2*1.0) / 4 = 0.5
    assert stdout_payload["score"] == pytest.approx(0.5)
    assert float(out_p.read_text(encoding="utf-8").strip()) == pytest.approx(0.5)


def test_retry_deadline_terminates_early_for_spa_and_core(tmp_path, monkeypatch):
    monkeypatch.setenv("JUDGE_TOTAL_TIMEOUT_SEC", "10")
    clock = {"now": 100.0}

    def fake_monotonic():
        return clock["now"]

    def fake_sleep(s):
        clock["now"] += s

    monkeypatch.setattr(judge.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(judge.time, "sleep", fake_sleep)

    # SPA mode stops well before 16 attempts when deadline expires
    gt = _sample_spa_gt()
    pred = json.loads(json.dumps(gt))
    pred["transfer_taxes"] = "Split 50/50."
    spa_calls = 0

    def slow_failing_spa(_prompt):
        nonlocal spa_calls
        spa_calls += 1
        clock["now"] += 4.0
        raise RuntimeError("transient gateway timeout")

    with pytest.raises(RuntimeError, match="judge unavailable"):
        judge.score_spa(gt, pred, judge=slow_failing_spa)
    assert 1 <= spa_calls < 16

    # Core mode stops well before 16 attempts when deadline expires
    clock["now"] = 200.0
    rubric_p = tmp_path / "rubric.md"
    answer_p = tmp_path / "answer.md"
    out_p = tmp_path / "reward.txt"
    rubric_p.write_text(RUBRIC, encoding="utf-8")
    answer_p.write_text("Background. X and Y.", encoding="utf-8")
    core_calls = 0

    def slow_failing_core(_prompt):
        nonlocal core_calls
        core_calls += 1
        clock["now"] += 4.0
        raise RuntimeError("transient gateway timeout")

    monkeypatch.setattr(
        sys,
        "argv",
        ["judge.py", "--mode", "core", "--rubric", str(rubric_p), "--answer", str(answer_p), "--out", str(out_p)],
    )
    rc = judge.main(judge=slow_failing_core)
    assert rc == 1
    assert 1 <= core_calls < 16
    assert not out_p.exists()


def test_matches_filter_missing_spa_index_no_typeerror(tmp_path):
    adapter = blb_adapter.BigLawBenchAdapter(tmp_path)
    assert adapter._matches_filter({"_kind": "spa", "_id": "blb-spa-001"}, {"blb-spa-002"}) is False
    assert adapter._matches_filter({"_kind": "spa", "_id": "blb-spa-001", "_index": 1}, {"spa-001"}) is True
    assert adapter._matches_filter({"_kind": "spa", "_id": "blb-spa-001", "_index": 1}, {"spa-1"}) is True


def test_parse_party_blb_spa_010_multiline_delimiters():
    purchaser_raw = (
        'Rushmore Investment III LLC (DE limited liability company) - the "US Buyer";\n'
        '373978 B.C. ULC (British Columbia unlimited liability company) - the "CA Buyer"'
    )
    company_raw = (
        'Meal Preparation, Inc. (Delaware corporation) -- the "US Company"\n'
        'TBMP Canada Cashco ULC (British Columbia unlimited liability company) -- the "CA Company"\n'
        'and together with any Transferred Subsidiaries, the "Group Companies"\n'
        "The Transferred Subsidiaries meaning, the transfers and reorganizations that occurred prior to the date of the SPA"
    )
    p = blb_adapter.parse_party(purchaser_raw)
    assert p["entity_type"] == "limited liability company; unlimited liability company"
    assert p["jurisdiction"] == "DE; British Columbia"
    assert ";;" not in p["name"]

    c = blb_adapter.parse_party(company_raw)
    assert c["entity_type"] == "corporation; unlimited liability company"
    assert c["jurisdiction"] == "Delaware; British Columbia"
    assert ";;" not in c["name"]
