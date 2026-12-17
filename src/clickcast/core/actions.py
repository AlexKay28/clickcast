"""Action engine — execute a single scenario step atomically."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from clickcast.core.session import Locator, PlaywrightTimeoutError, Session, WaitArg

# Selector shapes whose failures benefit from suggest_candidates hints
# (see #114). We only augment click-shaped step errors — a scroll/wait/goto
# failure is orthogonal and would just add noise.
_HINTABLE_ACTIONS: frozenset[str] = frozenset({"click", "dblclick", "hover", "type"})

# Substrings in Playwright error messages that indicate the selector didn't
# resolve to anything. TimeoutError classes and this text are the two
# canonical "we couldn't find the element" signals.
_LOCATOR_MISSING_MARKERS: tuple[str, ...] = ("locator resolved to 0 elements",)


def _is_locator_missing(text: str) -> bool:
    """Recognize an absent target without mistaking visibility drift for absence."""
    lower = text.lower()
    if any(marker in lower for marker in _LOCATOR_MISSING_MARKERS):
        return True
    return "waiting for locator" in lower and "to be visible" not in lower


# Process-wide flag toggled by the CLI's `--dump-elements` option. When set,
# the failure hook appends the full discover() list to the error string
# (default is just the top-5 candidates). Kept module-scope because the
# CLI layer can't reach into the action executor otherwise — actions.py
# is called deep inside auto/run and doesn't take a CLI-flags param.
_dump_elements_on_failure: bool = False


def set_dump_elements(enabled: bool) -> None:
    """Enable/disable full-element dump on failure (see ``--dump-elements``).

    Called from the CLI; safe to flip on/off between runs. Independent of
    the top-5 hint block, which is always attached.
    """
    global _dump_elements_on_failure
    _dump_elements_on_failure = enabled


def _dump_enabled() -> bool:
    return _dump_elements_on_failure


__all__ = [
    "ActionResult",
    "BaseStep",
    "ClickStep",
    "DblClickStep",
    "EvaluateStep",
    "GotoStep",
    "HoverStep",
    "PressStep",
    "ScreenshotStep",
    "ScrollStep",
    "SelectStep",
    "Step",
    "TypeStep",
    "WaitForState",
    "WaitForStep",
    "WaitStep",
    "WheelStep",
    "_classify_error",
    "execute",
    "set_dump_elements",
]

# States accepted by `WaitForStep`. `stable` is our custom bbox-quiescence poll;
# the rest map 1:1 onto Playwright's `locator.wait_for(state=...)` values.
WaitForState = Literal["stable", "visible", "hidden", "attached", "detached"]


class BaseStep(BaseModel):
    """Fields common to every step type."""

    model_config = ConfigDict(extra="forbid")

    action: str
    label: str | None = None
    dwell: float = 0.0
    optional: bool = False
    repeat: int = Field(default=1, ge=1)
    # Override Playwright's per-op timeout (default 30_000ms). Kept small in
    # `auto` mode via _explore_page so a stuck click can't burn 30s.
    # `None` = use Playwright default (preserves prior scenario behavior).
    timeout_ms: int | None = None


class GotoStep(BaseStep):
    action: Literal["goto"] = "goto"
    url: str
    wait: WaitArg | None = None
    # Number of extra attempts on `playwright.TimeoutError` (0 = no retry).
    # Backoff between attempts is exponential: 500ms, 1s, 2s, ...
    retries: int = Field(default=0, ge=0)


class ClickStep(BaseStep):
    action: Literal["click"] = "click"
    selector: str
    # See #226: unlike `dwell` (a flat sleep), `wait` blocks on a load state /
    # selector / duration the same way `GotoStep.wait` does — for a click that
    # triggers client-side (SPA) navigation with no full page load, `execute()`
    # would otherwise return before the route transition settles.
    wait: WaitArg | None = None


class DblClickStep(BaseStep):
    action: Literal["dblclick"] = "dblclick"
    selector: str
    wait: WaitArg | None = None


class HoverStep(BaseStep):
    action: Literal["hover"] = "hover"
    selector: str


class TypeStep(BaseStep):
    action: Literal["type"] = "type"
    into: str
    text: str
    delay: float = 0.0


class PressStep(BaseStep):
    action: Literal["press"] = "press"
    key: str
    selector: str | None = None


class SelectStep(BaseStep):
    action: Literal["select"] = "select"
    into: str
    value: str | list[str]


class ScrollStep(BaseStep):
    action: Literal["scroll"] = "scroll"
    to: str | None = None
    by: int | None = None
    # Optional container selector: when set with `by`, scrolls that element
    # instead of the window. Ignored when `to` is used.
    selector: str | None = None
    # Optional horizontal component; only meaningful with `by`.
    dx: int = 0


class WaitStep(BaseStep):
    action: Literal["wait"] = "wait"
    wait: WaitArg


class WaitForStep(BaseStep):
    """Wait until an element reaches a target state.

    `state='stable'` polls the element's bounding box every 50ms and returns
    as soon as it has been unchanged for `quiet_ms` — useful for animations
    where Playwright's built-in visibility check settles before the element
    stops moving. The other states delegate to `locator.wait_for(state=...)`.
    """

    action: Literal["wait_for"] = "wait_for"
    selector: str
    state: WaitForState = "stable"
    quiet_ms: int = Field(default=200, ge=0)
    timeout: float = Field(default=10.0, gt=0)


class ScreenshotStep(BaseStep):
    action: Literal["screenshot"] = "screenshot"
    full_page: bool = False
    path: str | None = None


class EvaluateStep(BaseStep):
    """Run an arbitrary JavaScript expression in the page context."""

    action: Literal["evaluate"] = "evaluate"
    expression: str
    args: list[Any] = Field(default_factory=list)


class WheelStep(BaseStep):
    """Dispatch a wheel event. Defaults to the window; scoped when `selector` is given."""

    action: Literal["wheel"] = "wheel"
    dy: int
    dx: int = 0
    selector: str | None = None


Step = Annotated[
    GotoStep
    | ClickStep
    | DblClickStep
    | HoverStep
    | TypeStep
    | PressStep
    | SelectStep
    | ScrollStep
    | WaitStep
    | WaitForStep
    | ScreenshotStep
    | EvaluateStep
    | WheelStep,
    Field(discriminator="action"),
]


@dataclass(slots=True, frozen=True)
class ActionResult:
    ok: bool
    status: Literal["ok", "failed", "skipped"]
    action: str
    selector: str | None = None
    error: str | None = None
    duration_ms: float = 0.0
    screenshot_path: Path | None = None
    cursor_xy: tuple[int, int] | None = None
    # See #151 (AI-5): stable, enumerated categorisation of the failure so
    # sidecar consumers can gate on error KIND without regex-matching
    # drifting Playwright message text. Populated at the exception-catch
    # site in :func:`execute`; ``None`` on ``status="ok"`` results.
    error_code: str | None = None
    # See #151 (AI-2): stable categorisation for optional/skipped steps so
    # consumers can distinguish "click ran but nothing reacted" from "the
    # target no longer exists on the page" without regex-scraping.
    # ``None`` unless ``status="skipped"``.
    skip_reason: str | None = None


def _classify_error(exc: BaseException) -> str:
    """Map a raised exception to the enumerated :data:`ErrorCode` value.

    Every failure inside :func:`execute` lands here so the sidecar's
    ``StepReport.error_code`` gates on KIND (timeout / locator_missing /
    cross_origin / navigation_error / selector_ambiguous / other) rather
    than the exception's drifting message text.

    See #151 (AI-5). Kept in one place so the classification table is
    auditable and easy to extend when a new step type surfaces a new
    canonical error shape.
    """
    if isinstance(exc, PlaywrightTimeoutError):
        return "timeout"
    text = str(exc)
    # Playwright surfaces the "0 elements" text on click / hover / type when
    # the selector parses but nothing matches. A locator that resolved but
    # never became visible is a different failure, not a missing element.
    if _is_locator_missing(text):
        return "locator_missing"
    # Playwright's cross-origin errors surface a few different phrasings
    # depending on the engine and the failure mode; match the substrings
    # that all shipped variants share.
    lower = text.lower()
    if (
        "cross-origin" in lower
        or "target closed" in lower
        or "frame was detached" in lower
        or "execution context was destroyed" in lower
    ):
        return "cross_origin"
    # `net::` prefixes are the shipped Chromium navigation-failure family
    # (net::ERR_NAME_NOT_RESOLVED, net::ERR_CONNECTION_REFUSED, …).
    if "net::" in text or "navigation" in lower or "err_" in lower:
        return "navigation_error"
    # `hints.py` may raise its own ambiguity error on selectors that resolve
    # to >1 candidate (see :mod:`clickcast.discovery.hints`). Match by the
    # phrase it uses so we don't take a hard import dependency here.
    if "ambiguous" in lower and "selector" in lower:
        return "selector_ambiguous"
    return "other"


async def _center_of(locator: Locator, timeout_ms: int | None = None) -> tuple[int, int] | None:
    kwargs = {"timeout": timeout_ms} if timeout_ms is not None else {}
    box = await locator.bounding_box(**kwargs)
    if box is None:
        return None
    return (
        int(box["x"] + box["width"] / 2),
        int(box["y"] + box["height"] / 2),
    )


async def _goto_with_retries(session: Session, step: GotoStep) -> None:
    """Attempt `session.goto` up to `retries + 1` times, backing off on TimeoutError.

    Only `playwright.async_api.TimeoutError` is retried — other exceptions
    propagate immediately so genuine bugs surface fast.
    """
    attempts = step.retries + 1
    last_exc: BaseException | None = None
    for attempt in range(attempts):
        try:
            timeout = {"timeout_ms": step.timeout_ms} if step.timeout_ms is not None else {}
            await session.goto(step.url, wait=step.wait, **timeout)
            return
        except PlaywrightTimeoutError as e:
            last_exc = e
            if attempt == attempts - 1:
                break
            # 500ms, 1s, 2s, 4s, ...
            backoff = 0.5 * (2**attempt)
            await asyncio.sleep(backoff)
    assert last_exc is not None
    raise last_exc


async def _wait_for_stable(
    session: Session,
    selector: str,
    *,
    quiet_ms: int,
    timeout: float,
    poll_ms: int = 50,
) -> None:
    """Poll `bounding_box` until it hasn't changed for `quiet_ms`, or raise TimeoutError.

    Error message includes selector + the most recent bbox history so callers
    can debug jittery elements.
    """
    loc = session.locator(selector)
    started = time.monotonic()
    deadline = started + timeout
    history: list[tuple[float, tuple[float, float, float, float] | None]] = []
    last_box: tuple[float, float, float, float] | None = None
    quiet_since: float | None = None
    quiet_seconds = quiet_ms / 1000.0
    poll_seconds = poll_ms / 1000.0

    # Cap the per-probe wait so a missing element still yields multiple
    # samples in history — otherwise a single 10s probe eats the whole budget.
    per_probe_ms = max(poll_ms, 200)
    while True:
        now = time.monotonic()
        remaining_ms = max(1, int((deadline - now) * 1000))
        try:
            box_dict = await loc.bounding_box(timeout=min(per_probe_ms, remaining_ms))
        except PlaywrightTimeoutError:
            box_dict = None
        box = (
            (box_dict["x"], box_dict["y"], box_dict["width"], box_dict["height"])
            if box_dict is not None
            else None
        )
        history.append((now, box))
        # Cap history so the exception message stays readable.
        if len(history) > 20:
            history = history[-20:]

        if box is not None and box == last_box:
            if quiet_since is None:
                quiet_since = now
            elif now - quiet_since >= quiet_seconds:
                return
        else:
            quiet_since = now if box is not None else None
            last_box = box

        if time.monotonic() >= deadline:
            recent = ", ".join(f"@{t - started:.2f}s={b}" for t, b in history[-5:])
            raise PlaywrightTimeoutError(
                f"wait_for(selector={selector!r}, state='stable', quiet_ms={quiet_ms}) "
                f"timed out after {timeout:.2f}s. recent bboxes: [{recent}]"
            )
        # Sleep, but never past the deadline.
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            continue
        await asyncio.sleep(min(poll_seconds, remaining))


def _step_context(step: BaseStep, index: int | None) -> str:
    """Human-readable prefix for step failures.

    Every raise inside :func:`execute` (and its callees) surfaces via
    :class:`ActionResult.error`. Prefixing that message with the step's
    index and label lets an AI agent reading a sidecar correlate the
    failure to a scenario line without regex-scraping the message body.

    See #151 (AI-1). ``index`` is optional because ``execute()`` accepts
    ``step_index=None`` for legacy callers that don't track an index —
    those get ``step ? (<label-or-action>): …`` instead.
    """
    idx = index if index is not None else "?"
    return f"step {idx} ({step.label or step.action})"


@dataclass(slots=True)
class _StepOutcome:
    """Per-step side-channel state a handler emits back to the dispatcher.

    Handlers push the same three fields the old isinstance chain used to
    assign into local variables (`selector`, `cursor_xy`, `screenshot_path`)
    so :func:`execute` can assemble a byte-identical :class:`ActionResult`
    regardless of which handler ran. All fields default so a handler that
    doesn't touch, say, `cursor_xy` just leaves it ``None`` — no per-step
    boilerplate.
    """

    selector: str | None = None
    cursor_xy: tuple[int, int] | None = None
    screenshot_path: Path | None = None


# One handler per step type. The dispatcher (:func:`execute`) wraps every
# call in the same try/except/timing/StepReport-assembly logic that used to
# live inline in the 150-line isinstance chain (see #151 REF-2).
StepHandler = Callable[[Any, Session, _StepOutcome], Awaitable[None]]


async def _handle_goto(step: GotoStep, session: Session, out: _StepOutcome) -> None:
    await _goto_with_retries(session, step)


async def _handle_click(step: ClickStep, session: Session, out: _StepOutcome) -> None:
    timeout = step.timeout_ms
    out.selector = step.selector
    loc = session.locator(step.selector)
    out.cursor_xy = await _center_of(loc, timeout_ms=timeout)
    if timeout is not None:
        await loc.click(timeout=timeout)
    else:
        await loc.click()
    if step.wait is not None:
        await session.wait(step.wait)


async def _handle_dblclick(step: DblClickStep, session: Session, out: _StepOutcome) -> None:
    timeout = step.timeout_ms
    out.selector = step.selector
    loc = session.locator(step.selector)
    out.cursor_xy = await _center_of(loc, timeout_ms=timeout)
    if timeout is not None:
        await loc.dblclick(timeout=timeout)
    else:
        await loc.dblclick()
    if step.wait is not None:
        await session.wait(step.wait)


async def _handle_hover(step: HoverStep, session: Session, out: _StepOutcome) -> None:
    timeout = step.timeout_ms
    out.selector = step.selector
    loc = session.locator(step.selector)
    out.cursor_xy = await _center_of(loc, timeout_ms=timeout)
    if timeout is not None:
        await loc.hover(timeout=timeout)
    else:
        await loc.hover()


async def _handle_type(step: TypeStep, session: Session, out: _StepOutcome) -> None:
    timeout = step.timeout_ms
    out.selector = step.into
    loc = session.locator(step.into)
    out.cursor_xy = await _center_of(loc, timeout_ms=timeout)
    if timeout is not None:
        await loc.press_sequentially(step.text, delay=step.delay, timeout=timeout)
    else:
        await loc.press_sequentially(step.text, delay=step.delay)


async def _handle_press(step: PressStep, session: Session, out: _StepOutcome) -> None:
    timeout = step.timeout_ms
    out.selector = step.selector
    if step.selector:
        if timeout is not None:
            await session.locator(step.selector).press(step.key, timeout=timeout)
        else:
            await session.locator(step.selector).press(step.key)
    else:
        await session.press_key(step.key)


async def _handle_select(step: SelectStep, session: Session, out: _StepOutcome) -> None:
    timeout = step.timeout_ms
    out.selector = step.into
    loc = session.locator(step.into)
    out.cursor_xy = await _center_of(loc, timeout_ms=timeout)
    if timeout is not None:
        await loc.select_option(step.value, timeout=timeout)
    else:
        await loc.select_option(step.value)


async def _handle_scroll(step: ScrollStep, session: Session, out: _StepOutcome) -> None:
    timeout = step.timeout_ms
    if step.to is not None:
        out.selector = step.to
        await session.locator(step.to).scroll_into_view_if_needed(
            **({"timeout": timeout} if timeout is not None else {})
        )
    elif step.by is not None:
        if step.selector is not None:
            # Container-scoped scroll: mutate scrollTop/scrollLeft of
            # the given element instead of dispatching a window wheel.
            out.selector = step.selector
            loc = session.locator(step.selector)
            await loc.evaluate(
                "(el, [dx, dy]) => { el.scrollTop += dy; el.scrollLeft += dx; }",
                [step.dx, step.by],
                **({"timeout": timeout} if timeout is not None else {}),
            )
        else:
            # No selector → window scroll. Use `window.scrollBy` (not
            # `mouse.wheel`) so the whole page moves regardless of
            # which element the mouse happens to be over. Wheel dispatch
            # would scroll the element under the cursor, which is the
            # WheelStep semantics — not ScrollStep's.
            await session.evaluate("([dx, dy]) => window.scrollBy(dx, dy)", [step.dx, step.by])
    else:
        raise ValueError("ScrollStep requires either `to` (selector) or `by` (pixels)")


async def _handle_wait(step: WaitStep, session: Session, out: _StepOutcome) -> None:
    await session.wait(step.wait)


async def _handle_wait_for(step: WaitForStep, session: Session, out: _StepOutcome) -> None:
    out.selector = step.selector
    if step.state == "stable":
        await _wait_for_stable(
            session,
            step.selector,
            quiet_ms=step.quiet_ms,
            timeout=step.timeout,
        )
    else:
        # visible|hidden|attached|detached — delegate to Playwright.
        await session.locator(step.selector).wait_for(
            state=step.state,
            timeout=int(step.timeout * 1000),
        )


async def _handle_screenshot(step: ScreenshotStep, session: Session, out: _StepOutcome) -> None:
    # ActionResult has no bytes field, so a pathless screenshot would only
    # capture and discard a potentially large PNG. Treat it as a no-op.
    if step.path is None:
        return
    await session.screenshot(path=step.path, full_page=step.full_page)
    out.screenshot_path = Path(step.path)


async def _handle_evaluate(step: EvaluateStep, session: Session, out: _StepOutcome) -> None:
    # Playwright's page.evaluate takes an optional single `arg`; we
    # pass the list as one JS-side array so users can splat it inside
    # their expression (e.g. `([a, b]) => ...`).
    if step.args:
        await session.evaluate(step.expression, step.args)
    else:
        await session.evaluate(step.expression)


async def _handle_wheel(step: WheelStep, session: Session, out: _StepOutcome) -> None:
    timeout = step.timeout_ms
    if step.selector is not None:
        out.selector = step.selector
        loc = session.locator(step.selector)
        # Hover the target first so the wheel event goes to it, then
        # dispatch. This mirrors how a user would scroll a widget.
        if timeout is not None:
            await loc.hover(timeout=timeout)
        else:
            await loc.hover()
        await session.wheel(step.dx, step.dy)
    else:
        await session.wheel(step.dx, step.dy)


# Dispatch table — one entry per step type. Adding a new step type is one
# handler function + one entry here (see #151 REF-2). Kept module-level so
# the lookup is O(1) and pytest can monkeypatch entries in isolation.
_STEP_HANDLERS: dict[type[BaseStep], StepHandler] = {
    GotoStep: _handle_goto,
    ClickStep: _handle_click,
    DblClickStep: _handle_dblclick,
    HoverStep: _handle_hover,
    TypeStep: _handle_type,
    PressStep: _handle_press,
    SelectStep: _handle_select,
    ScrollStep: _handle_scroll,
    WaitStep: _handle_wait,
    WaitForStep: _handle_wait_for,
    ScreenshotStep: _handle_screenshot,
    EvaluateStep: _handle_evaluate,
    WheelStep: _handle_wheel,
}


async def execute(
    step: BaseStep, session: Session, *, step_index: int | None = None
) -> ActionResult:
    """Run one step. Honors `dwell` and `optional`; caller loops for `repeat`.

    ``step_index`` is threaded through so error messages can carry a
    ``step N (<label-or-action>): …`` prefix (see #151 AI-1). Defaults
    to ``None`` for backward compatibility with older callers that
    don't track a per-scenario index.

    Per-step logic lives in the :data:`_STEP_HANDLERS` dispatch table
    (see #151 REF-2). This dispatcher owns the shared exception path
    (``_classify_error`` + ``_step_context`` + ``_augment_with_hints``),
    the timing envelope, and the final :class:`ActionResult` assembly.
    """
    # On Windows, a short action can finish within one monotonic clock tick.
    # Measure elapsed time with the high-resolution performance counter.
    start = time.perf_counter()
    out = _StepOutcome()

    try:
        handler = _STEP_HANDLERS.get(type(step))
        if handler is None:
            raise TypeError(f"Unknown step type: {type(step).__name__}")
        await handler(step, session, out)

        if step.dwell > 0:
            await asyncio.sleep(step.dwell)

        duration_ms = (time.perf_counter() - start) * 1000.0
        return ActionResult(
            ok=True,
            status="ok",
            action=step.action,
            selector=out.selector,
            duration_ms=duration_ms,
            screenshot_path=out.screenshot_path,
            cursor_xy=out.cursor_xy,
        )
    except Exception as e:
        duration_ms = (time.perf_counter() - start) * 1000.0
        # See #151 (AI-1): every failure carries a `step N (<label>):` prefix
        # so an agent reading the sidecar can correlate the message to a
        # scenario line without regex-scraping. _augment_with_hints appends
        # its block AFTER the prefix, preserving the shipped layout.
        message = f"{_step_context(step, step_index)}: {type(e).__name__}: {e}"
        message = await _augment_with_hints(message, step, session, out.selector, e)
        # See #151 (AI-5): enumerated error kind for the sidecar's
        # ``StepReport.error_code`` — auditable in one place.
        error_code = _classify_error(e)
        if step.optional:
            # See #151 (AI-2): map the classified error kind onto a skip
            # reason so a sidecar consumer can distinguish "the target no
            # longer exists on the page" (``element_vanished``) from "the
            # tour bounced cross-origin mid-action" from any other pre-
            # action failure — each needs a different agent response.
            if error_code == "locator_missing":
                skip_reason = "element_vanished"
            elif error_code == "cross_origin":
                skip_reason = "cross_origin_bounce"
            else:
                skip_reason = "pre_action_failed"
            return ActionResult(
                ok=True,
                status="skipped",
                action=step.action,
                selector=out.selector,
                error=message,
                duration_ms=duration_ms,
                error_code=error_code,
                skip_reason=skip_reason,
            )
        return ActionResult(
            ok=False,
            status="failed",
            action=step.action,
            selector=out.selector,
            error=message,
            duration_ms=duration_ms,
            error_code=error_code,
        )


async def _augment_with_hints(
    base_message: str,
    step: BaseStep,
    session: Session,
    selector: str | None,
    exc: BaseException,
) -> str:
    """Append a `suggest_candidates` block when a click-shaped step fails
    because the selector didn't resolve. Silent on every other failure
    path — a scroll/goto timeout and a "selector not found" click have
    different remedies and mixing them would just add noise.

    Import-locally so a broken hints module can never take down the
    ordinary error-return path — the base message is always safe to
    return unchanged.
    """
    if step.action not in _HINTABLE_ACTIONS or not selector:
        return base_message
    err_text = str(exc)
    # Only fire on TimeoutError or the explicit "0 elements" message —
    # otherwise a genuine action failure (button clicked but handler
    # raised) would drop misleading hints into the error.
    is_timeout = "Timeout" in type(exc).__name__
    if not is_timeout and not _is_locator_missing(err_text):
        return base_message

    try:
        from clickcast.discovery import discover
        from clickcast.discovery.hints import (
            ScoredCandidate,
            format_candidates,
            parse_selector,
            score_candidate,
        )

        # One walk feeds both ranking and the total/full dump. This preserves
        # suggest_candidates' scoring while avoiding a second DOM traversal.
        all_elements = await discover(session, limit=200)
        target_role, target_name = parse_selector(selector)
        candidates = sorted(
            (
                ScoredCandidate(
                    element=el,
                    score=score_candidate(el, target_role, target_name),
                )
                for el in all_elements
            ),
            key=lambda candidate: candidate.score,
            reverse=True,
        )[:5]
        dump = _dump_enabled()
        hint_block = format_candidates(
            selector,
            candidates,
            total_discovered=len(all_elements),
            dump_hint=not dump,
        )
        if dump and all_elements:
            hint_block += "\n\n  Full discover() list:"
            for el in all_elements:
                bbox = f"[{el.bbox[0]}, {el.bbox[1]}, {el.bbox[2]}, {el.bbox[3]}]"
                hint_block += f"\n    {el.selector:<45} bbox={bbox:<28} role={el.role}"
    except Exception:
        # Never let the hint pipeline mask the original failure.
        return base_message
    return f"{base_message}\n{hint_block}"
