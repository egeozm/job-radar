# Job Radar

Four times a day, Job Radar looks for new **AI/ML, data science/analyst and software jobs**: **internships and graduate roles in the Netherlands** and **junior roles in Turkey** (İzmir or remote). It scores each one against your CV with Claude, writes a tailored cover letter for the best matches, and sends everything to you on **Telegram** with a **⚡ Quick apply** button.

| | Netherlands | Turkey |
|---|---|---|
| Posting language | English only (Dutch postings and "Dutch required" are dropped) | English or Turkish |
| Level | Internships (incl. graduation/thesis) and graduate roles (graduate, new grad, traineeship) | Junior only |
| Location | Anywhere in NL | On-site/hybrid only in İzmir; elsewhere fully remote only |
| Experience asked | ≤ 2 years | ≤ 2 years |
| Cover letter | English | Same language as the posting |

## What arrives on Telegram

- **Top match (score ≥ 72):** one card per job, followed by the letter text and the PDF.
  - The card shows the score and its breakdown, why the job fits, matched and missing skills, red flags, posting age, source, an IND-sponsor badge for NL jobs, and 3 CV tips.
  - The letter text comes as its own message, so long-press → Copy gives you just the letter.
  - Buttons: **⚡ Quick apply** · ✅ Applied · 👍 · 👎
- **Good matches (55–71):** one list. Each row has ⚡ Apply, ✍️ Letter (the letter arrives on the next run) and 👎.
- **Summary:** jobs fetched per source, what was sent, source problems, and Claude spend for the run and the month.

**⚡ Quick apply** opens the application form directly. It prefers the company's own form (Greenhouse, Lever, Ashby, SmartRecruiters, Recruitee, Workable, Workday), then the company site, then LinkedIn, then the job board. It never submits anything for you.

Your 👍 / 👎 / ✅ taps are read at the start of the next run. They go into the scoring prompt as calibration, so the ranking learns your taste.

## How it works

```
collect ─► dedupe ─► free filters ─► full text ─► pre-rank ─► Claude score ─► country gate ─► letters + PDF ─► Telegram
```

- **Sources**
  - LinkedIn: guest search with LinkedIn's experience filter.
  - Indeed and Glassdoor, through JobSpy.
  - About 45 company career boards (`config/companies.yaml`).
  - Optional, each needs a key: Adzuna (NL), Jooble (NL+TR), Kariyer.net via Apify. (Google Jobs via SerpAPI is built in but off: it has no NL or Turkey results.)
- **Free filters:**
  - The country is resolved from cities and aliases.
  - The title must match a role family, with excludes such as senior, medior, lead, manager, and in Turkey internships. In the Netherlands the title must say it's an internship (intern, internship, stage, afstudeer, thesis, graduation project).
  - The posting language is detected.
  - Dutch-required and "N+ years" checks.
  - Turkey: jobs clearly based in another city with no mention of remote work are dropped. LinkedIn is searched in İzmir, plus all of Turkey with its Remote filter.
  - Postings older than 14 days are dropped.
- **Score:** Haiku 5.5 (effort medium) rates four sub-scores, combined with weights:
  - skills 40%
  - level 25%
  - role 20%
  - logistics 15%

  Then it is adjusted: −15 if you need sponsorship and the NL employer is not an IND recognised sponsor, +5 for a dream company, +3 if posted in the last 24h. Claude also extracts the facts used by the **country gate** (language, level, years, Dutch required, work mode and office city), so nothing outside your rules is ever sent.
- **Letters:** every claim about you must quote your CV, and code checks each quote. A letter with a claim that cannot be matched is regenerated once, then flagged ❗ on the card.

## Setup (one time)

```bash
brew install uv
cd job-radar && uv sync
cp .env.example .env        # then fill in the keys (see below)
```

1. **Anthropic API key:** from console.anthropic.com, set `ANTHROPIC_API_KEY`. This is billed separately from a Claude subscription.
2. **Telegram bot:**
   - In Telegram, talk to **@BotFather**, send `/newbot` and set `TELEGRAM_BOT_TOKEN`.
   - Send `/start` to your new bot, then run:
     ```bash
     uv run job-radar telegram-setup     # saves TELEGRAM_CHAT_ID and sends a test message
     ```
