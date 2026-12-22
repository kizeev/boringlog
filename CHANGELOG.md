# Changelog

## 0.2.0 (2026-12-22)

### Added

- Log levels reach the systemd journal: when stdout is the journal, console lines
  carry its priority prefix, so `journalctl -p warning` works.
- `%`-style positional arguments, `stack_info` and `stacklevel`, as in the stdlib.
- Type information (`py.typed`).

### Changed

- `logger_levels` sets only the level. Records of those loggers reach the root
  handlers by propagation instead of through copies of the handlers.
- JSON: fields named `level`, `logger` or `timestamp` are written as `ctx_level`,
  `ctx_logger`, `ctx_timestamp`; they used to replace the real values.
- JSON: non-ASCII text is no longer escaped; `NaN` and `Infinity` become strings.
- `stack_info` and `stacklevel` are now logging arguments, no longer fields.

### Removed

- The `dev` extra. Development tools are in a dependency group.

### Fixed

- Records report the caller's file, line and function instead of boringlog's own.
- A field that JSON can't represent no longer loses the whole record.
- `configure_logging(force=True)` no longer leaves loggers writing to the previous file.
- `exception(exc_info=...)` no longer raises `TypeError`.
- `isolate_generator` and `generator_context` keep the generator's return value.
- An empty `LOG_LEVEL` means `INFO`; an unknown one gives a clear error.
- The console handler uses `sys.stdout` as it is at configuration, not at import.
- `get_logger(context=...)` copies the dict it is given.
- uvicorn's internal `color_message` is not printed as a field.

## 0.1.0 (2026-06-29)

First release.
