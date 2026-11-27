# Dispatch service — stage 2

Build and start (no manual setup; the service listens on `$PORT`, default 8080):

```sh
docker build -t dispatch-stage-2 .
docker run --rm -e PORT=8080 -p 8080:8080 dispatch-stage-2
```

`GET /health` answers `200 {"status": "ok"}` once the service is ready. The operations
console is at `http://localhost:8080/console` (it asks for the ops token).

Without Docker (Python 3.12, standard library only):

```sh
PORT=8080 DATA_DIR=./data python -m app.main
```

## Layout

- `app/server.py` — HTTP/1.1 front end (one thread per connection).
- `app/service.py` — every endpoint; requests run one at a time under a single lock, with
  checks in the spec's order (token, permission, path ids, body, idempotency key,
  stale time, state).
- `app/console/` — the operations console: a static page and script served at `/console`.
- `app/past.py` — reading the day as it stood earlier (`as_of`).
- `app/model.py` — the state and the spec's arithmetic (travel, value, split).
- `app/store.py` — durability: an fsynced append-only journal written before each response,
  compacted into a snapshot at start-up, reset and import. State lives in `$DATA_DIR`
  (`/data` in the image) and survives a container restart, including `SIGKILL`.
- `app/policies/` — dispatch policies (which orders to accept, which courier carries what).
  `$DISPATCH_POLICY` picks one by module name; `DEFAULT` in `policies/__init__.py` otherwise.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `PORT` | 8080 | listening port |
| `DATA_DIR` | `/data` in the image, `./data` otherwise | where state is kept |
| `DISPATCH_POLICY` | `DEFAULT` in `app/policies/__init__.py` | policy module name |

## Recorded readings of the spec

Where the spec leaves a case open, the service does this:

- Ticks are refused with `409 stale_time` like every other request that carries `at`.
- Checks run in the order token → permission → path ids → body → `Idempotency-Key` → repeat
  → `stale_time` → state. Only responses produced after the repeat check are stored for
  replay; `401`, `403`, `404` and `422` are not.
- Permission is checked before path ids: a courier reading or reporting for any courier id
  other than its own gets `403`, whether that id exists or not.
- Idempotency keys are scoped to the caller's token; bodies are compared as parsed JSON.
- `GET /ledger?after=` must name an order that has a ledger entry, otherwise `422`.
- JSON booleans and non-integer numbers are wrong types for integer fields (`422`).
- `/_test/export` returns `{"format": "dispatch-export", "version": 1, "state", "responses",
  "checksum"}`; `/_test/import` refuses with `422` any document whose format, version or
  checksum does not match, and changes nothing.
