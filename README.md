# boringlog

**Logging should be boring.** Setting it up rarely is.

Every new project starts with the same chore: a `dictConfig` copied from the last one,
a JSON formatter, a filter that puts the service name on every line, a `setLevel` for
each library that talks too much.

boringlog is that chore as one call. Put it at the top of your entry point, and logging
is set up for the whole project: your modules and the libraries they use.

```python
# main.py
from boringlog import configure_logging

configure_logging(
    main_handlers=["console", "json_file"],                     # where logs go
    logger_levels={"httpx": "WARNING", "httpcore": "WARNING"},  # libraries to quiet
    global_context={"worker": "w-3", "service": "billing"},     # fields for every line
)
```

Other modules set nothing up. They take a logger and use it:

```python
# billing/charges.py
from billing import gateway
from boringlog import get_logger, log_context

log = get_logger(__name__)

def charge(order):
    log.info("new order")
    with log_context(order_id=order.id):           # for every line logged inside
        log.info("charging", amount=order.amount)  # for this line only
        gateway.pay(order.amount)
        log.info("charged")
```

```
10:35:36 [INFO] [billing.charges]: new order | worker: w-3 | service: billing
10:35:36 [INFO] [billing.charges]: charging | amount: 1999 | order_id: A-17 | worker: w-3 | service: billing
10:35:36 [WARNING] [billing.gateway]: timed out, retrying | attempt: 2 | order_id: A-17 | worker: w-3 | service: billing
10:35:37 [INFO] [billing.charges]: charged | order_id: A-17 | worker: w-3 | service: billing
```

The `order_id` appears on every line inside the block, and only there. Look at the
`billing.gateway` line: that module was never told about the order. Search for `A-17`
and you get every step of that charge, whichever module logged it.

Need more detail? Run with `LOG_LEVEL=DEBUG`: your debug lines appear, `httpx` stays quiet.

<details>
<summary>The same setup with plain <code>logging</code>, about 50 lines</summary>

```python
import datetime
import json
import logging
import os
import sys

# what every LogRecord has; anything else came in through extra=
STANDARD = set(logging.makeLogRecord({}).__dict__) | {"message", "asctime"}


def fields(record):
    return {k: v for k, v in record.__dict__.items() if k not in STANDARD}


class ContextFilter(logging.Filter):
    def __init__(self, **context):
        super().__init__()
        self.context = context

    def filter(self, record):
        for key, value in self.context.items():
            if not hasattr(record, key):
                setattr(record, key, value)
        return True


class ConsoleFormatter(logging.Formatter):
    def formatMessage(self, record):
        line = super().formatMessage(record)
        return " | ".join([line, *(f"{k}: {v}" for k, v in fields(record).items())])


class JsonFormatter(logging.Formatter):
    def format(self, record):
        data = {
            "timestamp": datetime.datetime.fromtimestamp(
                record.created, tz=datetime.timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            **fields(record),
        }
        if record.exc_info:
            data["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(data, default=str)


def setup_logging():
    context = ContextFilter(worker="w-3", service="billing")

    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(ConsoleFormatter(
        "%(asctime)s [%(levelname)s] [%(name)s]: %(message)s", "%H:%M:%S"))
    console.addFilter(context)   # on the handler: a filter on a logger misses the libraries

    json_file = logging.FileHandler("logs.jsonl", encoding="utf-8")
    json_file.setFormatter(JsonFormatter())
    json_file.addFilter(context)

    root = logging.getLogger()
    root.handlers[:] = [console, json_file]
    root.setLevel(os.getenv("LOG_LEVEL", "INFO").upper())
    logging.getLogger("httpx").setLevel("WARNING")
    logging.getLogger("httpcore").setLevel("WARNING")
```

This is without `log_context`, and every call has to pass its fields as `extra={...}`.

</details>

boringlog configures `logging`, it doesn't replace it: any standard handler works, and
there are no dependencies. If you want a full framework, use structlog or loguru. If you
want to set logging up once and forget about it, use this.

## Install

```bash
pip install boringlog
```

Python 3.10+.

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
| `force`          | `False`        | Configure again. Levels set by an earlier `logger_levels` stay. |

