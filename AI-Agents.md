# AI Usage Log

## Tools

- **Claude Code (Claude Opus 5.5):** reading the case, design, writing the code, tests and documents, running everything in Docker, and analysing the transcripts. Commits made with it carry a `Co-Authored-By` line.
- **faster-whisper (`large-v3-turbo`), locally:** transcribing the calls during development, so the rules could be built from real content.

## Log

### Understanding the case and inspecting the data

- **Prompt (summary):**
  ```
  Read the repository carefully and understand what they want. I know nothing about this yet.
  We will plan it together from start to finish. Follow what they asked, to the letter.
  ```
- **What the AI produced:** A summary of the requirements and a check of the files before any design: `rec_020.wav` is 2 KB while its header declares 5 MB, and `rec_021.wav` has the same SHA-256 as `rec_001.wav`. It also found that a ZIP download has no `.git` (commits would be impossible) and moved the work to a real clone outside OneDrive.
- **What I kept:** All of it. Both files became explicit decisions.
- **What I changed or rejected, and why:** I decided to install Docker so that the one-command start is tested for real, instead of the proposed alternative of testing only in CI. I chose to send the email asking for an ElevenLabs key myself, from a draft the AI prepared.
- **Where the AI was wrong, and how I noticed:** Nothing at this step.

### Designing the architecture

- **Prompt (summary):**
  ```
  Plan the whole system against the README: multi-tenant storage, queue with workers,
  nothing lost, no duplicates.
  ```
- **What the AI produced:** Postgres as database and queue, leases, RLS, per-step state, a table of the traps in the CRM mock.
- **What I kept:** The design, as recorded in `DECISIONS.md`.
- **What I changed or rejected, and why:** The first idea of a single idempotency key per call was rejected during design: the mock answers `422` to a reused key with a different body, and the next slot after a `409` needs a different body. That led to the key per call and slot, plus the write-ahead `booking_attempts` table.
- **Where the AI was wrong, and how I noticed:** See the next entries: the errors showed up when things ran.

### Reading the real calls before writing the rules

- **Prompt (summary):**
  ```
  Transcribe every call locally, read them, then design masking and extraction from what is really in them.
  ```
- **What the AI produced:** Transcripts of all calls and the findings that shaped the rules: stereo with one speaker per channel, an AI agent that reads back what it understood, no IBANs at all but many spelled-out emails, calls competing for the same slots.
- **What I kept:** Per-channel transcription and context-based masking.
- **What I changed or rejected, and why:** Masking based on patterns alone was dropped, because the personal data in these calls has no pattern. An LLM for extraction was rejected: it would need a key evaluators may not have, and masking through an LLM would send raw personal data to a third party.
- **Where the AI was wrong, and how I noticed:**
  - Its first assumption about the chain of bookings had `rec_002` on Monday 16:00. Per the case, the earliest slot *after* a Saturday 16:00 request is Monday 10:00. Running the code against the calendar showed it.
  - The default VAD setting silently dropped short caller answers such as names. Comparing the caller channel with VAD off and at a lower threshold on `rec_003` and `rec_016` showed the loss, and the threshold is now 0.2.
  - Its first transcription script failed on a PyAV version mismatch. Audio is now read with the standard library and numpy, which removes the dependency on that decoding path.

### Implementing and testing

- **Prompt (summary):**
  ```
  Implement it, commit as you go, keep DECISIONS.md and AI-Agents.md updated.
  Test against a real Postgres and the unmodified CRM mock.
  ```
- **What the AI produced:** All application code, tests, Dockerfile and Compose file.
- **What I kept:** Listed in the repository; the commit history shows the order.
- **What I changed or rejected, and why:** During its own review of the code, before running it, the AI found and fixed two bugs: the duplicate path overwrote its own final state, and a recording reaching `done` logged a false "lease lost". It also replaced an exception used for waiting with a plain check.
- **Where the AI was wrong, and how I noticed:**
  - **Timezone bug:** the database returns `recorded_at` in UTC, so "saat 10" became 13:00 in Istanbul. A test against the real CRM caught it, and the checks on bare transcripts had missed it because those read the time directly from the manifest. Tenants now have a timezone, and there is a regression test.
  - **CLI bug:** `recordings` failed with an ambiguous column. All tests passed, because no test ran that command. Running the system end to end exposed it, and `tests/test_cli.py` now runs every documented command.

### Checking the ElevenLabs integration without a key

- **Prompt (summary):**
  ```
  Compare the ElevenLabs client with the current API documentation.
  ```
- **What the AI produced:** A comparison against the API reference, then a fix and unit tests with stubbed responses.
- **Where the AI was wrong, and how I noticed:** The client used an older model id, and a `channel_index or fallback` expression treated channel 0 as missing. Both were written from memory, and reading the documentation exposed them.

### Trying to break the system

- **Prompt (summary):**
  ```
  Do what the evaluators will do: kill workers mid-job, break the speech-to-text key during a run,
  check the CRM for duplicates. Then check whether the tests would notice protections being removed.
  ```
- **What the AI produced:** A live run: `docker kill` on a worker, a wrong key giving a real `401` from ElevenLabs, then the fixed key and `reprocess --all-failed`. Ended with 20 `done`, `rec_020` `failed` with its reason, and no duplicate bookings, complaints or slots in the CRM. Also `tests/mutation_check.sh`, which removes each protection on purpose.
- **What I kept:** The mutation script stays in the repository, so others can run it.
- **Where the AI was wrong, and how I noticed:**
  - **Name and email leak in `rec_019`:** channel timing put a caller's answer before the agent's question, so "yunus" and "et demirel nokta kom" were not masked. The tests passed, because they used tidy examples. Searching the real masked output for known names found it.
  - **Mutation gap:** 14 of 15 removed protections were caught. Changing the idempotency key on each retry was not, since the `GET /bookings` safety net hid it. A test at the HTTP level now covers it.
  - **Over-masking and a weak summary:** "Ekim" (October) was masked as a name, and one complaint summary was only "Talebinizi kayda alıyorum". Reading the CRM's output showed both.
  - **A commit that should not have gone out:** one command committed and pushed without looking at the test result, so a commit in the history has a failing test. The next commit fixes it, and I left the history as it is.

<!-- Entries below are added as work continues. -->

## Reflection

- **Where did AI save the most time?** Going from a long list of failure modes to a tested implementation, and reading 50 minutes of calls for patterns.
- **Where would I not trust it without checking?** Anything that only looks right when read. The timezone bug and the CLI bug both passed review and were found only by running the code against the real services. Judgement calls about what a caller meant, such as `rec_010`, are still judgement calls, whoever makes them.
