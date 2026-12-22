import io
import json
import logging
import os
import re
import sys

import pytest

import boringlog
from boringlog import configure_logging, get_logger

PRIORITIES = {"debug": 7, "info": 6, "warning": 4, "error": 3, "critical": 2}
PREFIX = re.compile(r"^<\d>")


def is_pytest_handler(handler):
    return type(handler).__module__.startswith("_pytest")


@pytest.fixture(autouse=True)
def clean_logging(monkeypatch):
    monkeypatch.delenv("JOURNAL_STREAM", raising=False)
    monkeypatch.delenv("LOG_LEVEL", raising=False)
    monkeypatch.setattr(sys, "stdout", sys.stdout)
    root = logging.getLogger()
    saved = [h for h in root.handlers if not is_pytest_handler(h)]
    level = root.level
    yield
    Stdout.current = None
    for handler in root.handlers[:]:
        if handler not in saved and not is_pytest_handler(handler):
            root.removeHandler(handler)
            handler.close()
    for handler in saved:
        root.addHandler(handler)
    root.setLevel(level)


class Stdout:
    current = None

    def __init__(self, path):
        self.path = path
        self.file = path.open("w", encoding="utf-8", newline="")
        Stdout.current = self

    @property
    def stream_id(self):
        stat = os.fstat(self.file.fileno())
        return f"{stat.st_dev}:{stat.st_ino}"

    def text(self):
        self.file.flush()
        return self.path.read_bytes().decode("utf-8")

    def lines(self):
        return split_lines(self.text())


def split_lines(text):
    assert text.endswith("\n")
    return text[:-1].split("\n")


def assert_prefixed(lines, priority):
    assert lines
    for line in lines:
        assert line.startswith(f"<{priority}>"), lines
        assert not PREFIX.match(line[3:]), lines


def assert_unprefixed(lines):
    assert lines
    assert not [line for line in lines if PREFIX.match(line)]


def without_time(text):
    return re.sub(r"\d\d:\d\d:\d\d", "HH:MM:SS", text)


@pytest.fixture
def stdout(tmp_path):
    out = Stdout(tmp_path / "stdout.log")
    yield out
    out.file.close()


@pytest.fixture
def journal(stdout, monkeypatch):
    monkeypatch.setenv("JOURNAL_STREAM", stdout.stream_id)
    return stdout


def configure(**kwargs):
    # pytest resets sys.stdout after fixture setup, so replace it here
    if Stdout.current:
        sys.stdout = Stdout.current.file
    configure_logging(force=True, **kwargs)


def human_file(path, formatter="human"):
    return {"class": "logging.FileHandler", "filename": str(path), "formatter": formatter}


def caught():
    try:
        raise ValueError("first\nsecond")
    except ValueError:
        return sys.exc_info()


# Rule 1: every line carries the level's priority

@pytest.mark.parametrize("method, priority", PRIORITIES.items())
def test_standard_level_priority(journal, monkeypatch, method, priority):
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    configure()
    getattr(get_logger("app"), method)("hello")
    lines = journal.lines()
    assert len(lines) == 1
    assert_prefixed(lines, priority)


def test_each_record_has_its_own_priority(journal):
    configure()
    log = get_logger("app")
    log.info("one")
    log.error("two")
    log.warning("three")
    assert [line[:3] for line in journal.lines()] == ["<6>", "<3>", "<4>"]


@pytest.mark.parametrize(
    "message, count",
    [("a\nb", 2), ("a\n\nb", 3), ("\nstarts with newline", 2)],
)
def test_multiline_message(journal, message, count):
    configure()
    get_logger("app").warning(message)
    lines = journal.lines()
    assert len(lines) == count
    assert_prefixed(lines, 4)


def test_message_with_trailing_newline(journal):
    configure()
    get_logger("app").info("tail\n")
    assert_prefixed(journal.lines(), 6)


def test_newline_coming_from_message_argument(journal):
    configure()
    get_logger("app").info("got %s", "a\nb")
    lines = journal.lines()
    assert len(lines) == 2
    assert_prefixed(lines, 6)


@pytest.mark.parametrize("separator", ["\r", "\x0c", "\u2028"])
def test_only_newline_splits_lines(journal, separator):
    configure()
    get_logger("app").info(f"a{separator}b")
    lines = journal.lines()
    assert len(lines) == 1
    assert_prefixed(lines, 6)
    assert lines[0].count("<6>") == 1


def test_multiline_field_value(journal):
    configure()
    get_logger("app").info("hello", payload="alpha\nomega")
    text = journal.text()
    assert "alpha" in text and "omega" in text
    assert_prefixed(journal.lines(), 6)


def test_exception_traceback(journal):
    configure()
    try:
        raise ValueError("first\nsecond")
    except ValueError:
        get_logger("app").exception("failed")
    lines = journal.lines()
    assert "Traceback" in journal.text()
    assert lines[-1].endswith("second")
    assert_prefixed(lines, 3)


