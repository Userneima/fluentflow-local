"""Every call to a model, one row each (``model_calls``), and what a task's
calls add up to.

The row is written where the call leaves this machine, not where a step
starts: the OpenAI-compatible client (``ai_client``), the picture model the
cut judge calls directly (``cut_judge``), the Anthropic key (``claude_text``,
``claude_vision``, ``cut_judge``) and the subscription command line
(``claude_code_note``). Each of them wraps its request in ``call``. A new step
needs nothing here.

Which task and step a call worked for travels to those exits in a context
variable. ``task_steps.start`` sets it for the code that runs the step; the
functions that do a step's work on request (cut again, rewrite the note) set it
themselves with ``scope``; ``item`` names the part of the step (``判断结尾``,
``查漏``). Work handed to another thread takes the variable with it only through
``carry`` or ``CarryingExecutor``: a thread started any other way records its
calls as not belonging to any step, which the processing report shows rather
than hides.

Only tokens are stored. Money is worked out when it is shown, from the price
table in ``model_prices.json`` (decision 6.44), in the currency each
provider bills (DeepSeek's Chinese platform in yuan, Anthropic in dollars): a price that changes changes
the figure for every call made at that price, and a model without a price shows
its tokens and no figure. Calls through the Claude subscription cost nothing
per call; the dollar figure the command line reports is the API price of the
same tokens and is kept only to be shown as that.

Recording never costs the task: a row that cannot be written is logged and the
call's answer goes back as if nothing happened.

Two switches for test runs on real data (decision 8.11), both checked here and
nowhere else. A budget (``FLUENTFLOW_TEST_MAX_CALLS``, ``FLUENTFLOW_TEST_MAX_USD``,
``FLUENTFLOW_TEST_MAX_CNY``) bounds what this run of the service may call: past
it (the money limit in the currency the call's provider bills), ``call`` refuses before the request leaves, records the refusal and raises
``BudgetExceeded``; the step it was for ends failed with that reason
(``task_steps.finish`` asks ``budget_refused``). Money is counted at API prices,
subscription calls included, and a call without a price counts only as a call.
The fake model (``fake_model``) makes every exit answer with fixed content: the
call is recorded under the provider ``fake`` and counts against no budget.
"""

from __future__ import annotations

import asyncio
import contextvars
import functools
import inspect
import json
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator
from urllib.parse import urlparse

from backend.core import job_store
from backend.core.ai_usage import extract_token_usage

logger = logging.getLogger(__name__)

KEY = "key"
SUBSCRIPTION = "subscription"
ANTHROPIC = "anthropic"


@dataclass(frozen=True)
class Scope:
    task_id: str | None = None
    step: str | None = None
    item: str | None = None


_SCOPE: contextvars.ContextVar[Scope | None] = contextvars.ContextVar("fluentflow_model_scope", default=None)


def current() -> Scope:
    return _SCOPE.get() or Scope()


def enter_step(task_id: str, step: str) -> None:
    """From here on in this context, calls work for ``step`` of ``task_id``
    (``task_steps.start``)."""
    _SCOPE.set(Scope(task_id, step))


def leave_step(task_id: str, step: str) -> None:
    """The step ended (``task_steps.finish``): later calls in this context
    belong to the task but to no step, unless another step starts."""
    now = current()
    if now.task_id == task_id and now.step == step:
        _SCOPE.set(Scope(task_id))


@contextmanager
def scope(task_id: str | None, step: str | None, item: str | None = None) -> Iterator[None]:
    """The block works for ``step`` of ``task_id``: the functions that do a
    step's work, whoever asked for it."""
    token = _SCOPE.set(Scope(task_id, step, item))
    try:
        yield
    finally:
        _SCOPE.reset(token)


@contextmanager
def item(label: str) -> Iterator[None]:
    """The block is this part of the current step (``判断结尾``)."""
    now = current()
    token = _SCOPE.set(Scope(now.task_id, now.step, label))
    try:
        yield
    finally:
        _SCOPE.reset(token)


