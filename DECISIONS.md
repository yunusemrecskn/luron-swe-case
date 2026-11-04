# Decisions

## Architecture at a glance

```
manifest.json -> init (one shot) -> recordings table = the queue
                                          |
                     worker, worker, ...  |  claim with SKIP LOCKED + lease
                                          v
     validate -> transcribe -> mask -> extract -> book -> complain -> done
                     |                             |         |
              speech-to-text                       +-- CRM --+
```

Every step commits its output and "this step is done" in one transaction. That single rule is what makes resume-from-failed-step, crash recovery and no-repeat work the same mechanism.

---

### PostgreSQL as both database and queue

- **Context:** A recording must never be lost, and its status must always be true. With a separate broker, "the job is acked" and "the transcript is saved" are two writes that can disagree after a crash.
- **Options considered:** A) Postgres only, with `FOR UPDATE SKIP LOCKED`. B) Postgres plus Redis/RabbitMQ. C) SQLite.
- **Chosen:** A.
- **Why:** State and queue are the same row, so they commit together. Status needs no extra plumbing: the queue *is* the status table. Leases replace broker acks. Fewer moving parts to run and to reason about, and RLS (below) needs Postgres anyway.
- **Cost / trade-off:** Polling, and a throughput ceiling far below a real broker.
- **What would make me change it:** Sustained thousands of jobs per second, or fan-out to other consumers. A call center's recording volume is far from that.

### Leases with a heartbeat, and a fencing check on every write

- **Context:** "If a worker is killed in the middle of a job, another picks it up", and a slow step (transcription) must not look like a dead worker.
- **Options considered:** A) Hold a row lock or transaction for the whole job. B) Lease with expiry and heartbeat.
- **Chosen:** B. A job holds a lease token for 60 s, renewed by a heartbeat thread on its own connection. Every write checks the token.
- **Why:** A long transaction across an HTTP call to a third party holds a connection and loses all progress on a crash. With leases, committed steps survive. The token check handles the nasty case: a paused worker that wakes up after someone else took over cannot overwrite anything (`test_a_worker_that_lost_its_lease_cannot_write`).
- **Cost / trade-off:** After a `kill -9`, the recording waits up to one lease period before another worker continues. It shows as `processing` until then.
- **What would make me change it:** Nothing at this scale. A shorter lease trades faster recovery for more database writes.

### Booking attempts are written down before they are sent

- **Context:** This is the main duplicate trap. The CRM can commit a booking and drop the connection. On retry, a naive system calls `GET /slots`, sees its own slot as taken, picks the next one and books the caller twice. Each attempt looks correct on its own.
- **Options considered:** A) Idempotency key per call. B) Key per call and slot, chosen slot persisted before the POST. C) Check `GET /bookings` before each attempt.
- **Chosen:** B, with C as a second safety net.
- **Why:** A alone does not work: the mock answers `422` when a key is reused with a different body, and after a real `409` the next attempt *must* have a different body. With B, `booking_attempts` holds the slot, key and exact body before anything leaves the system. A retry or another worker re-sends the identical request and gets the original answer. C covers what B cannot: a run that lost its database while the CRM kept its data.
- **Cost / trade-off:** One extra table and write per attempt, and one `GET /bookings` before a new attempt.
- **What would make me change it:** A CRM with a transactional "book the earliest slot matching X" endpoint would make all of this unnecessary.

### Bookings happen in call order

- **Context:** Slots are scarce and calls compete: in this dataset several calls push each other along Monday 2 November. With parallel workers, whoever finishes transcribing first would otherwise win, so results would differ per run and a later caller could take an earlier caller's slot.
- **Options considered:** A) First worker wins. B) Single booking worker. C) A call may book only when all earlier calls of the tenant have passed the booking step.
- **Chosen:** C. The recording shows `waiting_turn` meanwhile.
- **Why:** First come, first served is the fair rule and the only one that gives the same answer every run. All steps before booking stay parallel, so workers are not wasted.
- **Cost / trade-off:** One slow call delays the booking of later ones, though never their transcription. **A `failed` recording does not block others on purpose**: an outage on one call must not stop the rest. When it is reprocessed later, it gets what is left, so it can lose a slot it would have won.
- **What would make me change it:** If the business wants the slot held for a failed call, reservations would need to happen before transcription, which is impossible since the request is inside the audio.

### Tenant isolation is enforced by the database, not by remembering a WHERE clause

