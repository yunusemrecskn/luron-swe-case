# Luron Case Study: Call Recordings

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
