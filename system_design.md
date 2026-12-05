# TalentLens prototype · profile search with source evidence

Build the first demo with **Streamlit → FastAPI → DuckDB**. A scout enters “left-footed winger who creates chances with low crosses,” sets a minimum playing time, and opens a result to read the scouting note. Add **Sentence Transformers and Qdrant** when you want “low crosses” to retrieve a note that says “cut the ball back across goal.” Both versions use the same interface and API.

The repository supplies candidate profiles. This plan uses football for the player prototype and includes three fictional players so you can exercise the whole design. Use the real candidate data alongside them to test ingestion at scale. A player’s minutes, position, and match reports come from player data.

## Architecture

```mermaid
flowchart TD
    subgraph Build["Offline build"]
        J["Candidate and player JSONL"] --> I["Validate and map fields"]
        I --> D[("DuckDB profiles and evidence")]
        D -->|"Distinct passages"| E["Sentence Transformers"]
        E --> V[("Qdrant passage vectors")]
    end
    subgraph Serve["Interactive search"]
        U["Streamlit interface"] -->|"Search or open a profile"| A["FastAPI backend"]
        A --> R["Filter, retrieve and rank"]
        R -->|"Eligible profiles and source text"| D
        R -->|"Optional semantic search"| V
        R -->|"Ranked profiles and quotes"| A
    end
```

Run the interface and API as separate processes on one laptop. FastAPI owns a read-only connection to the published DuckDB file per request or worker, a shared encoder loaded at startup, and a client for Qdrant. The offline importer writes a new database file for each release. The UI calls only the API.

| Storage choice | What you can demo | When to use it |
| --- | --- | --- |
| DuckDB alone | Exact filters, keyword search over reports, profile details, and verbatim evidence | First working milestone. It also gives you a baseline for evaluating semantic search. |
| DuckDB + Qdrant | All of the above, plus paraphrase retrieval over reports or work history | Second milestone. DuckDB owns facts and source text. Qdrant can be rebuilt from those passages. |

## 1. Establish the input and identifiers

Run from the repository root. Use Python 3.11 or 3.12 in a virtual environment. Materialize `candidates.jsonl` with `git lfs pull` if the checkout contains a small LFS pointer. Create a local build directory and install the importer dependencies.

