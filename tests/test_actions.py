from __future__ import annotations

from collections.abc import AsyncIterator
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from pydantic import TypeAdapter, ValidationError

from clickcast.core.actions import (
    ClickStep,
    DblClickStep,
    GotoStep,
    HoverStep,
    PressStep,
    ScreenshotStep,
    ScrollStep,
    SelectStep,
    Step,
    TypeStep,
    WaitStep,
    _classify_error,
    _step_context,
    execute,
)
from clickcast.core.session import PlaywrightTimeoutError, Session


class TestStepModels:
    def test_goto_defaults(self) -> None:
        s = GotoStep(url="https://x")
        assert s.action == "goto"
        assert s.wait is None
        assert s.dwell == 0.0
        assert s.optional is False
        assert s.repeat == 1

    def test_click_requires_selector(self) -> None:
        with pytest.raises(ValidationError):
            ClickStep()  # type: ignore[call-arg]

    def test_click_wait_defaults_to_none(self) -> None:
        s = ClickStep(selector="#x")
        assert s.wait is None

    def test_click_accepts_wait(self) -> None:
        s = ClickStep(selector="#x", wait="networkidle")
        assert s.wait == "networkidle"

    def test_dblclick_accepts_wait(self) -> None:
        s = DblClickStep(selector="#x", wait=1.5)
        assert s.wait == 1.5

    def test_extras_forbidden(self) -> None:
        with pytest.raises(ValidationError):
            GotoStep(url="https://x", nonsense="oops")  # type: ignore[call-arg]

    def test_repeat_must_be_positive(self) -> None:
        with pytest.raises(ValidationError):
            ClickStep(selector="#x", repeat=0)

    def test_discriminated_union_parses(self) -> None:
        adapter = TypeAdapter(Step)
        parsed = adapter.validate_python({"action": "click", "selector": "#x"})
        assert isinstance(parsed, ClickStep)
        assert parsed.selector == "#x"

    def test_discriminator_rejects_unknown_action(self) -> None:
        adapter = TypeAdapter(Step)
        with pytest.raises(ValidationError):
            adapter.validate_python({"action": "bogus", "selector": "#x"})

    def test_type_step_defaults(self) -> None:
        s = TypeStep(into="#i", text="hi")
        assert s.delay == 0.0

    def test_screenshot_step_defaults(self) -> None:
        s = ScreenshotStep()
        assert s.full_page is False
        assert s.path is None


class TestClassifyError:
    """`_classify_error` is the single source of the sidecar's ``error_code``
    (see #151 AI-5). Kept as its own helper so the classification table
    lives in one place, not sprinkled across every step-handler branch.

    Each test exercises one branch of the taxonomy. New branches added to
    :func:`_classify_error` should land with a matching test here so the
    ``ErrorCode`` enum in :mod:`clickcast.feedback.models` stays in sync
    with what the classifier actually returns.
    """

    def test_playwright_timeout_maps_to_timeout(self) -> None:
        assert _classify_error(PlaywrightTimeoutError("waiting for locator")) == "timeout"

    def test_locator_missing_marker_maps_to_locator_missing(self) -> None:
        # The shipped Playwright error text on a click that resolves to no
        # elements — canonical "the selector parsed but nothing matches".
        exc = RuntimeError("locator resolved to 0 elements")
        assert _classify_error(exc) == "locator_missing"

    def test_waiting_for_missing_locator_maps_to_locator_missing(self) -> None:
        exc = RuntimeError('waiting for locator("#gone")')
        assert _classify_error(exc) == "locator_missing"

    def test_visibility_drift_is_not_locator_missing(self) -> None:
        exc = RuntimeError('waiting for locator("#late") to be visible')
        assert _classify_error(exc) == "other"

    def test_cross_origin_error_maps_to_cross_origin(self) -> None:
        # Any of the shipped Playwright cross-origin phrasings work — pick
        # the "target closed" variant that fires on cross-origin bounces.
        exc = RuntimeError("Target closed while waiting for click")
        assert _classify_error(exc) == "cross_origin"

    def test_navigation_error_maps_to_navigation_error(self) -> None:
        exc = RuntimeError("net::ERR_NAME_NOT_RESOLVED at https://nope.example")
        assert _classify_error(exc) == "navigation_error"

    def test_ambiguous_selector_maps_to_selector_ambiguous(self) -> None:
        # `hints.py` raises the ambiguous-selector error when >1 candidate
        # ties for the top score — the classifier picks it up by phrase.
        exc = RuntimeError("ambiguous selector: 3 candidates tied for top rank")
        assert _classify_error(exc) == "selector_ambiguous"

    def test_generic_exception_maps_to_other(self) -> None:
        # A ScenarioError, a JS `evaluate()` throw, a step-type dispatch
        # bug — anything not covered above lands in the `other` bucket
        # so the sidecar's error_code is never absent for a failed step.
        assert _classify_error(ValueError("bogus scenario shape")) == "other"


