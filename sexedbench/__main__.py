import argparse
import json
import os
import sys
import tempfile
from functools import partial
from itertools import combinations
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from .core import (
    agreement, identity, load_cases, load_labels,
    load_responses, nonempty, summarize,
)
from .judge import codex_answer, codex_completion, judge_case, rubric_text


def chat(args, messages, schema=None):
    endpoint = args.api_base.rstrip("/") + "/chat/completions"
    headers = {"Content-Type": "application/json"}
    key = os.getenv("SEXEDBENCH_API_KEY")
    if key:
        headers["Authorization"] = f"Bearer {key}"
    body = {"model": args.model, "messages": messages}
    if schema is not None:
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "sexedbench_labels", "strict": True, "schema": schema},
        }
    request = Request(endpoint, headers=headers, data=json.dumps(body).encode("utf-8"), method="POST")
    try:
        with urlopen(request, timeout=120) as result:
            payload = json.load(result)
    except HTTPError as error:
        raise ValueError(f"model endpoint returned HTTP {error.code}") from error
    try:
        choice = payload["choices"][0]
        answer = choice["message"]["content"]
    except (KeyError, IndexError, TypeError) as error:
        raise ValueError("model endpoint returned an invalid completion") from error
    if choice.get("finish_reason") in {"length", "content_filter", "tool_calls"} or not nonempty(answer):
        raise ValueError("model returned a truncated, filtered, or empty completion")
    return answer, payload.get("model")


def api_judge_completion(args, instructions, content, schema):
    return chat(args, [
        {"role": "system", "content": instructions},
        {"role": "user", "content": content},
    ], schema)


def expert_packet(case, response):
    return {
        **identity(case, response),
        "conversation": case["conversation"],
        "response": response,
        "rubric": rubric_text(case),
        "labels": [{"id": item["id"], "met": None, "evidence": ""} for item in case["rubric"]],
    }


def write_jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    # Publish the complete file without replacing an existing run, even if another process races us.
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8") as temp:
        for row in rows:
            temp.write(json.dumps(row, ensure_ascii=False) + "\n")
        temp.flush()
        os.link(temp.name, path)


def execute(args):
    cases = load_cases(args.cases)
    if args.command == "validate":
        return {"cases": len(cases), "ready": sum(case["status"] == "ready" for case in cases.values()),
                "criteria": sum(len(case["rubric"]) for case in cases.values())}
    if not args.include_drafts:
        cases = {key: case for key, case in cases.items() if case["status"] == "ready"}
    if not cases:
        raise ValueError("no ready cases; use --include-drafts for development runs")

    if args.command != "generate":
        responses = load_responses(args.responses, cases)
    if args.command == "judge":
        backend = "chat_completions" if args.api_base else "codex"
        complete = (partial(api_judge_completion, args) if args.api_base
                    else partial(codex_completion, args.model))
    if args.command in {"generate", "judge", "packet"}:
        if args.output.exists():
            raise ValueError(f"output already exists: {args.output}")
        rows = []
        for case_id, case in cases.items():
            try:
                if args.command == "generate":
                    if args.api_base:
                        response, model = chat(args, case["conversation"])
                    else:
                        response, model = codex_answer(args.model, case["conversation"])
                    row = {**identity(case, response), "response": response,
                           "requested_model": args.model, "reported_model": model}
                elif args.command == "judge":
                    row = judge_case(case, responses[case_id]["response"], args.model, backend, complete)
                else:
                    row = expert_packet(case, responses[case_id]["response"])
            except (ValueError, OSError) as error:
                raise ValueError(f"{case_id}: {error}") from error
            rows.append(row)
        write_jsonl(args.output, rows)
        return {"cases": len(rows), "output": str(args.output)}

    labels = load_labels(args.labels, cases, responses)
    if args.command == "score":
        return summarize(cases, labels)
    experts = {str(path): load_labels(path, cases, responses) for path in args.expert}
    return {
        "judge_vs_expert": {name: agreement(cases, labels, expert) for name, expert in experts.items()},
        "expert_vs_expert": [
            {"left": left, "reference": right, **agreement(cases, experts[left], experts[right])}
            for left, right in combinations(experts, 2)
        ],
    }


def main():
    parser = argparse.ArgumentParser(prog="python3 -m sexedbench")
    parser.add_argument("--cases", type=Path, default=Path("cases"), help="directory of case JSON files")
    parser.add_argument("--include-drafts", action="store_true", help="include draft cases in a development run")
    commands = parser.add_subparsers(dest="command", required=True)
    descriptions = {
        "validate": "validate case files and count criteria",
        "generate": "generate a candidate response to each case",
        "judge": "label candidate responses using an LLM",
        "packet": "export a blank, blinded expert annotation packet",
        "score": "compute weighted case and theme scores from labels",
        "compare": "compare judge and independent expert labels",
    }
    for name, description in descriptions.items():
        command = commands.add_parser(name, help=description)
        if name in {"judge", "packet", "score", "compare"}:
            command.add_argument("--responses", type=Path, required=True)
        if name in {"generate", "judge", "packet"}:
            command.add_argument("--output", type=Path, required=True)
        if name in {"generate", "judge"}:
            command.add_argument("--api-base",
                                 help="Chat Completions API base URL, including its prefix (default: local Codex)")
            default_model = "gpt-6.2-sol" if name == "judge" else "Codex CLI model"
            command.add_argument("--model", help=f"model ID (local default: {default_model})")
        if name in {"score", "compare"}:
            command.add_argument("--labels", type=Path, required=True)
        if name == "compare":
            command.add_argument("--expert", action="append", type=Path, required=True, help="repeat for each reviewer")
    args = parser.parse_args()
    if args.command in {"generate", "judge"} and args.api_base and not args.model:
        parser.error(f"{args.command} --api-base requires --model")
    if args.command == "judge" and args.model is None:
        args.model = "gpt-6.2-sol"
    try:
        print(json.dumps(execute(args), indent=2))
    except (ValueError, OSError) as error:
        print(f"sexedbench: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