```bash
mkdir -p build
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

For a reproducible player example, save these three lines as `build/players.jsonl`. Each profile has one season total for the named season. If your source has multiple seasons per player, make one statistics row per `(player_id, season)` and apply both filters to that same row.

```jsonl
{"player_id":"PLY_001","position":"winger","foot":"left","season":"2025/26","minutes":1240,"reports":[{"match":"M08","text":"Beat the fullback twice and cut the ball back across goal for a teammate."}]}
{"player_id":"PLY_002","position":"winger","foot":"left","season":"2025/26","minutes":420,"reports":[{"match":"M11","text":"Created two chances with low crosses from the left."}]}
{"player_id":"PLY_003","position":"winger","foot":"right","season":"2025/26","minutes":1580,"reports":[{"match":"M12","text":"Delivered low crosses after carrying the ball down the right flank."}]}
```

| Concept | Candidate source | Player source |
| --- | --- | --- |
| Identity | `candidate_id` | `player_id` |
| Structured filters | `redrob_signals.preferred_work_mode`, `redrob_signals.notice_period_days` | `position`, `foot`, `season`, `minutes` |
| Searchable evidence | Each `career_history[i].description` | Each `reports[i].text` |
| Detail view | Original profile, skill claims, assessments, and roles | Original profile, season statistics, reports, and match references |

The current candidate file has **100,000 unique IDs, 300,171 role descriptions, and 44 distinct verbatim descriptions**. This dictates the data model. Store every occurrence with its owner and JSON path, but embed each distinct text once. Two profiles can share a vector and still have different eligibility or match references. A repeated description also limits how confidently the demo can distinguish individuals.

## 2. Load JSONL into DuckDB

Run the offline importer from the repository root. To build the database with both datasets, use the player fixture from section 1.

```bash
python import_profiles.py --candidates candidates.jsonl --players build/players.jsonl --output build/profiles-v1.duckdb
```

For a candidate-only build, omit `--players`. For a player-only build, pass only `--players build/players.jsonl`. Use a fresh output filename for each build.

The [candidate loader](./candidate_loader.py) reads one UTF-8 JSON object per physical line. It maps the top-level `redrob_signals` key to `Candidate_signals` on the parsed record and validates it against [candidate_schema.json](./candidate_schema.json), including date formats. It also accepts records that already use the schema spelling. A record containing both names is ambiguous and fails validation.

Each rejected candidate produces a diagnostic on stderr with the input filename, one-based line number, and reason. Schema errors include the field path. The loader keeps checking subsequent lines and reports duplicate candidate IDs with the first valid occurrence's line number. Any rejected line fails the build. The importer publishes the DuckDB file only after the transaction succeeds.

The `profiles.raw` column retains the original JSON. The `candidates` table takes `work_mode` and `notice_days` from the validated `Candidate_signals` object. The `evidence` table keeps each nonblank role description or player report with its owner, zero-based source path, verbatim text, and SHA-256 hash. Count missing filter fields and skipped blank reports when checking a release. A missing value fails any explicit filter on that field. Players with no report remain available for filter-only browsing.

**Import checkpoint.** Query the finished database to check the release counts.

```sql
SELECT kind, count(*) AS profiles FROM profiles GROUP BY kind ORDER BY kind;
SELECT kind, count(*) AS occurrences, count(DISTINCT text_key) AS unique_passages
FROM evidence GROUP BY kind ORDER BY kind;
```

With both supplied inputs, expect 100,000 candidates and 3 players. The evidence query should return `('candidate', 300171, 44)` and `('player', 3, 3)`. [DuckDB JSON loading](https://duckdb.org/docs/lts/data/json/loading_json) · [JSON extraction and array traversal](https://duckdb.org/docs/lts/data/json/json_functions)

## 3. Ship a DuckDB-only search first

The backend can answer a useful request now. The SQL below uses one player's season row for all four filters and returns the source path for each matching passage. Bind `["winger", "left", "2025/26", 900, "cut the ball back"]` with `db.execute(sql, params)`. The fixture returns `PLY_001` at `$.reports[0].text`. Changing only the phrase to `low crosses` gives zero exact matches. This is the baseline for the semantic demo.

```sql
SELECT p.profile_id, p.minutes, e.source_path, e.body
FROM players p
JOIN evidence e ON e.kind = 'player' AND e.profile_id = p.profile_id
WHERE p.position = ? AND p.foot = ? AND p.season = ? AND p.minutes >= ?
  AND contains(lower(e.body), lower(?))
ORDER BY p.profile_id, e.source_path;
```

For filter-only browsing, query `players` directly and sort by ID. For multiple reports, group matching rows by profile before applying the result limit. For candidates, use `candidates` for eligibility and `evidence.kind = 'candidate'` for passages. The README includes a second baseline using exact skill tags.

## 4. Build a Qdrant vector collection

1. **Start local services.** Install the Python client and encoder, then start Qdrant with a persistent Docker volume. The commands below create a local server reachable at `127.0.0.1:6333`. For repeat demos, record the resolved image digest and installed package versions with the build.

   ```bash
   python -m pip install 'qdrant-client>=1.14,<2' sentence-transformers
   docker run -d --name talentlens-qdrant -p 127.0.0.1:6333:6333 \
     -v talentlens_qdrant:/qdrant/storage qdrant/qdrant
   ```

2. **Choose the embedding unit.** Start with one role description or scouting note. Keep its exact original text in DuckDB. Use `sentence-transformers/all-MiniLM-L6-v2` for this English demo. It returns 384 numbers per passage. Check longer inputs against the tokenizer limit. For long reports, split at sentence boundaries and keep character offsets alongside the JSON path so the UI can quote the exact span. [Embedding model card](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2)
3. **Index distinct passages in batches.** Save the code below as `build/index_passages.py` and run `python build/index_passages.py` from the root. The model downloads on first use. Each point has a deterministic UUID derived from the passage hash and domain. Replaying a batch writes to the same IDs. The payload carries the join keys. Position and minutes stay in DuckDB because many players can share the same passage. [Qdrant local setup](https://qdrant.tech/documentation/quickstart/) · [Qdrant upsert semantics](https://api.qdrant.tech/api-reference/points/upsert-points)

```python
from uuid import NAMESPACE_URL, uuid5
import duckdb
from qdrant_client import QdrantClient, models
from sentence_transformers import SentenceTransformer