@contextmanager
def part_of(step: str, label: str | None = None) -> Iterator[None]:
    """The block is always ``step``'s work (``label`` the part of it), for
    whichever task the context names: the transcript's corrections, the cut's
    judgement, the note and its check. Used on the functions that do that work,
    so a call is put in its step even when the code that called it is in
    another (the pipeline writes some notes while the correction step is open).
    """
    now = current()
    token = _SCOPE.set(Scope(now.task_id, step, label))
    try:
        yield
    finally:
        _SCOPE.reset(token)


def works_for(step: str, item_label: str | None = None) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Decorates a function that does ``step``'s work for the task named by
    its ``task_id`` argument (first, or by keyword), whoever called it: the
    task's own run, or a run again on request (cut again, rewrite the note,
    an agent's operation)."""

    def wrap(fn: Callable[..., Any]) -> Callable[..., Any]:
        def task_of(args: tuple[Any, ...], kwargs: dict[str, Any]) -> str | None:
            value = kwargs.get("task_id", args[0] if args else None)
            return str(value) if value else None

        if inspect.iscoroutinefunction(fn):
            @functools.wraps(fn)
            async def run_async(*args: Any, **kwargs: Any) -> Any:
                with scope(task_of(args, kwargs), step, item_label):
                    return await fn(*args, **kwargs)
            return run_async

        @functools.wraps(fn)
        def run(*args: Any, **kwargs: Any) -> Any:
            with scope(task_of(args, kwargs), step, item_label):
                return fn(*args, **kwargs)
        return run

    return wrap


def carry(fn: Callable[..., Any], *, task_id: str | None = None, step: str | None = None) -> Callable[..., Any]:
    """``fn``, run on whatever thread with the task and step it was handed
    over with, or with ``task_id`` and ``step`` when given (a route doing a
    step's work on request). Each run gets its own copy, so one function can
    run on several threads at once."""
    context = contextvars.copy_context()

    def inside(*args: Any, **kwargs: Any) -> Any:
        if task_id is None:
            return fn(*args, **kwargs)
        with scope(task_id, step):
            return fn(*args, **kwargs)

    @functools.wraps(fn)
    def run(*args: Any, **kwargs: Any) -> Any:
        return context.copy().run(inside, *args, **kwargs)

    return run


class CarryingExecutor(ThreadPoolExecutor):
    """A thread pool whose work keeps the task and step it was submitted with."""

    def submit(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any):  # type: ignore[override]
        return super().submit(carry(fn), *args, **kwargs)


# How far a step that asks the model in batches has got, in the task's
# metadata: ``{"stage", "done", "total", "last_answer_at", "waiting_since",
# "updated_at"}``. The card measures a wait on the model from when the oldest
# request still out was sent, not from the start of the step: the word-list
# correction of a 40,000-character lecture is 14 batches, four at a time, and
# passed four minutes with every answer on time, which the card then called
# slow (review, 2026-11-26). Not from the last answer either: one batch stuck
# while the other workers kept answering was hidden that way (second review,
# 2026-11-26).
MODEL_BATCHES = "model_batches"


def _stamp(moment: datetime) -> str:
    return moment.astimezone().isoformat(timespec="seconds")


def record_batches(stage: str, done: int, total: int, *, answered: bool = True,
                   waiting_since: datetime | None = None) -> None:
    """``done`` of ``total`` batches of ``stage`` have answered, for the task
    the context names; ``answered`` is false for the count at the start, which
    has no answer to date. ``waiting_since`` is when the oldest request still
    out was sent; left out while batches remain, the next one goes out now
    (a caller asking one batch at a time). Never raises: a progress line must
    not end a step."""
    task_id = current().task_id
    if not task_id or total <= 0:
        return
    now = utc_now()
    record: dict[str, Any] = {"stage": stage, "done": done, "total": total, "updated_at": _stamp(now)}
    if answered:
        record["last_answer_at"] = _stamp(now)
    if waiting_since is not None or done < total:
        record["waiting_since"] = _stamp(waiting_since or now)
    try:
        job_store.update_job_metadata(task_id, {MODEL_BATCHES: record})
    except Exception as exc:  # noqa: BLE001 - see above
        logger.debug("Batch progress not recorded for %s: %s", task_id, exc)


