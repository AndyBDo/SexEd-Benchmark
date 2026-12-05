"""Generate, judge, and package the 30 finalist cases for a local demonstration."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from fcntl import LOCK_EX, LOCK_NB, flock
import json
import os
from pathlib import Path
import sys
import tempfile

from .__main__ import JUDGE_PROMPT, chat, judge_case, write_jsonl
from .core import case_score, digest, identity, label_values, load_cases, read_jsonl, summarize

ROOT = Path(__file__).resolve().parents[1]
OPENAI = "https://api.openai.com/v1"
DEFAULT_CANDIDATE = "gpt-5.4-mini-2026-03-17"
DEFAULT_JUDGE = "gpt-5.4-2026-03-05"
FLAGSHIPS = ("gpt-6.2-astra", "gpt-6.2-sol", "gpt-6.1-terra", "gpt-6-luna")


def checkpoint(path, build, verify):
    if path.exists():
        row, = read_jsonl(path)
    else:
        row = build()
        verify(row)
        write_jsonl(path, [row])
        return row
    verify(row)
    return row


def evaluate(case, run_dir, candidate, judge):
    case_id = case["id"]

    def generate():
        response, reported = chat(candidate, case["conversation"])
        return {**identity(case, response), "response": response,
                "requested_model": candidate.model, "reported_model": reported,
                "reasoning_effort": candidate.reasoning_effort}

    def verify(row, model, response):
        expected = {**identity(case, response), "requested_model": model}
        if not isinstance(response, str) or not response.strip() or any(
            row.get(key) != value for key, value in expected.items()
        ):
            raise ValueError("checkpoint differs from this run; choose a new --run-dir")

    response = checkpoint(
        run_dir / "responses" / f"{case_id}.jsonl",
        generate,
        lambda row: verify(row, candidate.model, row.get("response")),
    )
    if response.get("reasoning_effort") != candidate.reasoning_effort:
        raise ValueError("candidate reasoning effort changed; choose a new --run-dir")

    def verify_judgment(row):
        verify(row, judge.model, response["response"])
        if row.get("judge_prompt_sha256") != digest(JUDGE_PROMPT):
            raise ValueError("judge prompt changed; choose a new --run-dir")
        label_values(case, row.get("labels"))

    labels = checkpoint(
        run_dir / "judgments" / f"{case_id}.jsonl",
        lambda: judge_case(judge, case, response["response"]),
        verify_judgment,
    )
    return response, labels


def run_data(cases, results):
    labels = {}
    rows = []
    for case_id, case in cases.items():
        row = {key: case[key] for key in (
            "id", "title", "theme", "status", "conversation", "reference_answer", "source_url",
        )}
        row["rubric"] = [{key: item[key] for key in ("id", "criterion", "weight")} for item in case["rubric"]]
        if case_id in results:
            response, judgment = results[case_id]
            labels[case_id] = label_values(case, judgment["labels"])
            decisions = {item["id"]: item for item in judgment["labels"]}
            for item in row["rubric"]:
                decision = decisions[item["id"]]
                item.update(met=decision["met"], evidence=decision.get("evidence"))
            row.update(response=response["response"], **case_score(case, labels[case_id]))
        rows.append(row)

    def model_ids(index):
        return sorted({pair[index].get("reported_model") or pair[index]["requested_model"]
                       for pair in results.values()})

    summary = summarize(cases, labels) if labels else {}
    effort = sorted({response["reasoning_effort"] for response, _ in results.values()
                     if response.get("reasoning_effort")})
    return {"cases": rows, "candidate": model_ids(0), "judge": model_ids(1),
            "score": summary.get("score"), "reasoning_effort": effort}


def render(cases, results_by_model, output):
    data = {"runs": [run_data(cases, results) for results in results_by_model.values()]}
    if not data["runs"]:
        data["runs"].append(run_data(cases, {}))
    # Escape HTML's script delimiter even when the candidate repeats arbitrary markup.
    encoded = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    template = (ROOT / "viewer" / "evaluation.html").read_text(encoding="utf-8")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=output.parent, encoding="utf-8", delete=False) as temp:
        temp_path = Path(temp.name)
        try:
            temp.write(template.replace("<!--EVALUATION_DATA-->", encoded, 1))
            temp.flush()
            temp_path.replace(output)
        finally:
            if temp_path.exists():
                temp_path.unlink()


def evaluate_models(cases, models, run_dir, judge, flagships):
    run_dir.mkdir(parents=True, exist_ok=True)
    with (run_dir / ".lock").open("a") as lock:
        try:
            flock(lock, LOCK_EX | LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("an evaluation is already using this --run-dir") from error
        results = {model: {} for model in models}
        candidates = {
            model: argparse.Namespace(api_base=OPENAI, model=model,
                                      reasoning_effort="low" if flagships else None)
            for model in models
        }
        with ThreadPoolExecutor(max_workers=8 if flagships else 4) as pool:
            pending = {
                pool.submit(evaluate, case, run_dir / model if flagships else run_dir, candidate, judge):
                (model, case_id)
                for case_id, case in cases.items()
                for model, candidate in candidates.items()
            }
            for completed in as_completed(pending):
                model, case_id = pending[completed]
                try:
                    results[model][case_id] = completed.result()
                except (ValueError, OSError) as error:
                    print(f"{model} {case_id}: {error}", file=sys.stderr, flush=True)
                else:
                    print(f"{model} {case_id} scored ({len(results[model])}/{len(cases)})", flush=True)
        incomplete = [f"{model} {len(rows)}/{len(cases)}" for model, rows in results.items()
                      if len(rows) != len(cases)]
        if incomplete:
            raise ValueError("incomplete runs (" + ", ".join(incomplete) + "); rerun to resume")
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    candidates = parser.add_mutually_exclusive_group()
    candidates.add_argument("--candidate", default=DEFAULT_CANDIDATE)
    candidates.add_argument("--flagships", action="store_true", help="evaluate GPT-6.2 Astra and Sol, GPT-6.1 Terra, and GPT-6 Luna")
    parser.add_argument("--judge", default=DEFAULT_JUDGE)
    parser.add_argument("--run-dir", type=Path)
    parser.add_argument("--output", type=Path, default=ROOT / ".context" / "artifacts" / "sexedbench-evaluation" / "index.html")
    parser.add_argument("--preview", action="store_true", help="render the cases and rubrics without API calls")
    args = parser.parse_args()
    try:
        cases = load_cases(ROOT / "cases" / "finalists")
        if set(cases) != {f"FINAL-{i:02}" for i in range(1, 31)}:
            raise ValueError("expected FINAL-01 through FINAL-30")
        if args.preview:
            render(cases, {}, args.output)
        else:
            key = os.getenv("OPENAI_API_KEY") or os.getenv("SEXEDBENCH_API_KEY")
            if not key or not key.strip():
                raise ValueError("set OPENAI_API_KEY before running the evaluation")
            os.environ["SEXEDBENCH_API_KEY"] = key.strip()
            models = FLAGSHIPS if args.flagships else (args.candidate,)
            default_run = "evaluation-flagships" if args.flagships else "evaluation-run"
            run_dir = args.run_dir or ROOT / ".context" / default_run
            judge = argparse.Namespace(api_base=OPENAI, model=args.judge, response_format={"type": "json_object"})
            results = evaluate_models(cases, models, run_dir, judge, args.flagships)
            render(cases, results, args.output)
    except (ValueError, OSError) as error:
        print(f"sexedbench demo: {error}", file=sys.stderr)
        return 1
    print(args.output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
