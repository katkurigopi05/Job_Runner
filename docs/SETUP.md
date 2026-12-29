# Setting up Jobrunner

Two commands tell you where you are at any time. Neither changes anything.

| I want to know | Command |
|---|---|
| which first-run steps are done, and the next command | `jobrunner setup` |
| whether `.env` has a mistake in it | `jobrunner settings --check` |
| which settings I changed from the defaults | `jobrunner settings` |
| whether this computer can still do everything | `jobrunner doctor` |

`make install` puts the command at `.venv/bin/jobrunner`. Type that path, or run
`source .venv/bin/activate` first. Settings checks report line numbers and
known setting names. Database diagnostics can show the connection address
with the password removed.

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

Get the project:

```bash
git clone https://github.com/katkurigopi05/Job_Runner.git
```

It makes a folder named `Job_Runner`. Run everything below from inside it:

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

If port 5432, 8000 or 3001 is already in use on this computer, see the table at
the end before `make up`.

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

With the API still running, in another terminal:

```bash
make web
```

It builds the dashboard first, which can take a minute. Then open `http://localhost:3001/resumes` and upload a PDF, DOCX or TXT file with real
text in it, not a scan. A Markdown file is accepted too, but its `#` marks are
kept as text and appear in the résumé.

### A local model, if you want one