- **Context:** "Hard to break by mistake, and a test would catch it."
- **Options considered:** A) `tenant_id` filter in application queries. B) Row-Level Security with a non-bypass role. C) One schema or database per tenant.
- **Chosen:** B, on a role with no `BYPASSRLS`, with `FORCE ROW LEVEL SECURITY`.
- **Why:** With A, one forgotten `WHERE` leaks data and nothing notices. With B, the application cannot reach data outside the `tenant_tx()` scope: no scope means no rows (fail closed). The scope is `set_config(..., true)`, which is transaction-local, so it cannot leak to the next user of a connection. Composite foreign keys stop a row pointing at another tenant's recording. A test inspects the catalog and fails if any table with a `tenant_id` column lacks a forced policy, which guards future migrations.
- **Cost / trade-off:** Queries are less explicit, which can surprise a new developer. C offers stronger separation for regulated customers, but makes operating many tenants harder.
- **The one exception:** Workers must find work across tenants. `claim_job()` is a `SECURITY DEFINER` function that returns only identifiers, and is tested for that.
- **What would make me change it:** A customer contractually requiring their own database.

### Personal data: masked text is readable, raw text is encrypted, values are never copied

- **Context:** Transcripts are full of personal data, but reprocessing and improving the masker need the original.
- **Options considered:** A) Keep only masked text. B) Keep raw in plain text. C) Encrypt raw with a per-tenant key and keep masked separately.
- **Chosen:** C. Fernet (AES) with an HKDF-derived key per tenant. No CLI command returns raw text. `pii_counts` stores types and counts, never values.
- **Why:** A would make `mask` unreprocessable without paying for transcription again. Extraction reads only the masked text, so the CRM summary and booking note cannot contain personal data by construction, not by careful filtering (`test_personal_data_does_not_reach_the_crm`). Errors and logs carry step names and status codes, never response bodies, since a provider's error could echo content.
- **Cost / trade-off:** The master key is a single point of failure: lose it and raw transcripts are gone, though masked ones remain. The audio files remain unencrypted on disk, as delivered.
- **What would make me change it:** Production would keep the master key in a KMS, encrypt audio at rest, and add retention rules. Raw text might be deleted after a set period.

### Masking uses the conversation, not only patterns

- **Context:** The real calls contain no IBANs or cards at all, but names and spelled-out emails are everywhere, in forms no regex finds: "Utku et loron eyal", "yunus et demirel nokta kom", a name heard as "Şu na avcı".
- **Options considered:** A) Regex only. B) NER model. C) LLM. D) Patterns, plus context from the agent's questions, plus a name list.
- **Chosen:** D. The caller's words right after the agent asks for a name or email are that value. A name learned once is masked everywhere in the call. The agent's own name is masked too. Number patterns stay for IBANs, cards, IDs and phones, tested on examples of my own because the dataset has none.
- **Why:** A Turkish NER model struggles with exactly these mangled, lower-case words and adds a heavy dependency. An LLM would send raw personal data to a third party, the thing masking exists to prevent, and needs a key the evaluators may not have.
- **Cost / trade-off:** It deliberately over-masks. Company names are kept readable unless they contain a person's name (`[AD] Lojistik`), though a small company name can still identify someone; the task lists people's data, so I kept them for usefulness. A name said with no question, not in the list and lower case will leak.
- **What would make me change it:** A self-hosted model with measured recall on real Turkish calls.

### Action extraction is rule-based, and uncertain means follow-up

- **Context:** Finding the meeting time and the complaint. Must run on a clean machine with no extra key: the case offers only an ElevenLabs key.
- **Options considered:** A) Hosted LLM. B) Local LLM in Compose. C) Rules.
- **Chosen:** C.
- **Why:** It needs no key, has no cost, gives the same answer on every run, and every rule has a test. It works here because the agent follows a script and reads back what it understood ("Cuma saat akşam 6 olarak not aldım"), which is cleaner than the caller's speech. B would add gigabytes and minutes per call, with non-deterministic output from a small model.
- **Cost / trade-off:** **This is the weakest part of the system.** Rules are tuned on these 19 calls and will miss phrasing they never saw. An LLM would generalize better. The rules are at least predictable, and extraction is one function behind a narrow interface, so replacing it does not touch the pipeline.
- **What would make me change it:** Approval to send masked transcripts to an LLM provider. I would feed it the masked text only and keep these tests as the check.

### Speech-to-text: ElevenLabs if a key is present, otherwise local faster-whisper

- **Context:** Must work on a clean machine, cost nothing, and survive a broken key.
- **Options considered:** ElevenLabs Scribe, Groq, Deepgram, faster-whisper, whisper.cpp.
- **Chosen:** Automatic: `ELEVENLABS_API_KEY` set means ElevenLabs. Empty means local faster-whisper (`large-v3-turbo`, CPU), so the system runs with no key at all.
- **Why:** The local model removes the signup step and sends no personal data out. ElevenLabs is the fast path offered by the case.
- **Details found by testing:** The audio is stereo with one speaker per channel, so each channel is transcribed separately and merged by time, which gives speaker labels without diarization. The default VAD threshold silently dropped short caller answers such as names, so it is lowered to 0.2. Whisper invents closing lines on silence ("İzlediğiniz için teşekkür ederim"), which are filtered.
- **Cost / trade-off:** The local path is slow on a weak machine, downloads a model of about 1.6 GB on first run, and each worker holds it in memory. Accuracy on 8 kHz phone audio is imperfect, especially for names.
- **What would make me change it:** Measured quality from a paid provider justifying the cost.

