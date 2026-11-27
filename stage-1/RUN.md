# Dispatch service — stage 1

Build and start (no manual setup; the service listens on `$PORT`, default 8080):

```sh
docker build -t dispatch-stage-1 .
docker run --rm -e PORT=8080 -p 8080:8080 dispatch-stage-1
```

`GET /health` answers `200 {"status": "ok"}` once the service is ready.

Without Docker (Python 3.12, standard library only):

```sh
PORT=8080 DATA_DIR=./data python -m app.main
```

## Layout

- `app/server.py` — HTTP/1.1 front end (one thread per connection).
- `app/service.py` — every endpoint; requests run one at a time under a single lock, with
  checks in the spec's order (token, permission, path ids, body, idempotency key,
  stale time, state).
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