The root level comes from the `LOG_LEVEL` environment variable, `INFO` by default. Loggers
listed in `logger_levels` keep their own level.

### Your own handlers

`extra_handlers` takes any `logging` handler. All fields reach it, as they do the
built-in ones. Formatters are available by name: `"human"`, `"json"`, `"journald"`.

```python
configure_logging(
    extra_handlers={
        "file": {
            "class": "logging.handlers.RotatingFileHandler",
            "filename": "billing.jsonl",
            "maxBytes": 10_000_000,
            "backupCount": 5,
            "formatter": "json",
        },
        "errors": {
            "class": "logging.FileHandler",
            "filename": "errors.log",
            "level": "ERROR",
            "formatter": "human",
        },
    },
)
```

### JSON

The `"json_file"` handler writes one JSON object per line, ready for a log collector or `jq`:

```bash
jq -c 'select(.order_id == "A-17" and .level == "WARNING")' logs.jsonl
```

```json
{"timestamp":"2026-06-17T10:35:36.561665+00:00","level":"WARNING","logger":"billing.gateway","message":"timed out, retrying","attempt":2,"order_id":"A-17","worker":"w-3","service":"billing"}
```

For JSON on stdout, as containers usually need:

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
`configure_logging(logger_levels={"uvicorn": "INFO"})` at the top of your app's module.

## Logging

```python
log.warning("retrying", attempt=3)

try:
    risky()
except ValueError:
    log.exception("failed to parse payload", payload_id=123)  # adds the traceback
```

Fields are the point, but the usual arguments work too: `log.info("user %s", name)`,
`exc_info`, `stack_info`, `stacklevel`.

## Context

Use `global_context` for what never changes in the process, and `log_context` for one
order, request or job. Libraries get both. Here `httpx` is not quieted:

```python
with log_context(order_id=order.id):
    response = httpx.post(PAYMENTS_URL, json={"amount": order.amount})
    if response.is_error:
        log.error("payment failed", status=response.status_code)
```

```
10:35:36 [INFO] [httpx]: HTTP Request: POST https://pay.example.com/charge "HTTP/1.1 503 Service Unavailable" | order_id: A-17 | worker: w-3 | service: billing
10:35:36 [ERROR] [billing.charges]: payment failed | status: 503 | order_id: A-17 | worker: w-3 | service: billing
```

| Context    | Set with                                     | Appears on                                   |
|------------|----------------------------------------------|----------------------------------------------|
| Global     | `configure_logging(global_context={...})`    | every record in the process                  |
| Scope      | `with log_context(...)`                      | every record inside the block, from any logger |
| Per logger | `get_logger(name, context={...})`, `log.bind(...)` | records made through that logger object |

If the same field is set in several places, the most specific one wins:
call arguments, then per logger, then scope, then global.

Concurrent asyncio tasks don't mix their scope context. A new thread starts without it (by
default), so open a `log_context` inside the thread. Where a `with` block doesn't fit,
use `token = bind_context(...)` and `reset_context(token)`.

### Generators

A `log_context` around a `yield` leaks into the code that consumes the generator.
Use a decorator instead:

```python
from boringlog import generator_context

@generator_context(page=lambda url: url)
def parse(url):
    log.info("parsing")                # has page
    yield from extract_items(url)

for item in parse("/cars?page=2"):
    log.info("saved", id=item.id)      # doesn't
```

A value can be static or a function of the call's arguments. If you need `log_context`
inside the body, use `@isolate_generator`. Both are for plain iteration of regular
generators: no `async`, no `.send()`.

## Good to know

- A field named like a `LogRecord` attribute (`name`, `module`, ...) gets a `ctx_`
  prefix. In JSON so do `level`, `logger` and `timestamp`.
- Fields starting with `_` are not printed.
- A value JSON can't represent is written as text; the record is never dropped for it.
- JSON timestamps are UTC, console time is local.
- The console format prints newlines as they are. Use JSON if you log untrusted input
  and need one record per line.
- `"json_file"` doesn't rotate. For rotation use `RotatingFileHandler`, as shown above.

## License

[MIT](https://github.com/kizeev/boringlog/blob/main/LICENSE). Changes are listed in the [changelog](https://github.com/kizeev/boringlog/blob/main/CHANGELOG.md).