### Retry policy

- **Context:** Third parties fail in different ways, and retries must end.
- **Chosen:** Exponential backoff with jitter. Speech-to-text gets 5 attempts, CRM 10. `429` honours `Retry-After` and does not use up attempts, since it says nothing about the request. `4xx` from the CRM (other than `409`) and corrupt audio fail immediately. A rejected API key (`401`) is retried as transient, then fails with a clear reason. Attempts are counted *before* the work, so a recording that kills its worker cannot loop forever.
- **Client timeout:** 20 s for the CRM, because it sometimes takes 8 s. A shorter timeout would turn slow answers into needless retries.
- **Rate limit:** The CRM allows 2 requests per second. Workers reserve a slot through the database so all of them share one budget. It is global rather than per CRM, a simplification while there is only one.
- **Cost / trade-off:** A long outage ends in `failed`, which needs a `reprocess` command rather than healing by itself. I chose an explicit failed state over retrying forever, because the case asks that every recording ends up done, or failed with a reason.

### CLI instead of an HTTP API

- **Context:** "A minimal API or CLI."
- **Chosen:** CLI, where every command needs `--tenant` and everything runs inside that tenant's scope.
- **Cost / trade-off:** `--tenant` is an assertion, not authentication. Anyone with access to the container can act as any tenant. A real API would map an API key or token to the tenant, and only that mapping would change: the isolation underneath stays the same.

---

## Assumptions

- **Time reference:** Relative dates ("yarın", "bugün") are relative to the call's `recorded_at`, never to when the system runs, so results do not depend on the day of the run. All calls are on Friday 30 October 2026.
- **Bare hours:** Meetings run 09:00-18:00, so a bare 1-8 means afternoon: "saat 4" is 16:00.
- **Requested time in the past:** Slots before the call's own time are never booked.
- **A request outside meeting hours** is still recorded as asked, and books the earliest slot after it: a Saturday request becomes Monday.
- **No time given** (`rec_013`, `rec_015`): the caller clearly wants a meeting and the call was cut off, so per the task it books the earliest available slot after the call.
- **`rec_010`:** The caller gave a time, then said "ben vazgeçtim... talebimle tam kesin değil" and asked the team to call instead. I record this as `needs_follow_up` and hold no slot, because booking would take a slot from another caller for someone who backed out. This is a judgement call and the one I am least sure of.
- **`rec_017`:** The agent offers a meeting, the caller says "toplantıya gerek yok": no meeting. An offer is not a request.
- **`rec_001`, `rec_011`:** Information calls with no accepted meeting and no complaint: neither.
- **`rec_020`:** The WAV header declares about 5 MB but the file is 2,048 bytes. It is the same in the repository, so I treat it as a real corrupt delivery: it fails at `validate` with the reason and never reaches a speech-to-text service. It cannot succeed until a good file is supplied.
- **`rec_021`:** Byte-identical to `rec_001` (same SHA-256), with a different id and time. I treat it as the same audio delivered twice: `done`, linked with `duplicate_of`, showing the original's transcript, with no second CRM action.
- **Repeat callers:** `rec_006`, `rec_007` and `rec_008` are the same customer with the same issue. These are separate calls, so each gets its own complaint. Merging them is a business decision for the CRM team.
- **Cancelling a contract** (`rec_019`) is recorded as a complaint with that topic, since the CRM has only meetings and complaints.
- **Second tenant:** `acme` is seeded with masked test data and has no CRM. It includes a `rec_001` id that also exists at Luron, which is what would expose an id-only lookup.
- **The CRM belongs to one tenant:** each tenant has its own `crm_base_url`, so `call_id` needs no tenant prefix there. Idempotency keys include the tenant anyway.

## Not done (and why)

- **A real ElevenLabs transcription:** I asked for a key and have not received one yet. Tested so far: a real `401` from ElevenLabs with a wrong key, the request parameters against the API reference, and response parsing with stubbed answers. The dataset was only fully processed with local faster-whisper, and the rules are tuned on its output, so ElevenLabs' wording could change some results.

- **HTTP API and authentication:** the CLI is enough for the task (see above).
- **Metrics and alerts:** status and history are queryable (`recordings`, `events`), but nothing pages a person when recordings fail.
- **Automatic retry of `failed` recordings:** deliberately a command.
- **Retention and deletion of personal data, KMS, audio encryption:** noted above as production work.
- **Measured masking quality:** I read the output of these calls, but have no recall figure on unseen calls.
