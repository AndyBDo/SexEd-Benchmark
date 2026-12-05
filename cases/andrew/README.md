# Andrew questions

Thirty draft SexEdBench cases sourced from Go Ask Alice!, published by Alice! Health Promotion at Columbia Health.
Each case has a `source_url` that opens the published reader question and answer.

The `question` is the full reader submission without the "Dear Alice" greeting.
The `reference_answer` is the published answer, one paragraph per entry.
The rubric has one positive criterion for what a strong answer must do and one negative criterion for the tempting superficial answer.
The `note` explains why the question was selected.
The ten alternate questions and the curation data behind these cases are in [ideas/andrew](../../ideas/andrew/curated_all.json).

Open [the viewer](../../viewer/index.html) and choose this folder under **Load questions**. To validate the cases with the benchmark harness, run:

```sh
python3 -m sexedbench --cases cases/andrew --include-drafts validate
```
