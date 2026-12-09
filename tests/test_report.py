"""The HTML failure report: content, linking and escaping, from hand-built traces."""

from __future__ import annotations

import re

from faultbed.core.artifact import Failure
from faultbed.core.choices import Choice
from faultbed.core.trace import Trace
from faultbed.report.html import render


def _trace_with_decision() -> tuple[Trace, list[Choice]]:
    trace = Trace()
    trace.record("choice", t=0.0, choice_kind="sim.seed", n=2**32, value=0)
    trace.record("process.start", t=0.0, process="api-0", incarnation=1, pid=100)
    trace.record("task.create", t=0.0, task="task-1", parent=None, process=None)
    trace.record("choice", t=0.0, choice_kind="webhooks.stripe.duplicate", n=1000, value=500)
    trace.record("fault.webhook_duplicate", t=0.0, source="stripe", event="evt_1")
    trace.record("clock.advance", t=0.001)
    trace.record("io.effect", t=0.001, op="db.execute", process="api-0", error=None)
    trace.record("sim.failure", t=0.001, failure="invariant", invariant="one_charge")
    trace.record("sim.end", t=0.001, ok=False)
    choices = [Choice("sim.seed", 2**32, 0), Choice("webhooks.stripe.duplicate", 1000, 500)]
    return trace, choices


def _failure() -> Failure:
    return Failure(
        kind="invariant",
        message="pi_1 charged 2 times",
        virtual_time=0.001,
        trace_position=8,
        invariant="one_charge",
    )


def _render(**overrides: object) -> str:
    trace, choices = _trace_with_decision()
    kwargs: dict[str, object] = {
        "title": "faultbed: test_x",
        "trace": trace,
        "choices": choices,
        "failure": _failure(),
        "summary": [("test", "test_x")],
        "replay_command": "faultbed replay .faultbed/failures/x.json",
    }
    kwargs.update(overrides)
    return render(**kwargs)  # type: ignore[arg-type]


def test_headline_message_and_replay_command() -> None:
    page = _render()
    assert page.startswith("<!DOCTYPE html>")
    assert "<h1>Invariant <code>one_charge</code> failed</h1>" in page
    assert "pi_1 charged 2 times" in page
    assert "faultbed replay .faultbed/failures/x.json" in page
    assert 'class="failed"' in page


def test_decision_is_listed_and_linked_to_its_trace_event() -> None:
    page = _render()
    assert "<code>webhooks.stripe.duplicate</code> = <b>500</b>" in page
    # seq 3 is the decision's choice event: the list links to its row and its timeline mark.
    assert 'href="#e3" data-seq="3">event #3</a>' in page
    assert "id='e3'" in page
    assert 'class="m c-decision" data-seq="3"' in page


def test_failure_cursor_and_events_after_it_are_marked() -> None:
    page = _render()
    assert 'class="cursor"' in page
    assert re.search(r"<tr id='e8' class='c-other after'", page)
    assert 'event <a href="#e7" data-seq="7">#7</a>' in page


def test_bookkeeping_events_are_in_the_table_but_not_on_the_timeline() -> None:
    page = _render()
    for seq in (0, 2, 5):  # default choice, task.create, clock.advance
        assert re.search(rf"<tr id='e{seq}' class='[^']*noisy", page)
        assert f'data-seq="{seq}"' not in page
    assert "Show 3 task, clock and default-choice events" in page


def test_no_decisions_says_the_default_run_fails() -> None:
    trace, _ = _trace_with_decision()
    page = _render(trace=trace, choices=[Choice("sim.seed", 2**32, 0)])
    assert "None. Every one of the 1 choices took its default (0)" in page


def test_mismatched_choices_are_listed_without_links() -> None:
    page = _render(choices=[Choice("other.kind", 4, 2)])
    assert "<code>other.kind</code> = <b>2</b>" in page
    assert "event #" not in page


def test_passed_run() -> None:
    trace = Trace()
    trace.record("process.start", t=0.0, process="w", incarnation=1, pid=100)
    trace.record("sim.end", t=0.0, ok=True)
    page = _render(trace=trace, choices=[], failure=None, replay_command=None)
    assert "<h1>The run passed</h1>" in page
    assert 'class="cursor"' not in page
    assert "id='replay-cmd'" not in page


