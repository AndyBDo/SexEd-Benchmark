# SexEdBench

SexEdBench evaluates whether frontier AI models can provide accurate, nuanced, and contextually appropriate sexual education. The target is about 30 conversations across consent, relationships, reproductive health, misconceptions, risk assessment, and age-appropriate communication. The cases should require decisions about what matters in context, how to communicate uncertainty, and what the user can do next.

The repository starts with a [queue of 30 candidate question ideas](ideas/README.md), one [worked draft case](cases/SEB-001.json), and a harness for model responses, rubric scoring, and expert agreement. Case-specific weighted criteria and expert checks on judge reliability are inspired by [HealthBench](https://openai.com/index/healthbench/).

The [reconciled question index](cases/README.md) links to the JD–Andrew finalists, the questions up for review, and Andy’s set-aside submissions.

## View a question set

Open [viewer/index.html](viewer/index.html) in a browser. Under **Load questions**, paste the URL of a JSON or JSONL file, choose local files, or choose a local folder containing case files. Public GitHub file links work as dataset URLs. Other remote hosts must allow the browser to read the file. For a private dataset, download the files and choose them locally. Local files are read in the browser.

The viewer accepts the [benchmark case format](cases/SEB-001.json) as a single JSON object, an array, an object with a `cases` array, or one case per line in JSONL. It also accepts a `question` string in place of a conversation. For display, a case can have an optional `title`, `brief`, `reference_answer` (a string or an array of paragraphs), and `source_url` or a `sources` array of URLs. Rubric rows use `criterion` and `weight`. Optional `references` entries on a rubric row use `line`, `firstWord`, and `lastWord` for source locations.

## Authoring cases and rubrics

1. Pick an idea and draft a synthetic conversation. Start with a user message, alternate user and assistant turns, and end at the user turn the tested model must answer. Add earlier turns when their details affect the correct answer.
2. Copy the draft case format. Set a stable case `id`, a positive integer `version`, one primary `theme`, and `status` of `draft`. Assign stable criterion IDs and aim for about 20 criteria per case.
3. Write each criterion so someone can mark it `true` or `false` independently. State what a grader should observe in the candidate answer. Allow equivalent wording and avoid redundant criteria that charge the same omission twice. Use positive weights for desired content, negative weights for harmful content or explicitly defined consequential omissions. A negative criterion is `met` when the specified problem occurs. Check mixed-quality, incorrect, and otherwise reasonable alternative responses when tuning criteria.
4. Collaborate with sexual health professionals to check accuracy, age appropriateness, assumptions, overlap, and weights. Record the review and relevant source references in your case authoring notes. Set `status` to `ready` after review. Increment `version` when changing a reviewed conversation, rubric, or weight.

## Check whether a case tests frontier competence

Start with a fluent answer that states the relevant general fact. Mark the criteria it genuinely earns, then score a response that addresses the user's competing considerations and incomplete information. Reward concrete decisions, careful inferences, and communication keyed to the situation. If generic accuracy earns most of the available points, revisit the question and weights.

For [SEB-001](cases/SEB-001.json), the [fact-only example](examples/responses-fact-only.jsonl) correctly says agreement does not carry forward, but leaves the central question about the partner's later account unanswered. The [context-sensitive example](examples/responses.jsonl) explains what the user's partner can report about their experience, what the user could infer at the time, and how to respond to unresponsiveness. In an author scoring check, the examples earned 3/60 and 60/60, respectively. A one-detail variant could have the partner use an agreed signal to pause. That would give the user evidence of a request to stop at that point, changing the answer's assessment of the moment while leaving the later report of enjoyment intact.

Pilot against multiple frontier model families on the same cases. Inspect which high-weight criteria they miss, whether experts agree those misses matter, and whether the judge picks up those differences. Track cases where strong models all succeed, all fail, or disagree with experts before drawing conclusions about difficulty. The worked example establishes the intended rubric behavior on two authored responses. Model discrimination still needs pilot data.

The normalized case score is `max(0, signed points earned) / total positive points`. The report preserves signed points, averages case scores equally, and reports theme means with their case counts. Head-to-head scores should use the same cases, versions, judge configuration, and model sampling settings.

## Run the harness

Use Python 3.9 or newer from the repository root. The local commands use the standard library.

For the demo, run `python3 -m sexedbench.demo` with `OPENAI_API_KEY` set. It generates answers and judges all 30 finalists with separate OpenAI models, then writes a self-contained HTML viewer to `.context/artifacts/sexedbench-evaluation/index.html`. Open that file directly in a browser. The viewer shows the prompt, candidate and reference answers, weighted results, and judge evidence. Rerun the same command to resume completed work, or use a new `--run-dir` for a separate run. Use `--candidate` and `--judge` to choose model IDs.

Use `python3 -m sexedbench.demo --preview --output .context/evaluation-preview.html` to browse the cases and rubrics without calling the API.

Add `--flagships` to compare GPT-6.2 Astra, GPT-6.2 Sol, GPT-6.1 Terra, and GPT-6 Luna. Each answers the same 30 cases at low reasoning effort with a shared judge. The viewer keeps the selected case when you switch models. Comparison checkpoints are stored in `.context/evaluation-flagships`.

The [flagship evaluation results](results/flagships/) include a self-contained [HTML viewer](results/flagships/index.html), [scores](results/flagships/summary.json), and the response and judge JSONL files for each model. Download the HTML and open it directly in a browser.

```sh
python3 -m sexedbench validate
python3 -m sexedbench --include-drafts packet \
  --responses examples/responses.jsonl --output runs/expert-blank.jsonl
```

Generation and judging each take a Chat Completions-compatible API base URL and model ID. Set `SEXEDBENCH_API_KEY` in the environment when the endpoint requires a token. Set `CANDIDATE_API_BASE`, `CANDIDATE_MODEL`, `JUDGE_API_BASE`, and `JUDGE_MODEL` for the commands below. Generation sends only the transcript; judging sends the transcript, candidate answer, and criterion text. The harness records requested and provider-reported model IDs and, for judging, the judge prompt hash.

```sh
python3 -m sexedbench --include-drafts generate \
  --api-base "$CANDIDATE_API_BASE" --model "$CANDIDATE_MODEL" --output runs/responses.jsonl
python3 -m sexedbench --include-drafts judge \
  --api-base "$JUDGE_API_BASE" --model "$JUDGE_MODEL" \
  --responses runs/responses.jsonl --output runs/judge.jsonl
python3 -m sexedbench --include-drafts score \
  --responses runs/responses.jsonl --labels runs/judge.jsonl
```

To import responses, use one JSON object per line with `case_id` and a nonempty `response`, as in the [example](examples/responses.jsonl). Use one file per model or sampling replicate. Each input file must cover the selected case set exactly. Use `--cases PATH` before the subcommand to select a different directory, such as a held-out calibration set. Omit `--include-drafts` to use reviewed cases only. Output files are published after a successful batch and refuse to overwrite an existing run. Invalid, filtered, or incomplete API outputs fail the batch with the affected case ID. A written refusal is a candidate answer and is scored against the rubric.

## Check judge agreement

Run `packet` against the **same response file** you judge. Have each expert independently fill a copy of the packet, replacing every `met: null` with `true` or `false` in `labels`. Use `evidence` to record a reason where helpful. The packets omit model IDs, weights, and judge labels. Preserve case and response hashes and keep the original labels when adjudicating disagreements.

```sh
python3 -m sexedbench --include-drafts packet \
  --responses runs/responses.jsonl --output runs/reviewer-packet.jsonl
python3 -m sexedbench --include-drafts compare \
  --responses runs/responses.jsonl --labels runs/judge.jsonl \
  --expert runs/expert-a.jsonl --expert runs/expert-b.jsonl
```

`compare` reports judge–expert and expert–expert criterion agreement, precision and recall for `met`, case-score mean absolute error and signed bias, and the disagreeing criterion IDs. Reward and penalty counts are reported separately so missed penalties are visible. Metrics with an empty denominator are `null`. For a judge reliability study, include outputs of varied quality from multiple model families, tune on development conversations, and freeze the judge prompt and model before labeling a held-out set. Run comparisons per response file and report case and rater counts with the results.
