# JD questions

Thirty draft SexEdBench cases sourced from Go Ask Alice!, published by Alice! Health Promotion at Columbia Health. Each case has a one- to five-word title and a `source_url` that opens the complete published reader question and answer.

The `question` field is a verbatim reader excerpt. The `brief` supplies context from the original submission. The harness presents both together. The `reference_answer` is a summary of the published answer. Where a source page has multiple submissions, the case identifies the reader being assessed.

Every rubric criterion links to a word range in the source. Answer block numbers count paragraphs, headings, and list items starting with the answer’s greeting. Indexed source lines use the search snapshot’s numbering and include a section label for finding the passage on the live page. The criterion weights are proposed.

Open [the viewer](../../viewer/index.html) and choose this folder under **Load questions**. To validate the cases with the benchmark harness, run:

```sh
python3 -m sexedbench --cases cases/jd --include-drafts validate
```