Everything above works without a model, and so does asking the assistant how many
jobs there are. Tailoring a résumé and the assistant's other answers need one.
Install [Ollama](https://ollama.com), start it with `ollama serve`, and in another
terminal run `ollama pull hf.co/unsloth/Qwen3-8B-GGUF:Q3_K_M` once.

For tailoring, also set `LLM_PROVIDER=ollama` in `.env` and restart the API and the
worker. The copied `.env` says `stub`, which returns sample text.

### Your first search

`make crawl` only asks for the search. The worker does it, so start the worker in
a terminal of its own:

```bash
make worker
```

```bash
make crawl
.venv/bin/jobrunner status
.venv/bin/jobrunner shortlist
```

Both `jobrunner` commands ask the API, so it has to be running. The search reads
real company job boards.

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

Do this on a new computer. It refuses to start if there is anything to overwrite.

1. Do the first run above as far as `make up`. Stop before `make migrate`: the
   backup brings its own tables.
2. Put your original `VAULT_KEY` in `.env`. Do not make a new one: it cannot read
   the saved passwords.
3. Change `B` to your backup's folder, and paste this in the project folder. If
   your `.env` names another database, storage or vault folder, change `DB`,
   `storage` or `.secrets` to match.

```bash
(
  set -eu
  B="$HOME/jobrunner-backups/jobrunner-20260914T180000Z"
  DB=jobrunner
  inside() { docker exec -i jobrunner-postgres "$@"; }

  ls "$B/database.dump" "$B/artifacts" > /dev/null
  tables=$(inside psql -U jobrunner -d "$DB" -XAtc \
    "select count(*) from pg_tables where schemaname not in ('pg_catalog', 'information_schema')")
  files=$(find storage .secrets -type f 2> /dev/null | head -n 1)
  if [ "$tables" != 0 ] || [ -n "$files" ]; then
    echo "Nothing was restored: the database, storage or .secrets is not empty."
    exit 1
  fi

  inside pg_restore -U jobrunner -d "$DB" --no-owner --single-transaction < "$B/database.dump"
  mkdir -p storage
  mkdir -p -m 700 .secrets
  cp -R "$B/artifacts/." storage/
  if [ -d "$B/vault" ]; then cp -R "$B/vault/." .secrets/; fi
  make migrate
)
```

It stops at the first error. If the database could not be loaded, it is left as
empty as it was, and no file has been copied.

4. Run `.venv/bin/jobrunner setup`.

## Updating

Back up first. Stop the API, the worker and the dashboard, then:

```bash
make backup
git pull
make install
make web-install
make up
make migrate
.venv/bin/jobrunner settings --check
.venv/bin/jobrunner doctor
```

`jobrunner settings --check` finds a setting that was renamed or removed.

## Stop

1. Press Ctrl+C in the terminal running the worker, then in the dashboard
   terminal, then in the API terminal. Wait for each shell prompt to return.
2. Run `make down` from the project folder. This stops the Compose services
   and keeps the database volume.

## Restart

Follow **Stop** first. Run each command from the project folder in this order:

1. `make up` starts the database.
2. `make api` starts the API. Leave it running in its own terminal. After an
   update, stop it with Ctrl-C and start it again.
3. `make worker` starts the worker in another terminal.
4. `make web` starts the dashboard in a third terminal.

## Uninstall

Run these steps from the project folder.

1. While the database is running, run `make backup vault=1`. If you already
   stopped it, run `make up` first. Wait for the backup to succeed. Keep the
   backup outside the folders you will delete, and save the original vault key
   in your password manager so you can restore the saved passwords.
2. Follow **Stop**.
3. **The following steps permanently delete local data.** Run
   `docker compose --profile grafana --profile redis down -v` to remove the
   Compose containers and volumes, including the PostgreSQL database volume
   and the Grafana volume if you used it.
4. Run `rm -rf -- .venv apps/web/node_modules apps/web/.next-dev storage .secrets`.
   This removes the Python environment, dashboard dependencies, the dashboard's
   compiled pages, local files such as résumés and receipts, and the encrypted
   vault files. First run installs the first two folders. Using the app or
   restoring a backup can create the others.
   If you configured separate storage or vault folders, use those paths for
   `storage` or `.secrets`.
5. If you stored the vault key in your OS keychain, open the keychain manager
   and delete the entry where you saved it. Run `rm -f -- .env` to remove the
   local settings file, including `VAULT_KEY` if you stored it there.
6. Delete the project folder.

These stay on the computer, because other programs may use them: the browser
(about 480 MB, in `~/Library/Caches/ms-playwright` on macOS or
`~/.cache/ms-playwright` on Linux), the language data in `~/nltk_data`, any Ollama
model you pulled, the Docker images, and your backups in `~/jobrunner-backups`.

## When something goes wrong

| What you see | What to do |
|---|---|
| `jobrunner: command not found` | Run `make install`, then use `.venv/bin/jobrunner`. |
| The database does not answer | Run `make up`. If Docker is running, check the `DATABASE_URL` syntax, credentials and published port. The port defaults to 5432 unless `docker-compose.override.yml` changes it. |
| Docker says port 5432 is already in use | Another database has it. Publish another port: see [Another database port](#another-database-port). |
| Port 3001 is already in use | Stop the other program, or use the web port line near the end of `.env.example`. Type it in front of `make web`: in `.env` it does nothing. |
| Port 8000 is already in use | Stop the other program. `make api`, `jobrunner status` and `jobrunner shortlist` use only port 8000. |
| The migrations are behind | Run `make migrate`. |
| `These settings are not valid` | Run `jobrunner settings --check`. It says what each one allows. |
| A setting has no effect | Run `jobrunner settings --check`: the name may be misspelled, or set twice. A value set in the shell wins over `.env`. |
| The vault key does not read the saved passwords | Put the original key back. Do not make a new one. |
| Chromium is not installed | Run `.venv/bin/playwright install chromium`. |
| The PDF check fails, or Python stops without a message | Install Pango, as above. |
| `next: command not found` | Run `make web-install`. |
| A search was asked for and nothing arrives | `make worker` has to be running. `jobrunner status` shows whether it is. |
| A tailored résumé has no real wording in it | `LLM_PROVIDER` is still `stub`, which returns sample text. Set it to `ollama`. |

### Another database port

Create `docker-compose.override.yml` in the project folder. Git ignores it. Keep
`!override`: without it Compose publishes 5432 as well, and still fails.

```yaml
services:
  postgres:
    ports: !override
      - "127.0.0.1:5433:5432"
```

Then put the same port in `DATABASE_URL` in `.env`, and in the README's
`make demo-story` and `make demo-question` commands. `make demo` finds the port by itself.