def test_exc_info_keeps_record_level(journal):
    configure()
    get_logger("app").warning("failed", exc_info=caught())
    assert "Traceback" in journal.text()
    assert_prefixed(journal.lines(), 4)


def test_stack_info(journal):
    configure()
    get_logger("app").info("where", stack_info=True)
    assert "Stack (most recent call last)" in journal.text()
    assert_prefixed(journal.lines(), 6)


@pytest.mark.parametrize("method, priority", PRIORITIES.items())
def test_stdlib_logger_records(journal, monkeypatch, method, priority):
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    configure()
    getattr(logging.getLogger("third.party"), method)("a\nb")
    lines = journal.lines()
    assert len(lines) == 2
    assert_prefixed(lines, priority)


def test_stdlib_logger_traceback(journal):
    configure()
    logging.getLogger("third.party").error("failed", exc_info=caught())
    assert "Traceback" in journal.text()
    assert_prefixed(journal.lines(), 3)


# Rule 2: custom levels

@pytest.mark.parametrize("level, priority", [(25, 6), (35, 4), (45, 3), (60, 2)])
def test_custom_level_on_console(journal, level, priority):
    configure()
    logging.getLogger("custom").log(level, "hello")
    assert_prefixed(journal.lines(), priority)


@pytest.mark.parametrize(
    "level, priority",
    [
        (1, 7), (5, 7), (9, 7), (10, 7), (19, 7), (20, 6), (25, 6), (29, 6),
        (30, 4), (35, 4), (39, 4), (40, 3), (49, 3), (50, 2), (60, 2), (1000, 2),
    ],
)
def test_priority_by_level_number(level, priority):
    record = logging.LogRecord("app", level, __file__, 1, "hello", (), None)
    assert boringlog.JournaldFormatter().format(record).startswith(f"<{priority}>")


# Rule 3: the text after the prefix is the usual human format

def test_line_layout(journal):
    configure()
    get_logger("app").info("hello", user="bob")
    [line] = journal.lines()
    assert re.fullmatch(r"<6>\d\d:\d\d:\d\d \[INFO\] \[app\]: hello \| user: bob", line)


def test_traceback_lines_are_tab_indented(journal):
    configure()
    try:
        raise KeyError("missing")
    except KeyError:
        get_logger("app").exception("failed")
    lines = journal.lines()
    assert len(lines) > 1
    assert all(line.startswith("<3>\t") for line in lines[1:]), lines


@pytest.mark.parametrize(
    "message, kwargs",
    [
        ("plain", {}),
        ("a\n\nb\n", {}),
        ("fields", {"user": "bob", "note": "x\ny"}),
        ("traceback", {"exc_info": caught()}),
        ("stack", {"stack_info": True}),
    ],
    ids=["plain", "multiline", "fields", "exc_info", "stack_info"],
)
def test_same_as_unprefixed_output(stdout, monkeypatch, message, kwargs):
    outputs = []
    for stream_id in (None, stdout.stream_id):
        if stream_id:
            monkeypatch.setenv("JOURNAL_STREAM", stream_id)
        stdout.file.seek(0)
        stdout.file.truncate()
        configure()
        get_logger("app").error(message, **kwargs)
        outputs.append(without_time(stdout.text()))
    plain, prefixed = outputs
    assert_unprefixed(split_lines(plain))
    assert_prefixed(split_lines(prefixed), 3)
    assert re.sub(r"(?m)^<3>", "", prefixed) == plain


# Rule 4: detection through JOURNAL_STREAM

def test_no_prefix_without_journal_stream(stdout):
    configure()
    get_logger("app").info("hello")
    assert_unprefixed(stdout.lines())


@pytest.mark.parametrize(
    "template",
    [
        "",
        "garbage",
        ":",
        "{dev}",
        "{ino}",
        "{dev}:",
        ":{ino}",
        "{dev}:{ino}:0",
        "{dev}-{ino}",
        "a:b",
        "{dev:#x}:{ino:#x}",
        "{dev}:{other_ino}",
        "{other_dev}:{ino}",
        "{ino}:{dev}",
    ],
)
def test_no_prefix_for_other_journal_stream(stdout, monkeypatch, template):
    stat = os.fstat(stdout.file.fileno())
    value = template.format(
        dev=stat.st_dev,
        ino=stat.st_ino,
        other_dev=stat.st_dev + 1,
        other_ino=stat.st_ino + 1,
    )
    monkeypatch.setenv("JOURNAL_STREAM", value)
    configure()
    get_logger("app").info("hello")
    assert_unprefixed(stdout.lines())


def test_no_prefix_when_inherited_but_redirected(journal, tmp_path):
    redirected = Stdout(tmp_path / "redirected.log")
    with redirected.file:
        configure()
        get_logger("app").info("hello")
        assert_unprefixed(redirected.lines())