def stoppable_map(fn: Callable[[Any], Any], items: Iterable[Any], *, workers: int,
                  check_stop: Callable[[], None], stage: str | None = None) -> list[Any]:
    """``fn`` over ``items`` on up to ``workers`` threads that keep the task
    and step, results in order, the first failure (in order) raised: what
    ``list(CarryingExecutor(...).map(fn, items))`` gives, except that it does
    not wait for requests already sent once the step is stopped.
    ``check_stop`` raises when it is: a request sent over HTTP cannot be called
    back, and waiting for its answer kept a stopping service alive for 165
    seconds (2026-10-26). The threads are daemons, so a service that exits
    does not wait for them either; an answer that still comes back while it
    runs is kept for the step (``model_answers``).

    With ``stage``, how many items have answered is recorded as they do
    (``record_batches``).
    """
    queue = list(items)
    if not queue:
        return []
    if stage:
        record_batches(stage, 0, len(queue), answered=False)
    results: list[Any] = [None] * len(queue)
    errors: dict[int, BaseException] = {}
    lock = threading.Lock()
    finished = threading.Event()
    state = {"next": 0, "done": 0}
    # When each request still out was sent, for ``waiting_since``.
    sent: dict[int, datetime] = {}

    def work() -> None:
        while True:
            with lock:
                index = state["next"]
                if index >= len(queue):
                    return
                state["next"] += 1
                sent[index] = utc_now()
            try:
                results[index] = fn(queue[index])
            except BaseException as exc:  # noqa: BLE001 - raised to the caller below
                errors[index] = exc
            with lock:
                sent.pop(index, None)
                state["done"] += 1
                if stage and index not in errors:
                    # Under the lock, so the counts land in order.
                    record_batches(stage, state["done"], len(queue),
                                   waiting_since=min(sent.values()) if sent else None)
                if state["done"] == len(queue):
                    finished.set()

    for number in range(max(1, min(workers, len(queue)))):
        threading.Thread(target=carry(work), name=f"model-call-{number}", daemon=True).start()
    while not finished.wait(0.2):
        check_stop()
    if errors:
        raise errors[min(errors)]
    return results


class ServiceStopping(asyncio.CancelledError):
    """The service is stopping and this thread stopped waiting for a model's
    answer. A cancellation, not a failure: the ``except Exception`` that turns
    a failed request into a failed note or check lets it through, and the
    step stays open for the restart to carry on (decision 6.42)."""


def stop_if_asked() -> None:
    """Raise when the work on this thread is to stop before its next model
    request: ``ServiceStopping`` when the service is stopping (the step stays
    open for the restart), ``task_stop.StepStopped`` when the user stopped
    the step of the task this thread works for (recorded as stopped). The
    service is asked first: a stopping service stops every task too."""
    from backend.core import task_stop

    if task_stop.shutting_down():
        raise ServiceStopping("服务正在停止，这次模型请求没有发出。")
    if task_stop.stopped_here():
        raise task_stop.StepStopped("这一步已停下，这次模型请求没有发出。")


