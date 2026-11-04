# Luron Case Study: Call Recordings

> **How to run the solution:** see [Running the solution](#running-the-solution). The original case text follows it unchanged. Reasoning is in [`DECISIONS.md`](DECISIONS.md), AI usage in [`AI-Agents.md`](AI-Agents.md).

## Running the solution

You need only Docker with Compose v2.24 or newer.

```bash
docker compose up --build
```

This starts Postgres and the CRM mock with `CHAOS=1`, creates the schema, reads `manifest.json` and starts 2 workers. Nothing else is needed. Leave it running and use a second terminal for the commands below.

**Speech-to-text:** with no key, the system uses local faster-whisper. The first run downloads a model of about 1.6 GB, and each worker needs about 3 GB of memory. With a key it uses ElevenLabs instead, which is much faster:

```bash
cp .env.example .env     # then set ELEVENLABS_API_KEY=...
docker compose up --build
```

### See the results

Every command acts as one tenant.

```bash
docker compose run --rm cli --tenant luron recordings          # status of every recording
docker compose run --rm cli --tenant luron transcript rec_002  # masked transcript
docker compose run --rm cli --tenant luron meetings            # asked for, and booked
docker compose run --rm cli --tenant luron complaints
docker compose run --rm cli --tenant luron events rec_002      # full history of one recording
docker compose run --rm cli --tenant acme  recordings          # the second tenant: Luron's data is not there
```

The CRM's own view: `curl localhost:8080/bookings` and `curl localhost:8080/complaints`.

### Expected output

From a fresh clone, with no key, 2 workers and `CHAOS=1`, a full run took about 15 minutes on a 16-thread laptop, including the model download. Bookings are the same on every run, because they follow call order. CRM ids differ.

`recordings`:

```
ID       STATUS  STEP      ATTEMPTS  DUPLICATE_OF  ERROR
rec_001  done    done      0
...
rec_019  done    done      0
rec_020  failed  validate  1                       validate: truncated audio, header declares 5073920 bytes of samples (159s) but the file is 2048 bytes
rec_021  done    done      0         rec_001

done: 20, failed: 1 (total 21)
```

While it runs you will also see `processing`, `retrying` (with the CRM error) and `waiting_turn` (an earlier call has to book first).

`rec_020` is damaged in the repository itself, so it stays `failed` with that reason. `rec_021` is the same audio as `rec_001`, so it creates nothing in the CRM. See the assumptions in `DECISIONS.md`.

`meetings` (shortened):

```
RECORDING_ID  STATUS           REQUESTED_START            BOOKED_SLOT
rec_002       booked           2026-10-31 16:00:00+03:00  2026-11-02 10:00:00+03:00
rec_004       booked           2026-10-31 18:00:00+03:00  2026-11-02 11:00:00+03:00
rec_005       booked           2026-10-31 12:00:00+03:00  2026-11-02 14:00:00+03:00
rec_010       needs_follow_up  2026-10-30 10:00:00+03:00
rec_012       booked           2026-11-02 12:01:00+03:00  2026-11-02 15:00:00+03:00
rec_013       booked                                      2026-10-30 12:00:00+03:00
rec_014       booked           2026-10-30 18:00:00+03:00  2026-11-02 16:00:00+03:00
rec_015       booked                                      2026-10-30 14:00:00+03:00
rec_016       booked           2026-10-30 13:00:00+03:00  2026-10-30 15:00:00+03:00
```

`complaints` lists 7 calls: `rec_003`, `rec_006`, `rec_007`, `rec_008`, `rec_009`, `rec_018`, `rec_019`.

`transcript rec_005` (excerpt):

```
Temsilci: Yarın saat 12 uygunluğunu ekibimiz teyit edecek. Toplantı daveti için ad soyadınızı alabilir miyim?
Müşteri: [AD].
Temsilci: Teşekkürler [AD] Bey. Şirketinizin adını öğrenebilir miyim?
Müşteri: [AD] Otomotiv.
Temsilci: Teşekkürler. Online toplantı davetini hangi e-posta adresine gönderelim?
Müşteri: [E-POSTA]
```

Speech-to-text output varies a little between providers and model versions, so the exact words of a transcript can differ.

### Break it

```bash
# Run more workers
docker compose up -d --scale worker=4

# Kill workers in the middle of a job. Their recordings stay "processing" until the lease
# expires (60 s at most), then another worker continues from the first unfinished step.
docker compose kill -s SIGKILL worker        # kills all of them
docker compose up -d --scale worker=2        # brings workers back

# Break the speech-to-text key while it runs: put a wrong key in .env, then
docker compose up -d worker                  # restarts workers with the new key

# Recordings fail at "transcribe" with the reason. Fix the key, restart workers, and resume:
docker compose up -d worker
docker compose run --rm cli --tenant luron reprocess --all-failed
```

`reprocess` takes one id or `--all-failed`, and resumes at the failed step: finished steps are not repeated. `rec_020` will fail again, as its file really is damaged.

Other switches: `CHAOS=0 docker compose up` turns CRM failures off, `WORKERS=4 docker compose up` starts more workers.

### Tests

```bash
docker compose run --rm tests
```

They run against a real Postgres (in a separate database, so they are safe while the system runs) and the unmodified CRM mock, with no key and no model download.

### Start over

```bash
docker compose down -v    # removes the database, CRM state, encryption key and downloaded model
```

### Check that the tests would notice a break

```bash
docker compose run --rm --user root tests sh tests/mutation_check.sh
```

This removes one protection at a time (RLS on a table, the lease check, the saved booking attempt...) on a throwaway copy, and verifies the tests fail. It takes several minutes.

### Where things are

| Path | What |
|---|---|
| `migrations/001_schema.sql` | Data model, RLS policies, `claim_job` |
| `callpipe/worker.py`, `queue.py` | Worker loop, leases, retries, reprocess |
| `callpipe/steps.py` | The six pipeline steps |
| `callpipe/booking.py` | Which slot a caller gets (pure logic) |
| `callpipe/masking.py`, `extract.py` | Personal data, meeting and complaint detection |
| `callpipe/crm.py`, `stt.py` | Third-party clients |
| `callpipe/db.py` | `tenant_tx()`, the only way to reach tenant data |
| `callpipe/cli.py` | Commands for a tenant |

---

# The case

## Scenario

These are recordings from **Luron's own call center**. Our customers call us for two reasons: to **request a meeting** with the Luron team, or to **leave a complaint**. A call can contain both, or neither.

We want a system that transcribes these calls, stores them securely, and sends meetings and complaints to our CRM.

**Every call matters. No recording may ever be lost or silently skipped.** The system depends on third-party services (speech-to-text, the CRM), and those services fail. When they do, the recording must wait safely and be processed again, without anyone re-uploading it.

Luron is the first user of this system, but it will be offered to other companies too. **Design it for multiple tenants from the start.** Each company is a tenant, and one tenant's data must never be visible to another.

All people and calls are fictional. The calls are in Turkish.

## Repository

- `recordings/`: call recordings
- `manifest.json`: the recordings, their tenant (`luron`) and when each call took place
- `crm-mock/`: a mock of our CRM, a third-party API you integrate with. See [`crm-mock/README.md`](crm-mock/README.md). Don't modify it.
- `DECISIONS.md`: template for your decisions
- `AI-Agents.md`: template for your AI usage log

## Task

1. **Transcribe** every recording.
2. **Store** the transcripts in a database you set up, designed for multiple tenants. All recordings here belong to `luron`. Add at least one more tenant with test data of your own, and show with tests that tenants can't access each other's data.
3. **Mask personal data** in the transcripts (names, phone numbers, email addresses, ID numbers, card numbers, IBANs).
4. **Send each call's actions to the CRM:**
   - **Meeting request:** book a slot through the CRM (`GET /slots`, `POST /bookings`). A slot can be booked only once.
     - If the requested slot is available, book it.
     - If it isn't, book the earliest available slot after the requested time.
     - If the caller didn't give an exact time, book the earliest available slot that matches what they said.
     - Store both what the caller asked for and what was booked. If nothing fits, record the request as needing a follow-up.
   - **Complaint:** create a complaint in the CRM (`POST /complaints`) with a short summary.
5. **Never lose a recording.** Process recordings through a queue with workers:
   - Every recording has a visible status at every moment, including which step it is in or failed at, and why.
   - If a third-party step fails (speech-to-text, CRM), it is retried. If it keeps failing, the recording is kept with its error, not dropped, and can be **reprocessed later from the failed step** with one command, without repeating the steps that already succeeded.
   - If a worker is killed in the middle of a job, the job is not lost. Another worker picks it up.
   - Several workers can run in parallel without processing the same recording twice.
   - Retries and re-runs never create duplicate bookings or complaints in the CRM.

Language, framework, database, queue and architecture are up to you. No UI is needed.

For transcription, use a third-party speech-to-text service or an existing pretrained model. You don't need to build or train speech recognition yourself, and you don't need to pay for anything: **use free alternatives or free trials**. For example:

- Free models you run locally, such as [faster-whisper](https://github.com/SYSTRAN/faster-whisper) or [whisper.cpp](https://github.com/ggml-org/whisper.cpp)
- Free tiers or free trials of hosted services, such as ElevenLabs, Groq, Deepgram, AssemblyAI or Soniox

Explain your choice in `DECISIONS.md`.

## Deliverables

### 1. A working application

We will clone your repo and run it ourselves, with the CRM mock in `CHAOS=1` mode. It must work end to end on a clean machine:

- **Starts with one command** (for example `docker compose up`), including the CRM mock. Any setup step that one command can't cover is written in this README.
- **Processes the whole dataset:** reads `manifest.json`, transcribes and masks every recording, and sends meetings and complaints to the CRM.
- **Has a minimal API or CLI** where a caller acts as one tenant and can:
  - list that tenant's recordings with their status
  - get the masked transcript of a recording
  - list its meetings and complaints
- **Has a reprocess command** for recordings that failed, starting from the failed step.
- **Includes tests** for the parts you consider most important, runnable with one command.
- **Documents how to try it** in this README: the commands to run, how to run more workers, and an example of the output we should see.

If we can't run it by following the README, we can't evaluate it.

### 2. Documents

- `DECISIONS.md`: your key decisions, the alternatives you considered, and your assumptions
- `AI-Agents.md`: the AI tools and prompts you used, and what you kept, changed or rejected

### 3. Your commit history as is

Please don't squash. We want to see how you worked.

## What we look for

- **It works.** The application runs from the README and processes the dataset against the unreliable CRM.
- **Nothing is lost.** Every recording ends up done, or failed with a reason and reprocessable. We will kill workers and break the speech-to-text key while it runs.
- **No duplicates.** Not after retries, not after a re-run, not with several workers.
- **Tenant isolation you can trust.** Not only that it works, but that it is hard to break by mistake, and that a test would catch it if it did.
- **A sensible data model** for transcripts, tenants, personal data, processing state, meetings and complaints.
- **Correct bookings.** The right slot for what the caller asked.
- **Security hygiene.** How secrets and personal data are handled.
- **Clear reasoning.** Your decisions and trade-offs are explained, and you can defend them.
- **Deliberate use of AI.** Using AI is expected. We look at how you guide it and how you check its output.
- **Readable code** that another engineer could pick up.

We value a smaller system that works and is well reasoned over a large one that is half finished.

## Guidelines

- Expected effort is 8–10 hours. Deadline is 5 days after you get access to this repo.
- Using AI tools is welcome.
- Never commit API keys.
- The working application comes first. If you run out of time for other parts, write down what you didn't do and why.
- If something is unclear, make an assumption and note it in `DECISIONS.md`, or email interview@luron.ai.

Good luck!