def test_variable_set_after_configure_is_ignored(stdout, monkeypatch):
    configure()
    monkeypatch.setenv("JOURNAL_STREAM", stdout.stream_id)
    get_logger("app").info("hello")
    assert_unprefixed(stdout.lines())


def test_variable_removed_after_configure_is_ignored(journal, monkeypatch):
    configure()
    monkeypatch.delenv("JOURNAL_STREAM")
    get_logger("app").info("hello")
    assert_prefixed(journal.lines(), 6)


def test_forced_reconfigure_detects_again(journal, monkeypatch):
    configure()
    monkeypatch.delenv("JOURNAL_STREAM")
    configure()
    get_logger("app").info("hello")
    assert_unprefixed(journal.lines())


# Rule 5: stdout without a usable file descriptor

class WriteOnly:
    def __init__(self):
        self.buffer_ = io.StringIO()

    def write(self, text):
        return self.buffer_.write(text)

    def flush(self):
        pass

    def getvalue(self):
        return self.buffer_.getvalue()


class FilenoRaises(WriteOnly):
    def fileno(self):
        raise OSError("no descriptor")


class BadDescriptor(WriteOnly):
    def fileno(self):
        return 10**6


@pytest.mark.parametrize("factory", [io.StringIO, WriteOnly, FilenoRaises, BadDescriptor])
def test_stream_without_descriptor(monkeypatch, factory):
    stream = factory()
    monkeypatch.setattr(sys, "stdout", stream)
    monkeypatch.setenv("JOURNAL_STREAM", "1:1")
    configure()
    get_logger("app").info("hello")
    lines = split_lines(stream.getvalue())
    assert "hello" in lines[0]
    assert_unprefixed(lines)


def test_closed_stdout_does_not_raise(journal):
    journal.file.close()
    configure()


def test_missing_stdout_does_not_raise(monkeypatch):
    stderr = io.StringIO()
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", stderr)
    monkeypatch.setenv("JOURNAL_STREAM", "1:1")
    configure()
    get_logger("app").info("hello")
    assert "<6>" not in stderr.getvalue()


# Rule 6: only the built-in console handler

@pytest.mark.parametrize("handlers", [["console", "json_file"], ["json_file", "console"]])
def test_json_file_has_no_prefix(journal, tmp_path, handlers):
    path = tmp_path / "logs.jsonl"
    configure(main_handlers=handlers, json_log_path=str(path))
    get_logger("app").error("a\nb", exc_info=caught())
    records = split_lines(path.read_text(encoding="utf-8"))
    assert len(records) == 1
    assert "<3>" not in records[0]
    json.loads(records[0])
    assert_prefixed(journal.lines(), 3)


@pytest.mark.parametrize("handlers", [None, ["console", "json_file"]])
def test_human_extra_handler_has_no_prefix(journal, tmp_path, handlers):
    path = tmp_path / "extra.log"
    configure(
        main_handlers=handlers,
        extra_handlers={"extra": human_file(path)},
        json_log_path=str(tmp_path / "logs.jsonl"),
    )
    get_logger("app").error("a\nb", exc_info=caught(), stack_info=True)
    extra = path.read_text(encoding="utf-8")
    assert "<3>" not in extra
    assert_prefixed(journal.lines(), 3)
    assert without_time(re.sub(r"(?m)^<3>", "", journal.text())) == without_time(extra)


# Rule 7: the public formatter

def test_formatter_is_a_logging_formatter():
    assert isinstance(boringlog.JournaldFormatter(), logging.Formatter)


def test_formatter_prefixes_every_line_without_journal():
    record = logging.LogRecord("app", logging.ERROR, __file__, 1, "a\nb", (), caught())
    lines = boringlog.JournaldFormatter().format(record).split("\n")
    assert len(lines) > 3
    assert_prefixed(lines, 3)


def test_formatter_gives_same_result_twice():
    record = logging.LogRecord("app", logging.ERROR, __file__, 1, "a\nb", (), caught())
    formatter = boringlog.JournaldFormatter()
    assert formatter.format(record) == formatter.format(record)


def test_journald_formatter_name_in_extra_handler(stdout, tmp_path):
    path = tmp_path / "extra.log"
    configure(extra_handlers={"extra": human_file(path, "journald")})
    get_logger("app").warning("a\nb")
    lines = split_lines(path.read_text(encoding="utf-8"))
    assert len(lines) == 2
    assert_prefixed(lines, 4)
    assert_unprefixed(stdout.lines())


def test_journald_extra_handler_does_not_double_console_prefix(journal, tmp_path):
    path = tmp_path / "extra.log"
    configure(extra_handlers={"extra": human_file(path, "journald")})
    get_logger("app").error("failed", exc_info=caught())
    assert_prefixed(split_lines(path.read_text(encoding="utf-8")), 3)
    assert_prefixed(journal.lines(), 3)