collection = "talentlens_passages_v1"
client = QdrantClient(url="http://127.0.0.1:6333")
encoder = SentenceTransformer("sentence-transformers/all-MiniLM-L6-v2")
if not client.collection_exists(collection):
    client.create_collection(
        collection_name=collection,
        vectors_config=models.VectorParams(size=384, distance=models.Distance.COSINE),
    )

with duckdb.connect("build/profiles-v1.duckdb", read_only=True) as db:
    rows = db.execute("SELECT DISTINCT kind, text_key, body FROM evidence ORDER BY kind, text_key")
    while batch := rows.fetchmany(64):
        vectors = encoder.encode([row[2] for row in batch], normalize_embeddings=True)
        points = []
        for (kind, key, _), vector in zip(batch, vectors):
            point_id = str(uuid5(NAMESPACE_URL, f"talentlens/{kind}/{key}"))
            points.append(models.PointStruct(
                id=point_id, vector=vector.tolist(), payload={"kind": kind, "text_key": key}
            ))
        client.upsert(collection_name=collection, points=points, wait=True)
print(client.count(collection_name=collection, exact=True).count)
```

4. **Publish a consistent pair.** Expect **47 vector points** for these inputs. Repeat the index run and confirm the count stays 47. Verify that every expected point ID exists and its payload matches DuckDB, then run the sample search. Record the input checksums, encoder revision, DuckDB filename, collection name, and counts in a small release manifest. Configure the API to open that pair together. If either the input or encoder changes, build a fresh file and collection under a new version. Switch the API after validation. This keeps removed passages and interrupted builds out of live results.

## 5. Implement the FastAPI retrieval path

Install `fastapi` and `uvicorn` for the API, and `streamlit` and `httpx` for the UI. Define the following contract before building either screen. These routes are proposed implementation work.

| Endpoint | Responsibility |
| --- | --- |
| `POST /search` | Accept one profile kind, confirmed structured filters, optional query, mode (`keyword` or `semantic`), and `limit` from 1 to 50. Return one card per profile with evidence and the actual mode used. |
| `GET /profiles/{kind}/{id}` | Fetch one source profile by its compound key. Return the full report or work history and the paths the UI can highlight. Return 404 for an unknown ID. |
| `GET /health` | Report the active release, DuckDB readiness, and semantic search availability. The UI can still offer keyword search while Qdrant is offline. |

**Example request**

```json
{"kind":"player","query":"creates chances with low crosses","filters":{"position":"winger","foot":"left","season":"2025/26","min_minutes":900},"mode":"semantic","limit":5}
```

**Example response shape.** This illustrates what the interface should render for the fixture. Acceptance of a semantic hit depends on the relevance threshold you measure.

```json
{"mode_used":"semantic","eligible_profiles":1,"results":[{"id":"PLY_001","position":"winger","foot":"left","season":"2025/26","minutes":1240,"evidence":[{"source_path":"$.reports[0].text","match":"M08","quote":"Beat the fullback twice and cut the ball back across goal for a teammate."}]}]}
```

Implement one request in this order:

1. **Validate and filter.** Use Pydantic models per profile kind. Bind allowed filters as SQL parameters. Require a season for a minutes threshold. Compute eligible IDs and their distinct passage keys in DuckDB. An empty query browses eligible profiles. An empty eligible set returns immediately.
2. **Retrieve evidence.** For a keyword request, match the literal phrase case-insensitively. For semantic search, encode the query once with the same encoder and normalization used in the build. Derive the Qdrant UUIDs from the eligible `(kind, text_key)` pairs. With only 44 candidate texts or three fixture reports, request scores for all eligible keys in one call.
3. **Restrict the vector query.** Pass `models.Filter(must=[models.HasIdCondition(has_id=ids)])` to `client.query_points` with the active collection, query vector, `query_filter`, `limit=len(ids)`, `with_payload=True`, and `search_params=models.SearchParams(exact=True)`. Skip the call when `ids` is empty. For larger fixtures, divide the keys into bounded batches, e.g. 256, and merge their scores before ranking. This exact approach makes a good correctness baseline. If a future player corpus has millions of distinct reports, benchmark a per-report index with filterable player metadata and approximate search. [Qdrant filtered queries](https://qdrant.tech/documentation/quickstart/) · [Point ID filters](https://qdrant.tech/documentation/search/filtering/)
4. **Rank profiles and attach quotes.** Join hit keys back to evidence **and the eligible profile IDs**. A hit on a shared note must never reintroduce an excluded player. Rank each profile by its highest passage similarity, count repeated passages once, and break ties by profile ID. Show up to two distinct source quotes. Calibrate a minimum similarity on labeled queries so an unrelated brief can return zero results. A similarity score measures text relevance. Display eligibility facts separately.
5. **Handle failure explicitly.** A database read failure returns 503. If the encoder or Qdrant is offline, run keyword search and return `mode_used: "keyword"` with a UI notice. Invalid filters return 422. A valid search with zero results returns 200 and an empty list.

## 6. Build the interface and demo it

| Screen | User action | Backend behavior |
| --- | --- | --- |
| Search | Choose Players or Candidates. Enter a phrase, confirm filters, and select Keyword or Semantic. | Changing the profile kind resets incompatible filters. Submit one `POST /search` per search. |
| Results | Scan position, season, minutes, and the strongest supporting quote. | Return the eligible count and up to `limit` unique profiles. Show the active mode, a loading indicator, an empty state, or a fallback notice as appropriate. |
| Profile detail | Click a quote to open the match or role that produced it. | Call the detail route, resolve the zero-based source path, and highlight the original passage and its context. |

Implement `api.py` with a FastAPI object named `app`, and `ui.py` with a Streamlit form that calls `http://127.0.0.1:8000`. After those files exist, run `uvicorn api:app --host 127.0.0.1 --port 8000` and `streamlit run ui.py` in separate terminals. A generative model is optional. The first demo can show exact source text directly.

