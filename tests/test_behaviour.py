import datetime
import io
import json
import logging
import sys

import pytest

from boringlog import (
    clear_context,
    configure_logging,
    generator_context,
    get_logger,
    isolate_generator,
    log_context,
)

METHODS = ["debug", "info", "warning", "error", "critical", "exception"]
RESERVED = ["level", "logger", "timestamp"]


def _from_pytest(handler):
    return type(handler).__module__.startswith("_pytest")


def _spec_loggers():
    return [
        logger
        for name, logger in logging.Logger.manager.loggerDict.items()
        if name.startswith("spec.") and isinstance(logger, logging.Logger)
    ]


@pytest.fixture(autouse=True)
def isolated_logging(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("LOG_LEVEL", raising=False)
    root = logging.getLogger()
    handlers = [h for h in root.handlers if not _from_pytest(h)]
    level = root.level
    yield
    clear_context()
    for handler in list(root.handlers):
        if not _from_pytest(handler) and handler not in handlers:
            root.removeHandler(handler)
            handler.close()
    for handler in handlers:
        if handler not in root.handlers:
            root.addHandler(handler)
    root.setLevel(level)
    for logger in _spec_loggers():
        logger.handlers.clear()
        logger.filters.clear()
        logger.setLevel(logging.NOTSET)
        logger.propagate = True
        logger.disabled = False


@pytest.fixture
def log_path(tmp_path):
    return tmp_path / "out.jsonl"


@pytest.fixture
def setup_json(log_path, monkeypatch):
    def setup(**kwargs):
        monkeypatch.setenv("LOG_LEVEL", "DEBUG")
        configure_logging(
            main_handlers=["json_file"], json_log_path=str(log_path), force=True, **kwargs
        )

    return setup


def setup_console(**kwargs):
    configure_logging(main_handlers=["console"], force=True, **kwargs)


def read_json(path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").split("\n") if line]


def only_record(path):
    records = read_json(path)
    assert len(records) == 1
    return records[0]


class Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)


def capture_root():
    handler = Capture()
    logging.getLogger().addHandler(handler)
    return handler


def current_line():
    return sys._getframe(1).f_lineno


def raised(exc):
    try:
        raise exc
    except type(exc) as caught:
        return caught


# 1. Call site


@pytest.mark.parametrize("method", METHODS)
def test_record_reports_caller(setup_json, method):
    setup_json()
    capture = capture_root()
    log = get_logger("spec.site")
    line = current_line() + 1
    getattr(log, method)("hello")
    (record,) = capture.records
    assert (record.funcName, record.filename, record.lineno) == (
        "test_record_reports_caller",
        "test_behaviour.py",
        line,
    )


# 2. stdlib call parity


@pytest.mark.parametrize("method", METHODS)
def test_positional_args_are_formatted(setup_json, log_path, method):
    setup_json()
    getattr(get_logger("spec.args"), method)("user %s has %d", "bob", 3)
    assert only_record(log_path)["message"] == "user bob has 3"


def test_positional_args_combine_with_fields(setup_json, log_path):
    setup_json()
    get_logger("spec.args").info("user %s", "bob", request="r1")
    record = only_record(log_path)
    assert (record["message"], record["request"]) == ("user bob", "r1")


@pytest.mark.parametrize("message", ["100%", "value %s", "%d items", "%(name)s"])
@pytest.mark.parametrize("fields", [{}, {"request": "r1"}], ids=["bare", "with_fields"])
def test_message_without_args_is_literal(setup_json, log_path, message, fields):
    setup_json()
    get_logger("spec.literal").info(message, **fields)
    assert only_record(log_path)["message"] == message


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("form", ["true", "instance", "tuple"])
def test_exc_info_forms(setup_json, log_path, method, form):
    setup_json()
    log = get_logger("spec.exc")
    try:
        raise KeyError("boom-marker")
    except KeyError as exc:
        value = {"true": True, "instance": exc, "tuple": sys.exc_info()}[form]
        getattr(log, method)("failed", exc_info=value)
    text = only_record(log_path)["exc_info"]
    assert "Traceback" in text
    assert "boom-marker" in text


@pytest.mark.parametrize("form", ["instance", "tuple"])
def test_exc_info_object_works_outside_except(setup_json, log_path, form):
    setup_json()
    exc = raised(KeyError("boom-marker"))
    value = exc if form == "instance" else (type(exc), exc, exc.__traceback__)
    get_logger("spec.exc").error("failed", exc_info=value)
    assert "boom-marker" in only_record(log_path)["exc_info"]


def test_exception_attaches_current_traceback(setup_json, log_path):
    setup_json()
    try:
        raise KeyError("boom-marker")
    except KeyError:
        get_logger("spec.exc").exception("failed")
    assert "boom-marker" in only_record(log_path)["exc_info"]


def test_exception_accepts_explicit_exc_info(setup_json, log_path):
    setup_json()
    other = raised(ValueError("explicit-marker"))
    try:
        raise KeyError("current-marker")
    except KeyError:
        get_logger("spec.exc").exception("failed", exc_info=other)
    text = only_record(log_path)["exc_info"]
    assert "explicit-marker" in text
    assert "current-marker" not in text


@pytest.mark.parametrize("method", ["error", "exception"])
def test_exc_info_false_attaches_nothing(setup_json, log_path, method):
    setup_json()
    try:
        raise KeyError("boom-marker")
    except KeyError:
        getattr(get_logger("spec.exc"), method)("failed", exc_info=False)
    assert "exc_info" not in only_record(log_path)


def test_traceback_in_human_output_is_tab_indented(capsys):
    setup_console()
    try:
        raise KeyError("boom-marker")
    except KeyError:
        get_logger("spec.exc").exception("failed")
    first, *rest = capsys.readouterr().out.rstrip("\n").split("\n")
    assert "failed" in first
    assert "exc_info" not in first
    assert rest and all(line.startswith("\t") for line in rest)
    assert "boom-marker" in rest[-1]


@pytest.mark.parametrize("method", METHODS)
def test_stack_info_in_json(setup_json, log_path, method):
    setup_json()
    getattr(get_logger("spec.stack"), method)("here", stack_info=True)
    assert "test_stack_info_in_json" in only_record(log_path)["stack_info"]


@pytest.mark.parametrize("factory", [get_logger, logging.getLogger], ids=["boringlog", "stdlib"])
def test_stack_info_in_human_output(capsys, factory):
    setup_console()
    factory("spec.stack").warning("here", stack_info=True)
    first, *rest = capsys.readouterr().out.rstrip("\n").split("\n")
    assert "here" in first
    assert "stack_info" not in first
    assert rest and all(line.startswith("\t") for line in rest)
    assert any("test_stack_info_in_human_output" in line for line in rest)


def test_stack_info_of_stdlib_record_in_json(setup_json, log_path):
    setup_json()
    logging.getLogger("spec.stack").warning("here", stack_info=True)
    assert "test_stack_info_of_stdlib_record_in_json" in only_record(log_path)["stack_info"]


@pytest.mark.parametrize("method", METHODS)
def test_stacklevel_reports_callers_caller(setup_json, method):
    setup_json()
    capture = capture_root()
    log = get_logger("spec.level")

    def helper():
        getattr(log, method)("from helper", stacklevel=2)

    line = current_line() + 1
    helper()
    (record,) = capture.records
    assert (record.funcName, record.lineno) == ("test_stacklevel_reports_callers_caller", line)


@pytest.mark.parametrize(
    "kwargs", [{"exc_info": False}, {"stack_info": False}, {"stacklevel": 1}]
)
def test_stdlib_keywords_are_not_json_fields(setup_json, log_path, kwargs):
    setup_json()
    get_logger("spec.kw").info("hello", **kwargs)
    assert not set(kwargs) & set(only_record(log_path))


@pytest.mark.parametrize(
    "kwargs", [{"exc_info": False}, {"stack_info": True}, {"stacklevel": 1}]
)
def test_stdlib_keywords_are_not_human_fields(capsys, kwargs):
    setup_console()
    get_logger("spec.kw").info("hello", **kwargs)
    out = capsys.readouterr().out
    assert "hello" in out
    assert all(f"{key}:" not in out for key in kwargs)


# 3. JSON service keys


def log_reserved(source, key, setup):
    fields = {key: "user-value"}
    if source == "global_context":
        setup(global_context=fields)
        get_logger("spec.reserved").info("hello")
        return
    setup()
    if source == "kwargs":
        get_logger("spec.reserved").info("hello", **fields)
    elif source == "log_context":
        with log_context(**fields):
            get_logger("spec.reserved").info("hello")
    else:
        logging.getLogger("spec.reserved").info("hello", extra=fields)


SOURCES = ["kwargs", "log_context", "global_context", "extra"]


@pytest.mark.parametrize("key", RESERVED)
@pytest.mark.parametrize("source", SOURCES)
def test_json_service_keys_are_not_overwritten(setup_json, log_path, source, key):
    log_reserved(source, key, setup_json)
    record = only_record(log_path)
    assert record[f"ctx_{key}"] == "user-value"
    assert record["level"] == "INFO"
    assert record["logger"] == "spec.reserved"
    assert record["timestamp"] != "user-value"
    assert record["message"] == "hello"


@pytest.mark.parametrize("key", RESERVED)
@pytest.mark.parametrize("source", SOURCES)
def test_human_output_keeps_reserved_field_names(capsys, source, key):
    log_reserved(source, key, setup_console)
    out = capsys.readouterr().out
    assert f"| {key}: user-value" in out
    assert f"ctx_{key}" not in out


# 4. No record lost


class Unprintable:
    def __str__(self):
        raise RuntimeError("no str")

    def __repr__(self):
        raise RuntimeError("no repr")


def circular_dict():
    value = {}
    value["self"] = value
    return value


def circular_list():
    value = []
    value.append(value)
    return value


@pytest.mark.parametrize(
    "value",
    [
        {datetime.date(2020, 1, 2): 1},
        {(1, 2): 3},
        circular_dict(),
        circular_list(),
        Unprintable(),
        [Unprintable()],
    ],
    ids=["date_key", "tuple_key", "circular_dict", "circular_list", "unprintable", "nested"],
)
def test_awkward_value_keeps_record(setup_json, log_path, value):
    setup_json()
    get_logger("spec.awkward").info("hello", before="a", bad=value, after=7)
    record = only_record(log_path)
    assert (record["message"], record["before"], record["after"]) == ("hello", "a", 7)
    assert "bad" in record


@pytest.mark.parametrize("value", [float("nan"), float("inf")])
def test_non_finite_float_is_valid_json(setup_json, log_path, value):
    setup_json()
    get_logger("spec.float").info("hello", ratio=value)
    assert only_record(log_path)["ratio"] == str(value)


def test_non_ascii_is_not_escaped(setup_json, log_path):
    setup_json()
    get_logger("spec.unicode").info("Привет", city="Минск 漢")
    text = log_path.read_text(encoding="utf-8")
    assert "Привет" in text
    assert "Минск 漢" in text
    assert "\\u" not in text


@pytest.mark.parametrize(
    "message, value", [("bad \udcff", "ok"), ("hello", "bad \ud800")], ids=["message", "field"]
)
def test_lone_surrogate_keeps_record(setup_json, log_path, message, value):
    setup_json()
    get_logger("spec.surrogate").info(message, data=value, other="kept")
    record = only_record(log_path)
    assert record["other"] == "kept"
    assert record["level"] == "INFO"


# 5. Named loggers


@pytest.mark.parametrize("level", ["debug", "Debug", "DEBUG"])
def test_logger_levels_sets_only_level(log_path, level):
    configure_logging(
        main_handlers=["json_file"],
        json_log_path=str(log_path),
        logger_levels={"spec.named": level},
        force=True,
    )
    logger = logging.getLogger("spec.named")
    assert logger.level == logging.DEBUG
    assert logger.handlers == []
    assert logger.propagate


@pytest.mark.parametrize("factory", [get_logger, logging.getLogger], ids=["boringlog", "stdlib"])
def test_named_logger_written_once_per_handler(log_path, capsys, factory):
    configure_logging(
        main_handlers=["console", "json_file"],
        json_log_path=str(log_path),
        logger_levels={"spec.named": "INFO"},
        global_context={"app": "demo"},
        force=True,
    )
    with log_context(request="r1"):
        factory("spec.named").info("once-marker")
    record = only_record(log_path)
    assert (record["app"], record["request"]) == ("demo", "r1")
    out = capsys.readouterr().out
    assert out.count("once-marker") == 1
    assert "app: demo" in out
    assert "request: r1" in out


def test_named_debug_works_while_root_is_info(log_path):
    configure_logging(
        main_handlers=["json_file"],
        json_log_path=str(log_path),
        logger_levels={"spec.verbose": "DEBUG"},
        force=True,
    )
    get_logger("spec.quiet").debug("hidden")
    get_logger("spec.verbose").debug("shown")
    assert [r["message"] for r in read_json(log_path)] == ["shown"]


@pytest.mark.parametrize("factory", [get_logger, logging.getLogger], ids=["boringlog", "stdlib"])
def test_late_root_handler_sees_named_records(setup_json, factory):
    setup_json(logger_levels={"spec.named": "INFO"})
    capture = capture_root()
    factory("spec.named").info("hello")
    assert [r.getMessage() for r in capture.records] == ["hello"]


def test_reconfigure_moves_previously_named_logger(tmp_path):
    old, new = tmp_path / "old.jsonl", tmp_path / "new.jsonl"
    configure_logging(
        main_handlers=["json_file"],
        json_log_path=str(old),
        logger_levels={"spec.named": "INFO"},
        global_context={"run": "first"},
        force=True,
    )
    logger = logging.getLogger("spec.named")
    logger.info("before")
    configure_logging(
        main_handlers=["json_file"],
        json_log_path=str(new),
        global_context={"run": "second"},
        force=True,
    )
    logger.info("after")
    assert [(r["message"], r["run"]) for r in read_json(old)] == [("before", "first")]
    assert [(r["message"], r["run"]) for r in read_json(new)] == [("after", "second")]


def test_non_propagating_logger_is_routed_once(log_path):
    own = io.StringIO()
    logger = logging.getLogger("spec.uvicorn")
    logger.addHandler(logging.StreamHandler(own))
    logger.propagate = False
    configure_logging(
        main_handlers=["json_file"],
        json_log_path=str(log_path),
        logger_levels={"spec.uvicorn": "INFO"},
        global_context={"app": "demo"},
        force=True,
    )
    logger.info("hello")
    record = only_record(log_path)
    assert (record["message"], record["app"]) == ("hello", "demo")
    assert own.getvalue() == ""


def test_numeric_level(log_path):
    configure_logging(
        main_handlers=["json_file"],
        json_log_path=str(log_path),
        logger_levels={"spec.named": logging.DEBUG},
        force=True,
    )
    get_logger("spec.named").debug("shown")
    assert only_record(log_path)["message"] == "shown"


@pytest.mark.parametrize("name", ["", "root"])
def test_root_in_logger_levels_keeps_handlers(log_path, name):
    configure_logging(
        main_handlers=["json_file"],
        json_log_path=str(log_path),
        logger_levels={name: "WARNING"},
        force=True,
    )
    get_logger("spec.any").info("hidden")
    get_logger("spec.any").warning("shown")
    assert only_record(log_path)["message"] == "shown"


# 6. LOG_LEVEL


@pytest.mark.parametrize(
    "value, expected",
    [
        (None, "INFO"),
        ("", "INFO"),
        ("   ", "INFO"),
        ("debug", "DEBUG"),
        ("  DEBUG  ", "DEBUG"),
        ("\twarning\n", "WARNING"),
        ("Error", "ERROR"),
        ("critical", "CRITICAL"),
    ],
)
def test_log_level_env(monkeypatch, log_path, value, expected):
    if value is not None:
        monkeypatch.setenv("LOG_LEVEL", value)
    configure_logging(main_handlers=["json_file"], json_log_path=str(log_path), force=True)
    log = get_logger("spec.env")
    levels = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
    for level in levels:
        getattr(log, level.lower())("hello")
    assert [r["level"] for r in read_json(log_path)] == levels[levels.index(expected) :]


@pytest.mark.parametrize("value", ["verbose", "LOUD", "info,debug"])
def test_unknown_log_level_raises(monkeypatch, log_path, value):
    monkeypatch.setenv("LOG_LEVEL", value)
    with pytest.raises(ValueError) as error:
        configure_logging(main_handlers=["json_file"], json_log_path=str(log_path), force=True)
    assert "LOG_LEVEL" in str(error.value)
    assert value in str(error.value)


# 7. Console stream


def test_console_uses_stdout_at_configure_time(monkeypatch):
    at_configure, later = io.StringIO(), io.StringIO()
    monkeypatch.setattr(sys, "stdout", at_configure)
    setup_console()
    monkeypatch.setattr(sys, "stdout", later)
    get_logger("spec.stdout").info("hello")
    assert "hello" in at_configure.getvalue()
    assert later.getvalue() == ""


# 8. Logger context is copied


def test_logger_context_is_copied(setup_json, log_path):
    setup_json()
    context = {"user": "alice", "role": "admin"}
    log = get_logger("spec.copy", context=context)
    context["user"] = "mallory"
    del context["role"]
    context["extra"] = 1
    log.info("hello")
    record = only_record(log_path)
    assert (record["user"], record["role"]) == ("alice", "admin")
    assert "extra" not in record


# 9. Generator wrappers

WRAPPERS = pytest.mark.parametrize(
    "wrap",
    [isolate_generator, generator_context(job="j1")],
    ids=["isolate_generator", "generator_context"],
)


@WRAPPERS
def test_generator_return_value_is_preserved(wrap):
    result = object()

    @wrap
    def numbers():
        yield 1
        yield 2
        return result

    def outer():
        value = yield from numbers()
        yield value

    assert list(outer()) == [1, 2, result]


@WRAPPERS
@pytest.mark.parametrize("yields", [0, 1], ids=["before_yield", "after_yield"])
def test_generator_exception_is_unchanged(wrap, yields):
    error = KeyError("boom")

    @wrap
    def failing():
        yield from range(yields)
        raise error

    with pytest.raises(KeyError) as caught:
        list(failing())
    assert caught.value is error


# 10. color_message


@pytest.mark.parametrize("name", ["spec.color", "spec.named"])
def test_color_message_is_not_printed(log_path, capsys, name):
    configure_logging(
        main_handlers=["console", "json_file"],
        json_log_path=str(log_path),
        logger_levels={"spec.named": "INFO"},
        force=True,
    )
    logging.getLogger(name).info("plain", extra={"color_message": "painted-marker", "port": 80})
    record = only_record(log_path)
    assert "color_message" not in record
    assert record["port"] == 80
    out = capsys.readouterr().out
    assert "port: 80" in out
    assert "color_message" not in out
    assert "painted-marker" not in out
