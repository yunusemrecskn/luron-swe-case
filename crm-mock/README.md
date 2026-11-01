# Luron CRM (mock)

A stand-in for the third-party CRM where meetings and complaints end up. It behaves like a real external API: **it is slow, rate-limited and sometimes fails.** Treat it as a service you don't control. Don't modify it.

## Run

```bash
python3 crm-mock/server.py                 # no dependencies, port 8080
# or
docker build -t luron-crm-mock crm-mock && docker run -p 8080:8080 luron-crm-mock
```

Environment variables:

| Variable | Default | Meaning |
|---|---|---|
| `PORT` | `8080` | Port |
| `CHAOS` | `1` | `1` = failures on, `0` = well-behaved (useful while developing) |
| `CHAOS_SEED` | unset | Makes the failure sequence reproducible |
| `STATE_FILE` | `crm-mock/state.json` | Bookings and complaints survive restarts. Delete the file to reset. |

We will evaluate your solution with `CHAOS=1`.

## API

All `POST` requests require an `Idempotency-Key` header. Sending the same key with the same body again returns the original response (with `Idempotent-Replayed: true`) and creates nothing new. Reusing a key with a different body returns `422`.

### `GET /slots`
The Luron team's meeting slots and whether each one is still available.

```json
{ "timezone": "Europe/Istanbul",
  "slots": [{ "start": "2026-11-03T10:00:00+03:00", "end": "2026-11-03T11:00:00+03:00", "available": true }] }
```

### `POST /bookings`
```json
{ "call_id": "rec_004", "slot_start": "2026-11-03T15:00:00+03:00",
  "requested_start": "2026-11-03T15:00:00+03:00", "note": "optional" }
```
- `201` booking created
- `409` slot already taken
- `422` unknown slot or missing fields

### `POST /complaints`
```json
{ "call_id": "rec_003", "summary": "Invoice charged twice, refund to IBAN requested" }
```
- `201` complaint created

### `GET /bookings`, `GET /complaints`
Everything stored so far. Not affected by `CHAOS`.

### `GET /health`
Always answers, even with `CHAOS=1`.

## Failure modes with `CHAOS=1`

- `429 Too Many Requests` above 2 requests per second, with `Retry-After`
- `500 Internal Server Error` on some requests
- Some requests take 8 seconds
- Occasionally a write succeeds but the connection is closed before the response arrives
