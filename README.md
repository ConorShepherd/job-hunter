# job-hunter

Personal job alert tool. Searches Adzuna (and optionally Google Jobs) by title/salary/location, and can turn a CV PDF into search criteria and a ranked shortlist via Claude, GPT or Gemini.

See [ARCHITECTURE.md](ARCHITECTURE.md) for how it's built, what each piece does, what costs money, and the reasoning behind the caching/distance/profile design.

## Setup

```bash
pip install -r requirements.txt
cp .env.example .env
```

Fill in `.env`:

- `ADZUNA_APP_ID` / `ADZUNA_APP_KEY` — free at [developer.adzuna.com](https://developer.adzuna.com/). CV search needs at least one job board, so these are optional if you set `SERPAPI_API_KEY`.
- `ANTHROPIC_API_KEY` — from [console.anthropic.com](https://console.anthropic.com) (Settings → API Keys). This is a separate, pay-as-you-go product from a Claude Pro/Max subscription.
- `OPENAI_API_KEY` or `GEMINI_API_KEY` — use either instead of `ANTHROPIC_API_KEY`. If several are set, the first of Anthropic, OpenAI and Google is used. For Gemini, use a project with billing on: Google's free tier can use your CV to improve its products, and isn't allowed for apps offered in the UK, EEA or Switzerland.
- `SERPAPI_API_KEY` — optional. From [serpapi.com](https://serpapi.com) (paid; small free tier). Adds Google Jobs, which aggregates many underlying boards in one query. Only your top few CV-derived titles are searched through this source (`GOOGLE_JOBS_MAX_TITLES` in `pipeline.py`) to protect the quota — see ARCHITECTURE.md.

Optionally set up a saved profile (commute radius, salary floor, excluded companies):

```bash
python setup_profile.py
```

## Usage

### Manual search

```bash
python adzuna_search.py --title "data engineer" --salary-min 120000 --location "Seattle, WA" --distance 25
python google_jobs_search.py --title "data engineer" --location London --distance 25
```

`--location`, `--salary-min`, and `--distance` are all optional. `--distance` is a search radius in miles around `--location` — without it, Adzuna defaults to tight, near-exact-area matching, so a nearby but non-identical location (e.g. a commutable city) may return nothing. `--country` (Adzuna only) defaults to `us` (also supports `gb`, `au`, `ca`, `de`, etc.).

### CV-driven search

Give it a CV PDF instead of a title. The AI infers candidate search titles, a suggested location, country, and salary floor from the CV; each title is searched against every source you have keys for (Adzuna and/or Google Jobs — the latter capped to your top few titles) and the results are deduped.

```bash
python find_jobs.py --cv resume.pdf
python find_jobs.py --cv resume.pdf --location "Austin, TX" --salary-min 150000 --json
python find_jobs.py --cv resume.pdf --score
```

Precedence for `--location` / `--salary-min` / `--country` / `--distance`: **explicit CLI flag > saved profile (`profile.json`) > CV-derived suggestion > built-in default**. If you've run `setup_profile.py`, its `excluded_companies` are filtered out of every result automatically.

Add `--score` to rank the deduped results by fit against the CV with a one-sentence rationale per listing — this also factors in your saved profile's commute/remote/relocation preferences if present.

CV extraction and job scoring are both cached (keyed on CV content and on `source:job_id` respectively) so repeat runs with the same CV skip redundant AI calls. Pass `--no-cache` to bypass both.

### HTML report

All three scripts (`adzuna_search.py`, `google_jobs_search.py`, `find_jobs.py`) support `--html` in place of the terminal dump — writes a single self-contained `results.html` (sortable columns, a filter box, clickable job links, and score/rationale when scoring is on) instead of printing:

```bash
python find_jobs.py --cv resume.pdf --score --html
python find_jobs.py --cv resume.pdf --score --html --html-output my_matches.html
```

Open the file in any browser — no server, no dependencies.

## Web app

`web_app.py` is a public version for other people. Each visitor enters their own Anthropic, Google or OpenAI key in the page. It searches Adzuna if the server has `ADZUNA_APP_ID` and `ADZUNA_APP_KEY` set, and Google Jobs if the visitor adds a SerpApi key, which is optional when Adzuna is set up. Keys and CVs are used in memory for one search, and never saved, logged or cached on the server. It ignores every other key in the server's environment.

All visitors share the Adzuna key, so the app caps its use per day, in total and per visitor (`adzuna_quota` in `web_app.py`). [Adzuna's terms](https://developer.adzuna.com/docs/terms_of_service) allow this on a free, public site as long as each of its listings carries the Adzuna label and link.

```bash
uvicorn web_app:app --reload     # then open http://localhost:8000
```

### Hosting

`render.yaml` sets it up on [Render](https://render.com): choose New, then Blueprint, and pick this repository. New versions go live only when you press "Manual Deploy" there. It uses Render's free plan, which sleeps after 15 idle minutes and takes about a minute to wake.

A static host such as GitHub Pages can't run it: SerpApi blocks requests made directly from a browser, so a server has to pass them on.

To use another service, build the `Dockerfile` anywhere that runs containers and provides HTTPS. It listens on `PORT` (8080 by default). The Adzuna key is its only secret, and is optional. Set it in the host's dashboard, never in this repository.

- **Always serve it over HTTPS.** Visitors send API keys to it.
- **Run one instance, with at least 512 MB of memory.** Rate limits are kept in memory, and reading a CV can use up to 256 MB.
- **Tell it how to identify visitors.** Hosting services put a proxy in front, so without this all visitors share one rate limit. Set `CLIENT_IP_HEADER` to a header that the proxy always overwrites, such as `CF-Connecting-IP` behind Cloudflare. Don't use `X-Forwarded-For`: visitors can add to it and dodge the limits.
- **Turn off request-body logging** in the host's proxy or monitoring tools, if they have it.

## MCP server

`mcp_server.py` exposes two tools over MCP: `search_adzuna_jobs` (single-title search) and `find_jobs_from_cv` (the full CV → titles → multi-source search → dedupe → score pipeline, with the same caching and profile behavior as the CLI). Pass `html_output="path.html"` to `find_jobs_from_cv` to also write the HTML report alongside the structured result.

Run it directly:

```bash
python mcp_server.py
```

To use it from Claude Desktop or Claude Code, add it as an MCP server, e.g. in `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "job-hunter": {
      "command": "python",
      "args": ["C:\\Users\\cshep\\source\\job-hunter\\mcp_server.py"]
    }
  }
}
```

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

All tests mock Adzuna/Google Jobs/AI providers — no live API calls or credentials required to run them.