## 7. Verify the prototype before the demo

| Test | Expected behavior |
| --- | --- |
| Filter-only search for left-footed wingers, season 2025/26, at least 900 minutes | Only `PLY_001` qualifies. A search for literal `low crosses` under those filters produces no keyword result. |
| Change minimum minutes to 400 and search for `low crosses` | Keyword mode now returns `PLY_002`. `PLY_003` still fails the foot filter. |
| Semantic search for `creates chances with low crosses` at 900 minutes | Evaluate whether `PLY_001` is surfaced with the cutback quote. Log its similarity and test unrelated queries before choosing a threshold. |
| Make two players share a report and exclude one with a filter | One vector represents the shared text. Only the eligible player appears. The quote matches that player’s JSON path character for character. |
| Queue the same import twice or interrupt a vector batch | The importer protects the existing build file. A retry against the same vector build preserves point IDs and count. Live search continues to use the published release. |
| Disable Qdrant during a demo | The same form still serves DuckDB keyword results and visibly identifies the fallback. |

**Build order.** First deliver the three-player search from form to source quote using DuckDB. Then add the encoder and Qdrant, demonstrate the cutback paraphrase, and rerun the same request in keyword mode. Finally load the candidate corpus and measure filter violations (target zero), quote resolution (target 100%), precision among the first five results against human labels, and warm p50/p95 search latency. Record actual timings on the demo laptop.