class TestStepContext:
    """`_step_context` is the single source of the failure-message prefix
    added in #151 (AI-1). Kept as its own helper so the format lives in
    one place, not sprinkled across the ~12 `raise` branches inside
    execute().
    """

    def test_uses_action_when_no_label(self) -> None:
        assert _step_context(ClickStep(selector="#x"), 4) == "step 4 (click)"

    def test_label_wins_over_action(self) -> None:
        assert _step_context(ClickStep(selector="#x", label="open-menu"), 4) == "step 4 (open-menu)"

    def test_none_index_falls_back_to_question_mark(self) -> None:
        # Legacy callers that don't track a per-scenario index still get a
        # well-formed prefix instead of a stray `None` in the error string.
        assert _step_context(GotoStep(url="https://x"), None) == "step ? (goto)"

    def test_zero_index_is_preserved(self) -> None:
        # Guard against `if index:` truthiness bugs — step 0 is a real step.
        assert _step_context(GotoStep(url="https://x"), 0) == "step 0 (goto)"


class TestScreenshotWithoutPath:
    async def test_is_successful_noop(self) -> None:
        session = AsyncMock()
        result = await execute(ScreenshotStep(), session)

        assert result.ok
        assert result.status == "ok"
        assert result.screenshot_path is None
        session.screenshot.assert_not_awaited()


FIXTURE_HTML = """<!DOCTYPE html>
<html><head><title>fixture</title></head>
<body>
  <button id="btn1">Click me</button>
  <input id="input" type="text">
  <select id="sel">
    <option value="a">A</option>
    <option value="b">B</option>
  </select>
  <div id="marker"></div>
  <div id="tall" style="height:2000px"></div>
  <div id="footer">Bottom</div>
  <script>
    document.getElementById('btn1').addEventListener('click', () => {
      document.getElementById('marker').textContent = 'clicked';
    });
    document.getElementById('btn1').addEventListener('dblclick', () => {
      document.getElementById('marker').textContent = 'dbl';
    });
  </script>
</body></html>
"""


@pytest_asyncio.fixture
async def loaded_session() -> AsyncIterator[Session]:
    async with Session(viewport=(800, 600)) as sess:
        await sess.page.set_content(FIXTURE_HTML)
        sess.page.set_default_timeout(3000)
        yield sess


