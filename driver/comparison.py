"""Photo-level decisions and ordered, bias-corrected EMA. Stored results are self-contained."""
from collections import defaultdict
from fractions import Fraction

from .scoring import CLASSES, POLICY

ROLES = ("A", "B")
RULES = {
    "version": "image-ema-v3", "alpha": 0.30, "safe": 80, "ordinary": 50,
    "classes": list(CLASSES), "risks": list(POLICY["risks"]),
}


def grade(value, rules):
    if value >= rules["safe"]:
        return "안전 운전"
    return "일반 운전" if value >= rules["ordinary"] else "위험 운전"


def score_label(label, rules):
    risk = rules["risks"][label]
    score = 100 - risk
    return {"risk": risk, "score": score, "grade": grade(score, rules)}


def decision(probabilities, rules):
    values = [float(x) for x in probabilities]
    label = max(range(len(values)), key=values.__getitem__)
    return {"label": label, "confidence": values[label], "probabilities": values,
            **score_label(label, rules)}


def summarize(results, rules):
    alpha = Fraction(str(rules["alpha"]))
    decay = 1 - alpha
    numerator = denominator = Fraction(0)
    trace, valid, actions = [], [], defaultdict(list)
    for pos, item in enumerate(results):
        if item.get("score") is None:
            trace.append(None)
            continue
        valid.append(pos)
        actions[item["label"]].append(pos + 1)
        numerator = decay * numerator + alpha * item["score"]
        denominator = decay * denominator + alpha
        trace.append(float(numerator / denominator))
    weights = [None] * len(results)
    if valid:
        weight = float(alpha / denominator)
        for pos in reversed(valid):
            weights[pos] = weight
            weight *= float(decay)
    final = numerator / denominator if valid else None
    return {
        "valid": len(valid), "total": len(results), "trace": trace, "weights": weights,
        "last": valid[-1] + 1 if valid else None, "actions": dict(actions),
        "ema": float(final) if final is not None else None,
        "grade": grade(final, rules) if final is not None else None,
        "change": float(final) - trace[valid[0]] if len(valid) > 1 else None,
    }


def compare(photos, rules):
    summaries = {role: summarize([p["results"][role] for p in photos], rules) for role in ROLES}
    common = [p for p in photos if all(p["results"][r].get("score") is not None for r in ROLES)]
    scores = {role: summarize([p["results"][role] for p in common], rules)["ema"] for role in ROLES}
    return {"models": summaries, "common": {"count": len(common), "scores": scores,
            "delta": scores["B"] - scores["A"] if len(common) >= 2 else None}}