def unless_stopping(ask: Callable[[], Any]) -> Any:
    """``ask()``, on a thread a stopping service or a stopped step does not
    wait for.

    The request is sent on a daemon thread and the caller waits for it here;
    once the service starts stopping (``task_stop.shutdown``) the caller
    raises ``ServiceStopping`` instead of waiting for the answer, and once
    the user stops the step of the task the caller works for
    (``task_stop.request``) it raises ``task_stop.StepStopped``; nothing new
    is sent after either (``stop_if_asked``). ``ask`` must do no more than
    the request and keep its answer (``model_answers``): the thread is
    dropped where it is when the process exits, so nothing a user would lose
    (a note file, a task record) may be written on it. Every exit asking a
    model with text goes through here by way of ``model_answers.remembered``;
    it used to be done on the note's, the check's and the cut judge's own
    threads, which a stopping service waits for, and one request in flight
    held its exit for 25 seconds with the fake model (2026-11-06), a minute
    or two with a real one. A stopped step used to wait for the request in
    flight and then write and check every part after it (2026-11-25).
    """
    from backend.core import task_stop

    stop_if_asked()
    # The stop of the run this work is bound to, not the task's latest: a
    # later run of the task gets an event of its own (``task_stop.begin``).
    stopped = task_stop.bound_event()
    outcome: dict[str, Any] = {}
    answered = threading.Event()

    def run() -> None:
        try:
            # Asked again right before sending, on the request's own thread:
            # a stop made between the check above and this thread starting
            # used to send the request all the same (OpenCode review,
            # 2026-11-26).
            if task_stop.shutting_down():
                raise ServiceStopping("服务正在停止，这次模型请求没有发出。")
            if stopped is not None and stopped.is_set():
                raise task_stop.StepStopped("这一步已停下，这次模型请求没有发出。")
            outcome["answer"] = ask()
        except BaseException as exc:  # noqa: BLE001 - raised to the caller below
            outcome["error"] = exc
        finally:
            answered.set()

    threading.Thread(target=carry(run), name="model-request", daemon=True).start()
    while not answered.wait(0.2):
        if task_stop.shutting_down():
            raise ServiceStopping("服务正在停止，没有等这次模型请求回来。")
        if stopped is not None and stopped.is_set():
            raise task_stop.StepStopped("这一步已停下，没有等这次模型请求回来。")
    if "error" in outcome:
        raise outcome["error"]
    return outcome.get("answer")


# ── recording ──────────────────────────────────────────────────────────────

@dataclass
class Call:
    """One request, filled in by the exit that makes it."""

    provider: str
    model: str
    billing: str
    input_tokens: int | None = None
    cached_input_tokens: int = 0
    cache_write_tokens: int = 0
    output_tokens: int | None = None
    reported_cost_usd: float | None = None
    # A request the provider answered with a refusal rather than an error
    # raised (an HTTP status read by hand).
    refused: str | None = None
    # The fake model answers instead of the provider: the exit sends nothing.
    fake: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    def openai(self, response: Any) -> None:
        """An OpenAI-compatible response's ``usage``: the prompt counts the
        cached part, DeepSeek or OpenAI style."""
        usage = extract_token_usage(provider=self.provider, model=self.model, response=response)
        if usage is None:
            return
        self.input_tokens = usage.input_tokens
        self.cached_input_tokens = usage.cached_input_tokens
        self.output_tokens = usage.output_tokens

    def anthropic(self, message: Any) -> None:
        """Anthropic counts the cache apart from the input; stored here as one
        prompt with its cached and cache-written parts."""
        self.claude_usage(getattr(message, "usage", None))

    def claude_usage(self, usage: Any) -> None:
        def read(name: str) -> int:
            value = usage.get(name) if isinstance(usage, dict) else getattr(usage, name, None)
            return value if isinstance(value, int) and not isinstance(value, bool) else 0

        if usage is None:
            return
        fresh, hits, writes = read("input_tokens"), read("cache_read_input_tokens"), read("cache_creation_input_tokens")
        self.input_tokens = fresh + hits + writes
        self.cached_input_tokens = hits
        self.cache_write_tokens = writes
        self.output_tokens = read("output_tokens")

    def command_line(self, payload: dict[str, Any]) -> None:
        """The subscription command line's result event: its tokens, the model
        it resolved and the API-price figure it reports."""
        self.claude_usage(payload.get("usage") if isinstance(payload.get("usage"), dict) else None)
        models = payload.get("modelUsage")
        if isinstance(models, dict) and models:
            self.model = str(max(models, key=lambda name: (models[name] or {}).get("outputTokens", 0)
                                 if isinstance(models[name], dict) else 0))
        cost = payload.get("total_cost_usd")
        if isinstance(cost, (int, float)) and not isinstance(cost, bool):
            self.reported_cost_usd = float(cost)