@pytest.mark.integration
class TestActionIntegration:
    async def test_goto_returns_ok(self) -> None:
        async with Session(viewport=(400, 300)) as sess:
            r = await execute(
                GotoStep(url="data:text/html,<h1>hi</h1>", wait="load"),
                sess,
            )
        assert r.ok
        assert r.status == "ok"
        assert r.action == "goto"
        assert r.duration_ms > 0

    async def test_click_updates_marker_and_records_cursor(self, loaded_session: Session) -> None:
        r = await execute(ClickStep(selector="#btn1"), loaded_session)
        assert r.ok
        assert r.selector == "#btn1"
        assert r.cursor_xy is not None
        marker = await loaded_session.page.locator("#marker").text_content()
        assert marker == "clicked"

    async def test_dblclick(self, loaded_session: Session) -> None:
        r = await execute(DblClickStep(selector="#btn1"), loaded_session)
        assert r.ok
        marker = await loaded_session.page.locator("#marker").text_content()
        assert marker == "dbl"

    async def test_click_wait_blocks_after_click(self, loaded_session: Session) -> None:
        """#226: `wait` (a duration here) blocks inside the handler, before
        `execute()` returns — same as `GotoStep.wait`, but for a click."""
        r = await execute(ClickStep(selector="#btn1", wait=0.2), loaded_session)
        assert r.ok
        assert r.duration_ms >= 190  # ~0.2s, small slack for scheduling jitter

    async def test_click_without_wait_skips_post_click_wait(self, loaded_session: Session) -> None:
        # Browser actionability checks alone can take longer than the 200 ms
        # wait used above. Observe the optional wait independently of host load.
        with patch.object(loaded_session, "wait", wraps=loaded_session.wait) as wait:
            r = await execute(ClickStep(selector="#btn1"), loaded_session)
        assert r.ok
        assert await loaded_session.page.locator("#marker").text_content() == "clicked"
        wait.assert_not_called()

    async def test_dblclick_wait_blocks_after_click(self, loaded_session: Session) -> None:
        r = await execute(DblClickStep(selector="#btn1", wait=0.2), loaded_session)
        assert r.ok
        assert r.duration_ms >= 190

    async def test_hover(self, loaded_session: Session) -> None:
        r = await execute(HoverStep(selector="#btn1"), loaded_session)
        assert r.ok
        assert r.cursor_xy is not None

    async def test_type_into_input(self, loaded_session: Session) -> None:
        r = await execute(TypeStep(into="#input", text="hello"), loaded_session)
        assert r.ok
        value = await loaded_session.page.locator("#input").input_value()
        assert value == "hello"

    async def test_press_with_focused_input(self, loaded_session: Session) -> None:
        await loaded_session.page.locator("#input").click()
        r = await execute(PressStep(key="A"), loaded_session)
        assert r.ok
        value = await loaded_session.page.locator("#input").input_value()
        assert "a" in value.lower()

    async def test_select_option(self, loaded_session: Session) -> None:
        r = await execute(SelectStep(into="#sel", value="b"), loaded_session)
        assert r.ok
        value = await loaded_session.page.locator("#sel").input_value()
        assert value == "b"

    async def test_scroll_by_pixels(self, loaded_session: Session) -> None:
        r = await execute(ScrollStep(by=200), loaded_session)
        assert r.ok

    async def test_scroll_to_selector(self, loaded_session: Session) -> None:
        r = await execute(ScrollStep(to="#footer"), loaded_session)
        assert r.ok
        assert r.selector == "#footer"

    async def test_scroll_without_target_fails(self, loaded_session: Session) -> None:
        r = await execute(ScrollStep(), loaded_session)
        assert not r.ok
        assert r.status == "failed"
        assert "either" in (r.error or "")
        # See #151 (AI-5): a ValueError from step shape validation lands in
        # the `other` bucket — nothing more specific matches.
        assert r.error_code == "other"

    async def test_failed_click_carries_error_code(self, loaded_session: Session) -> None:
        # See #151 (AI-5): a missing-selector click surfaces as a Playwright
        # timeout under the shipped 3s default; classifier returns "timeout".
        r = await execute(ClickStep(selector="#nope"), loaded_session)
        assert r.status == "failed"
        assert r.error_code == "timeout"

    async def test_optional_missing_selector_skip_reason_is_pre_action_failed(
        self, loaded_session: Session
    ) -> None:
        # See #151 (AI-2): a Playwright timeout on an optional step is a
        # pre-action failure (the click never got the chance to run).
        r = await execute(ClickStep(selector="#nope", optional=True), loaded_session)
        assert r.status == "skipped"
        assert r.skip_reason == "pre_action_failed"
        assert r.error_code == "timeout"

    async def test_error_carries_step_context_prefix(self, loaded_session: Session) -> None:
        # Per #151 (AI-1): failure messages must begin with
        # `step N (<label-or-action>): …` so an agent reading a sidecar can
        # correlate the message to a scenario line without regex-scraping.
        r = await execute(ScrollStep(), loaded_session, step_index=7)
        assert r.status == "failed"
        assert (r.error or "").startswith("step 7 (scroll): ")

    async def test_error_uses_label_when_present(self, loaded_session: Session) -> None:
        # `label` wins over `action` in the prefix — labels are the user-
        # authored handle the agent recognises.
        r = await execute(
            ClickStep(selector="#nope", label="open-menu"),
            loaded_session,
            step_index=3,
        )
        assert r.status == "failed"
        assert (r.error or "").startswith("step 3 (open-menu): ")

    async def test_error_prefix_defaults_to_question_mark(self, loaded_session: Session) -> None:
        # Callers that don't pass step_index still get a prefix — this
        # keeps the sidecar shape uniform across execute()'s callers.
        r = await execute(ScrollStep(), loaded_session)
        assert (r.error or "").startswith("step ? (scroll): ")

    async def test_optional_skipped_error_also_carries_prefix(
        self, loaded_session: Session
    ) -> None:
        # optional=True absorbs the failure into status="skipped" but the
        # `error` field is still populated — that message must carry the
        # prefix too so agents can still map skip-reasons to steps.
        r = await execute(
            ClickStep(selector="#nope", optional=True),
            loaded_session,
            step_index=2,
        )
        assert r.status == "skipped"
        assert (r.error or "").startswith("step 2 (click): ")

    async def test_wait_number(self, loaded_session: Session) -> None:
        # Assert monotonicity with epsilon rather than an absolute floor: a
        # longer wait must produce a materially larger ``duration_ms``. The
        # requested gap is 50ms; we allow ~20ms of jitter, so we require the
        # observed gap to be at least 30ms.
        r_short = await execute(WaitStep(wait=0.01), loaded_session)
        r_long = await execute(WaitStep(wait=0.06), loaded_session)
        assert r_short.ok
        assert r_long.ok
        assert r_short.duration_ms + 30 <= r_long.duration_ms

    async def test_wait_selector(self, loaded_session: Session) -> None:
        r = await execute(WaitStep(wait="#btn1"), loaded_session)
        assert r.ok

    async def test_screenshot_writes_file(self, loaded_session: Session, tmp_path) -> None:
        out = tmp_path / "shot.png"
        r = await execute(ScreenshotStep(path=str(out)), loaded_session)
        assert r.ok
        assert r.screenshot_path == out
        assert out.exists()
        assert out.read_bytes().startswith(b"\x89PNG")

    async def test_missing_selector_fails(self, loaded_session: Session) -> None:
        r = await execute(ClickStep(selector="#nope"), loaded_session)
        assert not r.ok
        assert r.status == "failed"
        assert r.selector == "#nope"
        assert r.error is not None

    async def test_missing_selector_optional_is_skipped(self, loaded_session: Session) -> None:
        r = await execute(ClickStep(selector="#nope", optional=True), loaded_session)
        assert r.ok
        assert r.status == "skipped"
        assert r.error is not None

    async def test_dwell_extends_duration(self, loaded_session: Session) -> None:
        # A click with a 200ms dwell must take materially longer than a
        # click with no dwell. Warm up the click path once first so the
        # first measured call isn't paying browser-warmup cost that the
        # second (dwelled) call would not; then assert monotonicity with a
        # 100ms tolerance (dwell is 200ms; allow ~100ms jitter).
        await execute(ClickStep(selector="#btn1"), loaded_session)  # warmup
        r_no_dwell = await execute(ClickStep(selector="#btn1"), loaded_session)
        r_dwell = await execute(ClickStep(selector="#btn1", dwell=0.2), loaded_session)
        assert r_no_dwell.ok
        assert r_dwell.ok
        assert r_no_dwell.duration_ms + 100 <= r_dwell.duration_ms
