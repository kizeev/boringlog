# boringlog

**Logging should be boring.**

You shouldn't have to think about it: no new runtime, no framework, no magic.
boringlog sets up Python's standard `logging` in one call, lets you pass fields as
keyword arguments, and puts shared context on every line. Then it gets out of your way.

```python
import httpx
from boringlog import configure_logging, get_logger, log_context

configure_logging(global_context={"service": "billing"})
log = get_logger("billing")

def charge(order):
    with log_context(order_id=order.id):
        log.info("charging", amount=order.amount)
        response = httpx.post(PAYMENTS_URL, json={"amount": order.amount})
        if response.is_error:
            log.error("payment failed", status=response.status_code)
```

```
10:35:36 [INFO] [billing]: charging | amount: 1999 | order_id: A-17 | service: billing
10:35:36 [INFO] [httpx]: HTTP Request: POST https://pay.example.com/charge "HTTP/1.1 503 Service Unavailable" | order_id: A-17 | service: billing
10:35:36 [ERROR] [billing]: payment failed | status: 503 | order_id: A-17 | service: billing
```

Look at the second line. It was logged by `httpx`, which knows nothing about your orders,
and it still has the `order_id`. Search for `A-17` and you get the whole story of that
order, whichever module or library logged it.

It configures `logging` instead of replacing it, so any standard handler works
and the libraries you use need no changes. No dependencies.

If you want a full logging framework, use structlog or loguru. If you want logging
you can forget about, use this.

## Install

```bash
pip install boringlog
```

Python 3.10+.

## Logging

```python
log.info("request handled", path="/items", status=200)
log.warning("retrying", attempt=3)

try:
    risky()
except ValueError:
    log.exception("failed to parse payload", payload_id=123)  # adds the traceback
```

Fields are the point, but the usual arguments work too: `log.info("user %s", name)`,
`exc_info`, `stack_info`, `stacklevel`.

## Context

| Context    | Set with                                     | Appears on                                   |
|------------|----------------------------------------------|----------------------------------------------|
| Global     | `configure_logging(global_context={...})`    | every record in the process                  |
| Scope      | `with log_context(...)`                      | every record inside the block, from any logger |
| Per logger | `get_logger(name, context={...})`, `log.bind(...)` | records made through that logger object |

If the same field is set in several places, the most specific one wins:
call arguments, then per logger, then scope, then global.

Scope context stays correct when jobs run at the same time:

```python
async def import_feed(name):
    with log_context(feed=name):
        log.info("started")
        items = await download(name)
        log.info("done", items=len(items))

await asyncio.gather(import_feed("cars"), import_feed("flats"))
```

```
10:35:36 [INFO] [feeds]: started | feed: cars
10:35:36 [INFO] [feeds]: started | feed: flats
10:35:37 [INFO] [feeds]: done | items: 310 | feed: flats
10:35:38 [INFO] [feeds]: done | items: 1250 | feed: cars
```

Where a `with` block doesn't fit, use `token = bind_context(...)` and
`reset_context(token)`.

Each asyncio task has its own scope context. A new thread starts without it (by
default), so open a `log_context` inside the thread.

### Generators

A generator shares context with the code that consumes it, so a `log_context` around
a `yield` leaks into the consumer. Use a decorator instead:

```python
from boringlog import generator_context

@generator_context(page=lambda url: url)
def parse(url):
    log.info("parsing")
    yield from extract_items(url)

for item in parse("/cars?page=2"):
    log.info("saved", id=item.id)
```

```
10:35:36 [INFO] [feeds]: parsing | page: /cars?page=2
10:35:36 [INFO] [feeds]: saved | id: 501
```

A value can be static or a function of the call's arguments. If you need `log_context`
inside the body, decorate the generator with `@isolate_generator`. Both decorators are
for plain iteration of regular generators: no `async`, no `.send()`.

## Configuration

Call `configure_logging()` once, at the start of the process. It replaces the root
logger's handlers. Further calls do nothing unless you pass `force=True`.

| Argument         | Default        | Description |
|------------------|----------------|-------------|
| `main_handlers`  | `["console"]`  | Built-in handlers: `"console"` (stdout) and `"json_file"`. |
| `json_log_path`  | `"logs.jsonl"` | File for `"json_file"`. |
| `logger_levels`  | `None`         | Levels of individual loggers, e.g. `{"httpx": "WARNING"}`. |
| `global_context` | `None`         | Fields added to every record. |
| `extra_handlers` | `None`         | More handlers, as `logging.config.dictConfig` dicts. |
| `force`          | `False`        | Configure again. |

The root level comes from the `LOG_LEVEL` environment variable, `INFO` by default.

### JSON

`configure_logging(main_handlers=["console", "json_file"])` also writes every record to a
file, one JSON object per line, ready for a log collector or `jq`:

```bash
jq -c 'select(.order_id == "A-17" and .level == "ERROR")' logs.jsonl
```

```json
{"timestamp":"2026-06-17T10:35:36.561665+00:00","level":"ERROR","logger":"billing","message":"payment failed","status":503,"order_id":"A-17","service":"billing"}
```

To write JSON to stdout instead, as containers usually need, add your own handler.
Extra handlers can use the built-in formatters by name: `"human"`, `"json"`, `"journald"`.

```python
configure_logging(
    main_handlers=[],
    extra_handlers={
        "stdout": {
            "class": "logging.StreamHandler",
            "stream": "ext://sys.stdout",
            "formatter": "json",
        },
    },
)
```

### systemd

When stdout is connected to the systemd journal, console lines carry their priority,
so filtering by level works with no setup:

```bash
journalctl -u myservice -p warning
```

### uvicorn

uvicorn installs its own log handlers. Turn them off to get its logs in the same format:

```python
configure_logging()
uvicorn.run(app, log_config=None)
```

If you start it from the command line, call
`configure_logging(logger_levels={"uvicorn": "INFO"})` in your app's startup code.

## Good to know

- A field named like a `LogRecord` attribute (`name`, `module`, ...) gets a `ctx_`
  prefix. In JSON so do `level`, `logger` and `timestamp`.
- Fields starting with `_` are not printed.
- A value JSON can't represent is written as text; the record is never dropped for it.
- JSON timestamps are UTC, console time is local.
- The console format prints newlines as they are. Use JSON if you log untrusted input
  and need one record per line.

## License

[MIT](https://github.com/kizeev/boringlog/blob/main/LICENSE). Changes are listed in the [changelog](https://github.com/kizeev/boringlog/blob/main/CHANGELOG.md).