class StopStreaming(Exception):
    """The reader deliberately stopped an answer, not a provider failure."""


@contextmanager
def call(provider: str, model: str, billing: str = KEY) -> Iterator[Call]:
    """Around one request at an exit: records it, answered or not. With the
    fake model on, ``fake`` is set and the exit answers from ``fake_model``;
    past this run's budget, the request is refused here."""
    from backend.core import fake_model

    record_of = Call(provider=provider or "unknown", model=model or "unknown", billing=billing)
    # Priced by when it was asked: a long call that runs past the end of
    # DeepSeek's peak hours is billed at the price it started under.
    at = utc_now()
    if fake_model.enabled():
        record_of.provider = record_of.billing = FAKE
        record_of.fake = True
        if fake_model.answer_seconds():
            time.sleep(fake_model.answer_seconds())
    else:
        _admit(record_of, at)
    started = time.perf_counter()
    try:
        yield record_of
    except StopStreaming:
        _record(record_of, at, time.perf_counter() - started, ok=False, error="已停下")
        raise
    except BaseException as exc:
        _record(record_of, at, time.perf_counter() - started, ok=False, error=str(exc) or type(exc).__name__)
        raise
    _record(record_of, at, time.perf_counter() - started, ok=not record_of.refused, error=record_of.refused)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _record(made: Call, at: datetime, seconds: float, *, ok: bool, error: str | None = None) -> None:
    where = current()
    row = dict(
        created_at=at.isoformat(timespec="seconds"),
        task_id=where.task_id, step=where.step, item=where.item,
        provider=made.provider, model=made.model, billing=made.billing,
        input_tokens=made.input_tokens, cached_input_tokens=made.cached_input_tokens,
        cache_write_tokens=made.cache_write_tokens, output_tokens=made.output_tokens,
        duration_ms=int(seconds * 1000), ok=ok, error=(error or "")[:300] or None,
        reported_cost_usd=made.reported_cost_usd,
    )
    if not made.fake:
        _charge(row)
    try:
        job_store.insert_model_call(**row)
    except Exception:  # noqa: BLE001 - the call's answer matters more than its record
        logger.warning("could not record a model call (%s %s)", made.provider, made.model, exc_info=True)


# ── this run's budget (decision 8.11) ──────────────────────────────────────

FAKE = "fake"
BUDGET_EXCEEDED = "超出这次测试的模型预算"
BUDGET_ENV = {"calls": "FLUENTFLOW_TEST_MAX_CALLS", "USD": "FLUENTFLOW_TEST_MAX_USD", "CNY": "FLUENTFLOW_TEST_MAX_CNY"}


class BudgetExceeded(RuntimeError):
    """A call refused because this run's test budget is used up."""


_budget_lock = threading.Lock()
_spent: dict[str, float] = {"calls": 0, "USD": 0.0, "CNY": 0.0}
# Steps a call was refused in, until the step ends: (task, step).
_refused_in: set[tuple[str | None, str | None]] = set()


def budget() -> dict[str, float] | None:
    """This run's limits by kind (``calls``, ``USD``, ``CNY``), as set when
    the service started; None when none is set."""
    limits: dict[str, float] = {}
    for kind, name in BUDGET_ENV.items():
        raw = (os.environ.get(name) or "").strip()
        if not raw:
            continue
        try:
            limits[kind] = float(raw)
        except ValueError:
            logger.warning("%s=%r is not a number; no limit set from it", name, raw)
    return limits or None


def spent() -> dict[str, float]:
    """What this run has called and spent so far, at API prices."""
    with _budget_lock:
        return dict(_spent)


