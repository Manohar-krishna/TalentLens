# TalentLens

TalentLens helps a recruiter search 100,000 candidate profiles and see the evidence behind each potential match. A role can have several independent requirements. Someone might have built the right system, prefer remote work, and still need a longer notice period than the role allows. TalentLens aims to show those facts separately so a reviewer can make the shortlist.

**Project status.** This repository contains the candidate dataset, schema and the scripts along with the runnable Python search example below.

## Try a search

Suppose you need an engineer who has built retrieval-augmented generation (RAG) and semantic search systems, can work remotely, and has a notice period of 30 days or less. How many people would you miss if you searched only their skill tags?

From the repository root, use Python 3 and a shell such as Bash or Zsh. If your checkout contains a small Git LFS pointer in place of the dataset, install Git LFS and run `git lfs pull` first. The example reads one profile at a time and needs no Python packages or API keys.

```bash
python3 - <<'PY'
import json
import re

tag_matches = []
text_matches = []
with open("candidates.jsonl", encoding="utf-8") as profiles:
    for line in profiles:
        candidate = json.loads(line)
        signals = candidate["redrob_signals"]
        if signals["preferred_work_mode"] not in {"remote", "flexible"}:
            continue
        if signals["notice_period_days"] > 30:
            continue

        skills = {skill["name"].casefold() for skill in candidate["skills"]}
        history = " ".join(job["description"] for job in candidate["career_history"]).casefold()
        if {"rag", "vector search"} <= skills:
            tag_matches.append(candidate["candidate_id"])
        if re.search(r"\brag\b", history) and "semantic search" in history:
            text_matches.append(candidate["candidate_id"])

print("Both skill tags:", len(tag_matches), "| first:", tag_matches[:1])
print("Both terms in work history:", len(text_matches), "| first:", text_matches[:1])
print("Work-history matches missed by tags:", len(set(text_matches) - set(tag_matches)))
PY
```

On the included dataset, **188** profiles pass the tag search. **5** contain both terms somewhere in their work history, and the tag search misses all five. These counts describe the two search rules. A reviewer still needs to read the underlying passages to judge relevance.

| First result in file order | Evidence a reviewer can inspect |
| --- | --- |
| `CAND_0000121` · tag search | Lists both RAG and Vector Search. The two work-history entries describe mechanical product design and B2B marketing. Hands-on retrieval experience remains an open question. |
| `CAND_0007009` · work-history search | The first role description mentions implementing a RAG support chatbot. The third describes building semantic search over about 500,000 documents using sentence-transformers and FAISS. Neither requested tag appears in the skills list. |

## Dataset

[`candidates.jsonl`](./candidates.jsonl) contains one JSON object per line, keyed by `candidate_id`. The signal object is named `redrob_signals` in the records. The offline importer validates a parsed copy using the schema name `Candidate_signals`, keeps the original JSON in DuckDB, and reports rejected input lines. See the [offline import command](./SYSTEM_DESIGN.md#2-load-jsonl-into-duckdb).

| Record fields | What they can tell the reviewer |
| --- | --- |
| `profile`, `career_history[]` | Current title, total experience, past roles, dates, and descriptions of work. A role description can support a specific requirement. |
| `skills[]`, `redrob_signals.skill_assessment_scores` | Listed skills, proficiency, duration, and any recorded assessment for a named skill. A missing assessment leaves that question open. |
| `certifications[]`, `education[]`, `languages[]` | Credentials, fields of study, and language proficiency when the brief explicitly calls for them. |
| `redrob_signals` | Compare the role’s constraints with `preferred_work_mode`, `notice_period_days`, and `expected_salary_range_inr_lpa` (INR lakh per annum). |

## Proposed hackathon demo

**Build “show me the evidence.”** Let a judge enter the role brief above, inspect the two profiles side by side, and click a requirement to reveal the source passage. The most revealing moment is opening the chatbot description for the candidate the tag search missed.

| Component | Suggested stack | Job in the demo |
| --- | --- | --- |
| Brief and filters | Streamlit, an LLM, Pydantic, DuckDB | Have the LLM extract editable requirements, validate the fields with Pydantic, and query the records with DuckDB. Let the reviewer confirm whether “remote” includes “flexible” before searching. |
| Candidate retrieval | Sentence Transformers, FAISS | Precompute embeddings for role descriptions. Search those passages alongside exact skill matches, keep their candidate IDs and field paths, and admit candidates from either search. Apply the confirmed constraints before selecting the shortlist. |
| Evidence cards | An LLM with structured output, Python | For each requirement, return a quote and source path such as `career_history[2].description`. Verify that the quote appears at that path. Show “skill listed” or “needs follow-up” when the profile offers less evidence. |

**Three-minute walkthrough**

1. **Start with the baseline.** Run the tag search and open the first match. Ask which passage demonstrates hands-on RAG work.
2. **Reveal the work.** Run the same brief through the proposed AI search. Open the chatbot and semantic-search passages side by side. Keep skill claims, work evidence, and logistical constraints visible in separate columns.
3. **Change one constraint live.** Reduce the maximum notice period from 30 to 15 days. Both example candidates report 30 days. Show the updated results and the exact reason those two dropped out.

**How to judge the build.** Pool results from the tag baseline and AI search for a few role briefs. Have a teammate label each result against the written requirements without seeing which search retrieved it. Compare how many of each method’s first five results have supporting work evidence (precision@5), how often displayed quotes resolve to their source, and how long a query takes after indexing. Use candidate IDs in the demo and keep profile views, connection counts, and institution prestige out of the relevance criteria.