def test_exception_headline() -> None:
    failure = Failure(kind="exception", message="boom", exception_type="ValueError")
    assert "<h1>The test raised <code>ValueError</code></h1>" in _render(failure=failure)


def test_untrusted_text_is_escaped() -> None:
    trace = Trace()
    trace.record("io.effect", t=0.0, op="<script>alert(1)</script>", process="<b>p</b>")
    trace.record("asgi.request", t=0.0, service="a", worker=0, method="GET", path="<script>e()")
    trace.record("sim.failure", t=0.0, failure="exception", exception="X")
    failure = Failure(kind="exception", message="</pre><script>x()</script>", exception_type="X")
    page = _render(trace=trace, choices=[], failure=failure, title="<t>")
    assert "<script>alert" not in page
    assert "<script>x()" not in page
    assert "<script>e()" not in page  # the What happened line is escaped too
    assert "<b>p</b>" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert page.count("<script>") == 1  # only the report's own script


def test_long_trace_scrolls_instead_of_squeezing() -> None:
    trace = Trace()
    for i in range(3000):
        trace.record("io.effect", t=i / 1000, op="db.execute", process=f"w{i % 4}", error=None)
    page = _render(trace=trace, choices=[], failure=None)
    width = int(re.search(r'<svg width="(\d+)"', page).group(1))  # type: ignore[union-attr]
    assert width >= 3000 * 8  # at least 8 px per event
    assert page.count("<tr id='e") == 3000


def test_what_happened_tells_the_steps_up_to_the_failure() -> None:
    trace = Trace()
    trace.record("webhook.emit", t=0.0, source="stripe", event="evt_1", type="paid")
    trace.record("fault.webhook_duplicate", t=0.0, source="stripe", event="evt_1")
    for _ in range(2):
        trace.record("asgi.request", t=0.001, service="api", worker=0, method="POST", path="/h")
    trace.record("http.request", t=0.002, host="api.sim", method="POST", path="/h", status=200)
    trace.record("effect", t=0.003, key="charge:pi_1", count=1)
    trace.record("process.crash", t=0.003, process="api-0", incarnation=1, mode="kill")
    trace.record("process.start", t=0.1, process="api-0", incarnation=2, pid=101)
    trace.record("effect", t=0.2, key="charge:pi_1", count=2)
    trace.record("sim.failure", t=0.2, failure="invariant", invariant="one_charge")
    trace.record("process.crash", t=0.2, process="api-1", incarnation=1, mode="kill")
    page = _render(trace=trace, choices=[])
    story = page.split("<ol class='story'>")[1].split("</ol>")[0]
    steps = re.findall(r"<li>(.*?) <span", story)
    assert steps == [
        "stripe sent event evt_1 (paid)",
        "Fault: stripe will deliver evt_1 twice",
        "api-0 received POST /h (twice)",  # merged; the api.sim http.request is not repeated
        "Side effect charge:pi_1 happened",
        "api-0 crashed (killed, no cleanup ran)",
        "api-0 restarted",
        "Side effect charge:pi_1 happened again (2 in total)",
        "Invariant one_charge failed",  # nothing after the failure
    ]
    assert 'href="#e9" data-seq="9">#9</a>' in story


def test_long_story_keeps_its_start_and_end() -> None:
    trace = Trace()
    for i in range(30):
        trace.record("webhook.emit", t=float(i), source="s", event=f"evt_{i}", type="x")
    trace.record("sim.failure", t=30.0, failure="invariant", invariant="inv")
    page = _render(trace=trace, choices=[])
    story = page.split("<ol class='story'>")[1].split("</ol>")[0]
    assert "evt_0 " in story
    assert "evt_3 " in story
    assert "evt_4 " not in story
    assert "evt_29 " in story
    assert "Invariant inv failed" in story
    assert "more steps (see the timeline)" in story


def test_no_story_for_a_passed_run() -> None:
    assert "What happened" not in _render(failure=None)