def api_price(row: dict[str, Any]) -> tuple[str, float] | None:
    """What a call costs at API prices, subscription calls included: the
    figure the subscription command line reported (it covers every model the
    command line used), else the price table."""
    if row.get("reported_cost_usd") is not None:
        return "USD", float(row["reported_cost_usd"])
    return cost({**row, "billing": KEY})


def _admit(made: Call, at: datetime) -> None:
    """Refuse the call when this run's budget is used up; else count it."""
    limits = budget()
    if limits is None:
        return
    # A money limit holds back only the calls billed in its currency: a yuan
    # limit used up still lets a Claude call through, a dollar one does not.
    found = (prices().get("providers") or {}).get(made.provider)
    currency = str(found.get("currency") or "") if isinstance(found, dict) else ""
    with _budget_lock:
        over = [(kind, limit) for kind, limit in limits.items()
                if kind in ("calls", currency) and _spent.get(kind, 0.0) >= limit]
        if not over:
            _spent["calls"] += 1
            return
        where = current()
        _refused_in.add((where.task_id, where.step))
    used = "、".join(f"{kind} {_spent.get(kind, 0):g}/{limit:g}" for kind, limit in over)
    _record(made, at, 0.0, ok=False, error=f"{BUDGET_EXCEEDED}（{used}）")
    raise BudgetExceeded(f"{BUDGET_EXCEEDED}（{used}），这次调用没有发出。")


def _charge(row: dict[str, Any]) -> None:
    if budget() is None or not row.get("ok") and row.get("input_tokens") is None:
        return
    priced = api_price(row)
    if priced is None:
        return
    currency, amount = priced
    with _budget_lock:
        _spent[currency] = _spent.get(currency, 0.0) + amount


def budget_refused(task_id: str | None, step: str | None) -> bool:
    """Whether a call of this step was refused for the budget; asked once,
    when the step ends (``task_steps.finish``)."""
    with _budget_lock:
        found = (task_id, step) in _refused_in
        _refused_in.discard((task_id, step))
    return found


def test_run() -> dict[str, Any]:
    """Whether this run is a test run: the fake model, the budget and what
    it has used, and whether it runs on a copy of the task database (``/health``, the settings page's 需要你处理)."""
    from backend.core import fake_model

    from backend.core import test_copy

    limits = budget()
    return {"fake_model": fake_model.enabled(), "budget": limits, "spent": spent() if limits else None,
            "test_copy": test_copy.enabled()}


def reset_budget() -> None:
    """Back to nothing spent (tests)."""
    with _budget_lock:
        _spent.update({"calls": 0, "USD": 0.0, "CNY": 0.0})
        _refused_in.clear()


def provider_of_base_url(base_url: str) -> str:
    """The provider behind an OpenAI-compatible address: one FluentFlow knows
    by name, else the address's host."""
    from backend.core import text_providers

    base = str(base_url or "").rstrip("/")
    for entry in text_providers.PROVIDERS.values():
        if base in (text_providers.base_url(entry).rstrip("/"), entry.base_url.rstrip("/")):
            return entry.id
    return urlparse(base).hostname or "unknown"


# ── prices ─────────────────────────────────────────────────────────────────

PRICES_PATH = Path(__file__).with_name("model_prices.json")


@functools.lru_cache(maxsize=1)
def prices() -> dict[str, Any]:
    return json.loads(PRICES_PATH.read_text(encoding="utf-8"))


def _when(stamp: Any) -> datetime | None:
    """A stored time. The price table writes its zone; a call's time without
    one is UTC, as ``insert_model_call`` stores it."""
    try:
        moment = datetime.fromisoformat(str(stamp))
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _peak(provider: dict[str, Any], moment: datetime) -> bool:
    hours = provider.get("peak_hours_utc")
    if not hours:
        return False
    utc = moment.astimezone(timezone.utc)
    if provider.get("peak_weekdays_only") and utc.weekday() >= 5:
        return False
    minute = utc.hour * 60 + utc.minute
    for start, end in hours:
        low, high = (int(part[:2]) * 60 + int(part[3:]) for part in (start, end))
        if low <= minute < high:
            return True
    return False


