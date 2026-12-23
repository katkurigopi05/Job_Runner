# Setting up Jobrunner

Two commands tell you where you are at any time. Neither changes anything.

| I want to know | Command |
|---|---|
| which first-run steps are done, and the next command | `jobrunner setup` |
| whether `.env` has a mistake in it | `jobrunner settings --check` |
| which settings I changed from the defaults | `jobrunner settings` |
| whether this computer can still do everything | `jobrunner doctor` |

`make install` puts the command at `.venv/bin/jobrunner`. Type that path, or run
`source .venv/bin/activate` first. None of them prints a setting's value.

## What you need

| | Version | Where it is set |
|---|---|---|
| Python | 3.12 | `pyproject.toml` |
| PostgreSQL with pgvector | 16, from Docker | `docker-compose.yml` |
| Docker with Compose | any current one | |
| Node.js and npm | 22, the one CI uses; Next.js here is 15.5.31 | `apps/web/package.json` |
| Pango | any current one | the résumé PDF needs it |

On macOS:

```bash
brew install pango cairo gdk-pixbuf libffi
```

On Debian or Ubuntu:

```bash
sudo apt-get install libpango-1.0-0 libpangoft2-1.0-0
```

## First run

From the project folder:

```bash
cp .env.example .env
make install
.venv/bin/playwright install chromium
make nltk-data
make web-install
make up
make migrate
make vault-key
```

Put what `make vault-key` prints after `VAULT_KEY=` in `.env`, on that one line.
Keep a copy in a password manager: backups never hold it, and the saved job-site
passwords cannot be read without it.

Then see what is left:

```bash
.venv/bin/jobrunner setup
```

### Your profile

Start the API and leave it running:

```bash
make api
```

In another terminal, send your name, then your profile. Put the `id` from the
first answer where the second says `CANDIDATE_ID`. Write the work authorization
exactly as it should appear on a form.

```bash
curl -sS -X POST http://127.0.0.1:8000/candidates \
  -H 'Content-Type: application/json' \
  -d '{"name": "Your Name", "email": "you@example.com"}'
curl -sS -X POST http://127.0.0.1:8000/profiles \
  -H 'Content-Type: application/json' \
  -d '{"candidate_id": "CANDIDATE_ID", "label": "Primary", "phone": "+1 555 555 0100", "location": "San Francisco, CA", "work_auth": "YOUR EXACT ANSWER", "needs_sponsorship": false}'
```

### Your résumé

```bash
make web
```

Open `http://localhost:3001/resumes` and upload a PDF, DOCX, TXT or Markdown file
with real text in it, not a scan.

### Your first search

`make crawl` only asks for the search. The worker does it, so start the worker in
a terminal of its own:

```bash
make worker
```

```bash
make crawl
jobrunner status
jobrunner shortlist
```

## Backing up

```bash
make backup
make backup vault=1
```

The first saves the database, résumés and receipts. The second also saves the job-site
passwords, still encrypted. Each backup is a new folder under `~/jobrunner-backups`,
or under `BACKUP_ROOT` if you set it.

### Checking a backup

```bash
make backup-verify dir=$HOME/jobrunner-backups/jobrunner-20260914T180000Z
```

This restores into a temporary database and folder, compares them with what was
saved, then deletes both. It never touches your real data. It ends with
`VERIFIED` or `NOT VERIFIED`.

### Restoring

Do this on a new computer, or with an empty database. It adds to the database it
is given and does not empty it first.

1. Do the first run above as far as `make up`. Stop before `make migrate`: the
   backup brings its own tables.
2. Load the database, copy the files back, and bring the tables up to date:

```bash
B=$HOME/jobrunner-backups/jobrunner-20260914T180000Z
docker exec -i jobrunner-postgres pg_restore -U jobrunner --no-owner --exit-on-error --dbname jobrunner < $B/database.dump
mkdir -p storage
cp -R $B/artifacts/. storage/
make migrate
```

3. If the backup has a `vault` folder, copy its files too:

```bash
mkdir -p .secrets
cp -R $B/vault/. .secrets/
```

4. Put your original `VAULT_KEY` in `.env`. Do not make a new one: it cannot read
   the saved passwords.
5. Run `jobrunner setup`.

## Updating

Back up first. Stop the API, the worker and the dashboard, then:

```bash
make backup
git pull
make install
make web-install
make up
make migrate
jobrunner settings --check
jobrunner doctor
```

`jobrunner settings --check` finds a setting that was renamed or removed.

## When something goes wrong

| What you see | What to do |
|---|---|
| `jobrunner: command not found` | Run `make install`, then use `.venv/bin/jobrunner`. |
| The database does not answer | Run `make up`. If it is already running, the port in `DATABASE_URL` differs from the one Docker publishes: 5432, unless a `docker-compose.override.yml` changes it. |
| Docker says port 5432 is already in use | Another database has it. Publish another port in `docker-compose.override.yml`, keep `127.0.0.1:` in front of it, and put the same port in `DATABASE_URL`. |
| The migrations are behind | Run `make migrate`. |
| `These settings are not valid` | Run `jobrunner settings --check`. It says what each one allows. |
| A setting has no effect | Run `jobrunner settings --check`: the name may be misspelled, or set twice. A value set in the shell wins over `.env`. |
| The vault key does not read the saved passwords | Put the original key back. Do not make a new one. |
| Chromium is not installed | Run `.venv/bin/playwright install chromium`. |
| The PDF check fails, or Python stops without a message | Install Pango, as above. |
| `next: command not found` | Run `make web-install`. |
| A search was asked for and nothing arrives | `make worker` has to be running. `jobrunner status` shows whether it is. |
| A tailored résumé has no real wording in it | `LLM_PROVIDER` is still `stub`, which returns sample text. Set it to `ollama`. |
