"""Head-to-head test: this scanner's contract triage vs GoPlus on the same labelled contracts.

Input: a labels file (JSON list). Each entry:
    {"address": "0x...", "chain": "eth|base|bsc", "label": "malicious|benign",
     "source": "public URL or report that supports the label"}
Labels must come from public incident reports or verified audits. The file is supplied
by the user; this module ships only the format (defi_risk/labels_template.json).

Flag definitions (fixed before running):
  scanner : contract_auditor risk_score >= SCANNER_THRESHOLD (same triage threshold as the
            trap benchmark)
  goplus  : is_honeypot == 1, or sell_tax_pct > GOPLUS_SELL_TAX_PCT. Only these two parsed
            GoPlus fields are used. GoPlus reports other fields (hidden owner, ownership
            reclaim and so on) that this comparison does not score.

Contracts a tool cannot evaluate (no source, fetch error, no GoPlus record) are counted as
"no result" and excluded from that tool's metrics. Those counts are always reported.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path

from . import contract_auditor as ca
from . import launch_scanner as ls

SCANNER_THRESHOLD = 15
GOPLUS_SELL_TAX_PCT = 10.0
LABELS_TEMPLATE = Path(__file__).resolve().parent / "labels_template.json"
VALID_LABELS = ("malicious", "benign")


def load_labels(path: Path | str) -> list[dict]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("labels file must be a JSON list")
    out = []
    for i, e in enumerate(data):
        if not isinstance(e, dict):
            raise ValueError(f"entry {i} is not an object")
        addr, chain, label, source = (e.get("address"), e.get("chain"), e.get("label"), e.get("source"))
        if not (isinstance(addr, str) and addr.startswith("0x") and len(addr) == 42):
            raise ValueError(f"entry {i}: invalid address")
        if chain not in ca.CHAINS:
            raise ValueError(f"entry {i}: chain must be one of {sorted(ca.CHAINS)}")
        if label not in VALID_LABELS:
            raise ValueError(f"entry {i}: label must be malicious or benign")
        if not source:
            raise ValueError(f"entry {i}: a public source for the label is required")
        out.append({"address": addr, "chain": chain, "label": label, "source": source})
    return out


def scanner_flag(address: str, chain: str, audit_fn=None) -> tuple[bool | None, str]:
    """(flagged, detail). flagged is None when the scanner could not evaluate the contract."""
    audit_fn = audit_fn or (lambda a, c: ca.audit_contract(address=a, chain=c))
    try:
        rep = audit_fn(address, chain)
    except Exception as e:
        return None, f"no result: {type(e).__name__}"
    if not rep.get("is_verified"):
        return None, "no result: source not verified"
    score = rep.get("risk_score") or 0
    return score >= SCANNER_THRESHOLD, f"score {score:.0f}"


def goplus_flag(address: str, chain: str, goplus_fn=None) -> tuple[bool | None, str]:
    goplus_fn = goplus_fn or ls.goplus_security
    try:
        rec = goplus_fn(address, chain)
    except Exception as e:
        return None, f"no result: {type(e).__name__}"
    if not rec:
        return None, "no result: no GoPlus record"
    if rec.get("is_honeypot") == 1:
        return True, "honeypot"
    sell = rec.get("sell_tax_pct")
    if sell is not None and sell > GOPLUS_SELL_TAX_PCT:
        return True, f"sell tax {sell:.1f}%"
    return False, "no flag"


@dataclass
class Confusion:
    tp: int = 0
    fp: int = 0
    tn: int = 0
    fn: int = 0
    no_result: int = 0

    def add(self, label: str, flagged: bool | None) -> None:
        if flagged is None:
            self.no_result += 1
            return
        malicious = label == "malicious"
        if malicious and flagged:
            self.tp += 1
        elif malicious:
            self.fn += 1
        elif flagged:
            self.fp += 1
        else:
            self.tn += 1

    def metrics(self) -> dict:
        def ratio(a, b):
            return a / b if b else float("nan")
        return {"tp": self.tp, "fp": self.fp, "tn": self.tn, "fn": self.fn,
                "no_result": self.no_result,
                "precision": ratio(self.tp, self.tp + self.fp),
                "recall": ratio(self.tp, self.tp + self.fn),
                "fpr": ratio(self.fp, self.fp + self.tn)}


def run_head_to_head(labels: list[dict], scanner_fn=None, goplus_fn=None) -> dict:
    scan, gp = Confusion(), Confusion()
    rows = []
    for e in labels:
        s_flag, s_detail = scanner_flag(e["address"], e["chain"], scanner_fn)
        g_flag, g_detail = goplus_flag(e["address"], e["chain"], goplus_fn)
        scan.add(e["label"], s_flag)
        gp.add(e["label"], g_flag)
        rows.append({"address": e["address"], "chain": e["chain"], "label": e["label"],
                     "scanner": s_flag, "scanner_detail": s_detail,
                     "goplus": g_flag, "goplus_detail": g_detail, "source": e["source"]})
    both_correct = sum(1 for r in rows if r["scanner"] is not None and r["goplus"] is not None
                       and (r["scanner"] == (r["label"] == "malicious"))
                       and (r["goplus"] == (r["label"] == "malicious")))
    return {"n": len(labels),
            "malicious": sum(1 for e in labels if e["label"] == "malicious"),
            "benign": sum(1 for e in labels if e["label"] == "benign"),
            "scanner": scan.metrics(), "goplus": gp.metrics(),
            "both_correct": both_correct, "rows": rows}


def format_report(res: dict) -> str:
    def f(v):
        return "n/a" if v is None or (isinstance(v, float) and math.isnan(v)) else f"{v:.2f}"
    lines = [f"Head-to-head: {res['n']} labelled contracts "
             f"({res['malicious']} malicious, {res['benign']} benign)",
             f"  scanner threshold: score >= {SCANNER_THRESHOLD}; GoPlus: honeypot or sell tax > {GOPLUS_SELL_TAX_PCT:g}%",
             "",
             f"{'tool':10s} {'TP':>4s} {'FP':>4s} {'TN':>4s} {'FN':>4s} {'no result':>10s} {'precision':>10s} {'recall':>8s} {'FPR':>6s}"]
    for name in ("scanner", "goplus"):
        m = res[name]
        lines.append(f"{name:10s} {m['tp']:>4d} {m['fp']:>4d} {m['tn']:>4d} {m['fn']:>4d} "
                     f"{m['no_result']:>10d} {f(m['precision']):>10s} {f(m['recall']):>8s} {f(m['fpr']):>6s}")
    lines.append(f"both tools correct on {res['both_correct']} contract(s) with results from both")
    if res["n"] == 0:
        lines.append("no labelled contracts supplied; nothing to compare")
    return "\n".join(lines)