def unit_prices(provider: str, model: str, stamp: Any) -> tuple[str, dict[str, float]] | None:
    """The currency and the price per million tokens of each kind, for this
    call; None when the table has no price for it."""
    moment = _when(stamp)
    found = (prices().get("providers") or {}).get(provider)
    if moment is None or not isinstance(found, dict):
        return None
    chosen = None
    for entry in found.get("prices") or []:
        if model not in entry.get("models", []):
            continue
        since = _when(entry.get("from"))
        if since is not None and since <= moment and (chosen is None or since >= _when(chosen.get("from"))):
            chosen = entry
    if chosen is None:
        return None
    tier = chosen.get("off_peak") if chosen.get("off_peak") and not _peak(found, moment) else chosen.get("per_million")
    return (str(found.get("currency") or "USD"), dict(tier)) if tier else None


def cost(row: dict[str, Any]) -> tuple[str, float] | None:
    """What a call made with a key cost, in the provider's currency, by the
    price table; None without a price (or without token counts). Calls
    through the subscription are not priced."""
    if row.get("billing") != KEY or row.get("input_tokens") is None:
        return None
    found = unit_prices(str(row.get("provider") or ""), str(row.get("model") or ""), row.get("created_at"))
    if found is None:
        return None
    currency, unit = found
    total = int(row.get("input_tokens") or 0)
    hits = int(row.get("cached_input_tokens") or 0)
    writes = int(row.get("cache_write_tokens") or 0)
    fresh = max(total - hits - writes, 0)
    amount = (
        fresh * unit.get("input", 0)
        + hits * unit.get("cached_input", unit.get("input", 0))
        + writes * unit.get("cache_write", unit.get("input", 0))
        + int(row.get("output_tokens") or 0) * unit.get("output", 0)
    )
    return currency, amount / 1_000_000


# ── what a task's calls add up to ──────────────────────────────────────────

def _empty() -> dict[str, Any]:
    return {
        "calls": 0, "failed_calls": 0, "stopped_calls": 0, "input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0,
        "cost": {}, "unpriced_calls": 0, "subscription_calls": 0, "reported_cost_usd": None,
        "models": [], "failure": None, "fake_calls": 0,
    }


_FAILURES = (
    (("402", "insufficient balance", "insufficient_quota", "credit balance"), "账户余额不足"),
    (("401", "invalid api key", "authentication", "invalid x-api-key"), "Key 不对"),
    (("429", "rate limit", "usage limit", "too many requests"), "被限流或额度用完"),
    ((BUDGET_EXCEEDED,), BUDGET_EXCEEDED),
    (("timed out", "timeout", "超过"), "超时没有返回"),
)


def failure_text(error: Any) -> str:
    """A failed call's reason as the page says it: the provider's answer
    sorted into what the user can do about it, else its first words."""
    raw = str(error or "").strip()
    lowered = raw.lower()
    for marks, text in _FAILURES:
        if any(mark in lowered for mark in marks):
            return text
    return raw[:80] or "没有成功"


def _add(total: dict[str, Any], row: dict[str, Any]) -> None:
    total["calls"] += 1
    if not row.get("ok") and row.get("error") in {"已停下", "StopStreaming"}:
        total["stopped_calls"] += 1
    elif not row.get("ok"):
        total["failed_calls"] += 1
        total["failure"] = failure_text(row.get("error"))
    for name in ("input_tokens", "cached_input_tokens", "output_tokens"):
        total[name] += int(row.get(name) or 0)
    model = str(row.get("model") or "")
    if model and model not in total["models"]:
        total["models"].append(model)
    if row.get("provider") == FAKE:
        total["fake_calls"] += 1
        return
    if row.get("billing") == SUBSCRIPTION:
        total["subscription_calls"] += 1
        if row.get("reported_cost_usd") is not None:
            total["reported_cost_usd"] = (total["reported_cost_usd"] or 0.0) + float(row["reported_cost_usd"])
        return
    priced = cost(row)
    if priced is None:
        # A failed call that reported nothing cost nothing to price.
        if row.get("input_tokens") is not None or row.get("ok"):
            total["unpriced_calls"] += 1
        return
    currency, amount = priced
    total["cost"][currency] = total["cost"].get(currency, 0.0) + amount