3. **Optional sources** (each is skipped without its key):
   - **Adzuna:** developer.adzuna.com, gives `ADZUNA_APP_ID` and `ADZUNA_APP_KEY`.
   - **Jooble:** one key per country site: request `JOOBLE_KEY_NL` at nl.jooble.org/api/about and `JOOBLE_KEY_TR` at tr.jooble.org/api/about. A key from jooble.org only covers the US/global index.
   - **SerpAPI:** serpapi.com, `SERPAPI_KEY`. Off by default: Google for Jobs returns nothing for the Netherlands and SerpAPI doesn't support Turkey.
   - **Apify:** apify.com, `APIFY_TOKEN`, for Kariyer.net. About $1.5 per 1,000 jobs, usually within the free credit.
4. **Your profile:**
   ```bash
   uv run job-radar init --cv ~/path/to/your-cv.pdf
   ```
   Then open `profile/profile.yaml` and fill the **REVIEW** fields: NL sponsorship, preferred cities, internship availability, start date, and dream/avoid companies. Scoring and letters use only this file, so keep it truthful.
5. **Check and try:**
   ```bash
   uv run job-radar doctor                   # every key and source: OK / FAIL / skipped
   uv run job-radar run --dry-run --limit 10 # real fetch, ~10 Claude calls (< ~$0.30), prints instead of sending
   uv run job-radar run                      # the real thing → Telegram
   ```

## Deploy (Google Cloud Run)

Job Radar runs as a **Cloud Run job** in project `thermal-cathode-514316-e9` (region `us-central1`). **Cloud Scheduler** starts it at **07:37, 11:37, 15:37 and 19:37 Amsterdam time** (the time zone is set on the scheduler, so summer time is handled). It fits in Google Cloud's free tier, and a €1 budget alert emails you if anything ever costs money.

| Piece | Where |
|---|---|
| Container | `Dockerfile` + `deploy/run.sh`, built with Cloud Build into Artifact Registry `job-radar` |
| Keys | Secret Manager `job-radar-env` (your `.env` file) |
| Profile | Secret Manager `job-radar-profile` (`profile/profile.yaml`) |
| Job history | `gs://thermal-cathode-514316-e9-job-radar-state/jobs.db`, copied in and out by `deploy/run.sh` |
| Identity | Service account `job-radar-runner` (reads the two secrets, writes the bucket, starts the job) |
| Schedule | Cloud Scheduler `job-radar-hunt` |
| Instant taps | Cloud Run service `job-radar-taps` (Telegram webhook, see below) |

`.gcloudignore` uploads only code and config to Cloud Build, never `.env`, `profile/`, `data/` or `out/`.

```bash
# After changing code or config: rebuild (~2 min), then point the job and the tap endpoint at it
# (Cloud Run pins the exact image it was given, so a rebuild alone changes nothing).
IMG=us-central1-docker.pkg.dev/thermal-cathode-514316-e9/job-radar/job-radar:latest
gcloud builds submit --region=us-central1 --tag $IMG
gcloud run jobs update job-radar --region=us-central1 --image=$IMG
gcloud run services update job-radar-taps --region=us-central1 --image=$IMG

# After changing .env or profile/profile.yaml: add a new secret version
gcloud secrets versions add job-radar-env --data-file=.env
gcloud secrets versions add job-radar-profile --data-file=profile/profile.yaml
gcloud run services update job-radar-taps --region=us-central1   # picks up the new secrets

# Run once now / see recent runs / read logs
gcloud run jobs execute job-radar --region=us-central1
gcloud run jobs executions list --job=job-radar --region=us-central1
gcloud logging read 'resource.type="cloud_run_job"' --freshness=1d --format="value(textPayload)"

# Pause or resume the schedule
gcloud scheduler jobs pause job-radar-hunt --location=us-central1
gcloud scheduler jobs resume job-radar-hunt --location=us-central1
```

