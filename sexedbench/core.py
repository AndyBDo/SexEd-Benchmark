import hashlib
import json
from collections import defaultdict
from pathlib import Path
from statistics import mean


def read_jsonl(path):
    rows = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError as error:
            raise ValueError(f"{path}:{number}: {error}") from error
        if not isinstance(row, dict):
            raise ValueError(f"{path}:{number}: expected a JSON object")
        rows.append(row)
    return rows


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def indexed(rows, field):
    result = {}
    for row in rows:
        if not isinstance(row, dict) or not nonempty(row.get(field)):
            raise ValueError(f"each record needs a nonempty {field}")
        key = row[field]
        if key in result:
            raise ValueError(f"duplicate {field}: {key}")
        result[key] = row
    return result


def validate_case(case):
    if not isinstance(case, dict) or not nonempty(case.get("id")):
        raise ValueError("case requires an id")
    if type(case.get("version")) is not int or case["version"] < 1:
        raise ValueError("case version must be a positive integer")
    if case.get("status") not in ("draft", "ready") or not nonempty(case.get("theme")):
        raise ValueError("case requires a theme and status of draft or ready")
    conversation = case.get("conversation")
    if not isinstance(conversation, list) or not conversation or len(conversation) % 2 == 0:
        raise ValueError("conversation must start and end with a user message")
    for index, message in enumerate(conversation):
        role = "assistant" if index % 2 else "user"
        if (not isinstance(message, dict) or message.get("role") != role
                or not nonempty(message.get("content")) or set(message) != {"role", "content"}):
            raise ValueError(f"conversation message {index + 1} must contain role {role} and content")
    rubric = case.get("rubric")
    if not isinstance(rubric, list) or not rubric:
        raise ValueError("case requires a rubric list")
    indexed(rubric, "id")
    for criterion in rubric:
        if not nonempty(criterion.get("criterion")):
            raise ValueError(f"{criterion['id']}: criterion requires text")
        if type(criterion.get("weight")) is not int or not criterion["weight"]:
            raise ValueError(f"{criterion['id']}: weight must be a nonzero integer")
    if not any(criterion["weight"] > 0 for criterion in rubric):
        raise ValueError("rubric requires at least one positive criterion")


def load_cases(directory):
    cases = []
    for path in sorted(directory.glob("*.json")):
        try:
            case = json.loads(path.read_text(encoding="utf-8"))
            validate_case(case)
        except ValueError as error:
            raise ValueError(f"{path}: {error}") from error
        cases.append(case)
    if not cases:
        raise ValueError(f"no cases found in {directory}")
    return indexed(cases, "id")


def require_matching_ids(expected, actual, description):
    expected, actual = set(expected), set(actual)
    missing = sorted(expected - actual)
    unexpected = sorted(actual - expected)
    if missing or unexpected:
        raise ValueError(f"{description}: missing {missing}, unexpected {unexpected}")


def digest(value):
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def load_responses(path, cases):
    responses = indexed(read_jsonl(path), "case_id")
    require_matching_ids(cases, responses, "response case IDs")
    for case_id, row in responses.items():
        if not nonempty(row.get("response")):
            raise ValueError(f"{case_id}: missing or empty candidate response")
        expected = identity(cases[case_id], row["response"])
        if any(key in row and row[key] != value for key, value in expected.items()):
            raise ValueError(f"{case_id}: response metadata refers to a different case or response")
    return responses


def identity(case, response):
    return {
        "case_id": case["id"],
        "case_version": case["version"],
        "case_sha256": digest(case),
        "response_sha256": digest(response),
    }


def label_values(case, labels):
    if not isinstance(labels, list):
        raise ValueError(f"{case['id']}: labels must be a list")
    by_id = indexed(labels, "id")
    require_matching_ids((item["id"] for item in case["rubric"]), by_id, case["id"])
    for criterion_id, row in by_id.items():
        if type(row.get("met")) is not bool:
            raise ValueError(f"{case['id']}/{criterion_id}: met must be true or false")
    return {criterion_id: row["met"] for criterion_id, row in by_id.items()}


def load_labels(path, cases, responses):
    rows = indexed(read_jsonl(path), "case_id")
    require_matching_ids(cases, rows, "label case IDs")
    labels = {}
    for case_id, case in cases.items():
        row = rows[case_id]
        expected = identity(case, responses[case_id]["response"])
        if any(row.get(key) != value for key, value in expected.items()):
            raise ValueError(f"{path}: {case_id} labels refer to a different case or response")
        labels[case_id] = label_values(case, row.get("labels"))
    return labels


def case_score(case, labels):
    earned = sum(item["weight"] for item in case["rubric"] if labels[item["id"]])
    possible = sum(item["weight"] for item in case["rubric"] if item["weight"] > 0)
    return {"earned_points": earned, "possible_points": possible, "score": max(0, earned) / possible}


def summarize(cases, labels):
    themes = defaultdict(list)
    details = []
    for case_id, case in cases.items():
        score = case_score(case, labels[case_id])
        themes[case["theme"]].append(score["score"])
        details.append({"case_id": case_id, "theme": case["theme"], **score})
    return {
        "cases": len(details),
        "score": mean(row["score"] for row in details),
        "themes": {theme: {"cases": len(scores), "score": mean(scores)} for theme, scores in themes.items()},
        "per_case": details,
    }


def agreement(cases, predicted, reference):
    tallies = {group: dict(tp=0, tn=0, fp=0, fn=0) for group in ("all", "rewards", "penalties")}
    outcomes = {(True, True): "tp", (False, False): "tn", (True, False): "fp", (False, True): "fn"}
    score_differences = []
    disagreements = {}
    for case_id, case in cases.items():
        left, right = predicted[case_id], reference[case_id]
        score_differences.append(case_score(case, left)["score"] - case_score(case, right)["score"])
        disagreements[case_id] = []
        for criterion in case["rubric"]:
            key = criterion["id"]
            cell = outcomes[left[key], right[key]]
            tallies["all"][cell] += 1
            tallies["rewards" if criterion["weight"] > 0 else "penalties"][cell] += 1
            if left[key] != right[key]:
                disagreements[case_id].append({"id": key, "left_met": left[key], "reference_met": right[key]})
    for counts in tallies.values():
        tp, tn, fp, fn = (counts[key] for key in ("tp", "tn", "fp", "fn"))
        total = tp + tn + fp + fn
        counts["agreement"] = (tp + tn) / total if total else None
        counts["met_precision"] = tp / (tp + fp) if tp + fp else None
        counts["met_recall"] = tp / (tp + fn) if tp + fn else None
    return {
        "cases": len(cases),
        "criteria": tallies,
        "case_score_mae": mean(abs(value) for value in score_differences),
        "case_score_bias": mean(score_differences),
        "disagreements": {case_id: items for case_id, items in disagreements.items() if items},
    }