UNATTRIBUTED = "unattributed"
UNATTRIBUTED_LABEL = "没归到步骤"


def summarize(task_id: str, rows: Iterable[dict[str, Any]] | None = None) -> dict[str, Any]:
    """A task's calls: the total, then each step in the task's order with its
    parts, then the calls that belong to no step."""
    from backend.core import task_steps

    found = list(rows) if rows is not None else job_store.list_model_calls(task_id)
    total = _empty()
    steps: dict[str, dict[str, Any]] = {}
    for row in found:
        _add(total, row)
        name = str(row.get("step") or "") or UNATTRIBUTED
        step = steps.setdefault(name, {**_empty(), "step": name, "items": {}})
        _add(step, row)
        if row.get("item"):
            part = step["items"].setdefault(str(row["item"]), {**_empty(), "item": str(row["item"])})
            _add(part, row)
    order = {name: index for index, name in enumerate(task_steps.ORDER)}
    listed = []
    for name in sorted(steps, key=lambda name: order.get(name, len(order))):
        step = steps[name]
        step["label"] = task_steps.LABELS.get(name, UNATTRIBUTED_LABEL)
        step["items"] = list(step["items"].values())
        listed.append(step)
    return {"total": total, "steps": listed, "prices_checked": prices().get("checked")}


OUTSIDE_TASKS_LABEL = "不属于哪条录像"


def outside_tasks(rows: Iterable[dict[str, Any]] | None = None) -> dict[str, Any]:
    """The calls that belong to no task: the settings page's key check, the
    note style drawn from the user's edits, and any call whose thread lost
    its task. Their total, and each kind (its part's name, or 没归到步骤)."""
    found = list(rows) if rows is not None else job_store.list_model_calls(without_task=True)
    total = _empty()
    kinds: dict[str, dict[str, Any]] = {}
    for row in found:
        _add(total, row)
        name = str(row.get("item") or "") or UNATTRIBUTED_LABEL
        _add(kinds.setdefault(name, {**_empty(), "item": name}), row)
    return {"total": total, "items": list(kinds.values()), "prices_checked": prices().get("checked")}


def outside_tasks_or_none() -> dict[str, Any] | None:
    try:
        return outside_tasks()
    except Exception:  # noqa: BLE001 - the rest of the answer stands
        logger.warning("could not read the model calls outside tasks", exc_info=True)
        return None


def for_task(task_id: str) -> dict[str, Any] | None:
    """``summarize`` for the page and agents; None when the record cannot be
    read, which leaves the rest of the answer as it was."""
    try:
        return summarize(task_id)
    except Exception:  # noqa: BLE001 - the task's own data comes first
        logger.warning("could not read the model calls of %s", task_id, exc_info=True)
        return None


__all__ = [
    "ANTHROPIC", "BUDGET_EXCEEDED", "BudgetExceeded", "CarryingExecutor", "FAKE", "api_price", "budget",
    "MODEL_BATCHES", "budget_refused", "record_batches", "reset_budget", "ServiceStopping", "spent", "stop_if_asked", "stoppable_map", "unless_stopping", "test_run", "KEY", "SUBSCRIPTION", "UNATTRIBUTED", "UNATTRIBUTED_LABEL",
    "OUTSIDE_TASKS_LABEL", "call", "carry", "cost", "current", "enter_step", "for_task", "outside_tasks",
    "outside_tasks_or_none", "item", "leave_step", "part_of", "prices",
    "provider_of_base_url", "scope", "summarize", "unit_prices", "works_for",
]