Kariyer.net (paid per result) runs only twice a day, and Jooble at most every 3 hours.

### Instant button taps

Telegram sends every button tap straight to the `job-radar-taps` service (`job-radar serve`, see `src/job_radar/instant.py`):

- **✍️ Letter:** the cover letter is written and sent right away as a card with the letter and its PDF (about a minute).
- **✅ / 👍 / 👎:** acknowledged at once, and the button gets a ✔.

Each tap is saved as a JSON file in the bucket's `inbox/` folder. The next scheduled run records those in `jobs.db` (feedback, letters, Claude spend) and then deletes them. The service only reads a copy of `jobs.db`, so it never clashes with a run. Requests must carry `TELEGRAM_WEBHOOK_SECRET` (in `.env`), which Telegram sends with each tap.

```bash
uv run job-radar webhook https://job-radar-taps-815872976613.us-central1.run.app/   # taps → endpoint
uv run job-radar webhook                                                          # off: runs poll taps again
```

While the webhook is on, `job-radar telegram-setup` can't read messages; switch it off first.

### GitHub Actions (old setup, disabled)

`.github/workflows/hunt.yml` used to run the schedule, but GitHub dropped or queued too many scheduled runs. It is disabled on GitHub and has no schedule left. Don't re-enable it while Cloud Scheduler is on: its `state` branch is no longer updated, so it would re-send jobs you already got.

## Configuration

- **`config/settings.yaml`:** country rules, role titles (EN/TR), excluded titles, thresholds (top 72 / digest 55, 40 jobs scored and 8 letters per run), score weights, models and effort, the monthly budget, and sources on/off.
- **`config/companies.yaml`:** employers whose own career boards are searched.
  - Add one with `name` and `countries` (and ideally `careers_url`), then run `uv run job-radar discover-ats`.
  - Add `dream: true` for a small bonus.
- **Budget guard:** letters pause at 85% of `monthly_budget_usd` (default $40) and scoring at 100%. The Telegram summary tells you when that happens.

## Commands

| command | what it does |
|---|---|
| `job-radar init --cv FILE` | draft `profile/profile.yaml` from your CV |
| `job-radar run [--dry-run] [--limit N] [--sources a,b] [--no-letters]` | one hunt |
| `job-radar doctor` | check settings, profile, keys and every source |
| `job-radar telegram-setup` | find your chat id, save it, send a test message |
| `job-radar discover-ats [--seed] [--all]` | find each employer's job board |
| `job-radar serve` · `job-radar webhook [url]` | instant-tap endpoint (Cloud Run) and pointing Telegram at it |
| `job-radar sync-profile` | upload your profile to GitHub secrets (old setup; on Google Cloud use `gcloud secrets versions add`) |
| `job-radar stats` | funnel, recent runs, spend, your taps |

## Cost

- **Scoring with Claude Haiku 5.5:** under $0.001 per job, so about $1 a month.
- **Letters with Claude Opus 5.5:** about $0.10 each. At 4–6 letters a day that is roughly **$12–18/month**.
- **Budget guard:** caps the total at $40 a month.
- **Everything else** stays within free tiers.

Opus scoring is more generous and nuanced, at about $0.03 per job. To switch back, set `score_model: claude-opus-5-5` and restore the thresholds to 75/60.

## Caveats

- **Scraping:** LinkedIn, Indeed and Glassdoor are scraped without login, so your accounts are not at risk. It is against their terms; volume is low and each source can be turned off in settings. Cloud IPs sometimes get rate-limited; that source is then skipped and reported in the summary.
- **Kariyer.net:** it has no API and blocks plain scraping, so it is reached only through the optional Apify actor.
- **Fallbacks:** Anthropic's server-side refusal fallback is enabled for the letter model (Opus). If Claude declines, the request is retried on a fallback model. Haiku has no server-side fallback.
- **Your data:** your CV and profile are never committed. They live in `profile/` (git-ignored) and in the `PROFILE_YAML` secret.
