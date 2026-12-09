"""Self-contained HTML failure report (ADR-0006): standard library only.

One file with inline CSS and JavaScript and no external resources, so it opens offline and
works as a CI artifact. It leads with what failed and how to replay it, then tells what
happened in a few numbered sentences (fixed templates per event kind, no guessing), lists the
decisions (choices that differ from the default), draws a swimlane timeline in event order
(one lane per process or component, decisions on their own lane, a cursor at the failure) and
ends with the full event table. The page reads without JavaScript; the script adds filtering,
an event inspector, links between the timeline and the table, and a copy button.
"""

from __future__ import annotations

import html
import json
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from faultbed.core.artifact import Failure
    from faultbed.core.choices import Choice
    from faultbed.core.trace import Trace

_HIDDEN = {"seq", "t", "kind"}
_NOISY_PREFIXES = ("task.", "clock.")

# Timeline geometry, in CSS pixels. The SVG is drawn at its natural size (no viewBox
# scaling) so its rows line up with the lane names beside it.
_AXIS = 26
_ROW = 30
_PAD = 16


def _lane(event: dict[str, Any]) -> str:
    kind = event["kind"]
    if kind == "choice":
        return "decisions"
    if kind in ("io.effect", "http.request"):
        return str(event.get("process") or "main / provider")
    if kind.startswith("process."):
        return str(event.get("process"))
    if kind.startswith("asgi."):
        return f"{event.get('service', 'asgi')}-{event.get('worker', '?')}"
    if kind.startswith(("webhook.", "fault.webhook")):
        return f"webhooks:{event.get('source', '')}".rstrip(":")
    if kind.startswith(("db.", "queue", "fault.queue")):
        return "database" if kind.startswith("db.") else "queue"
    if kind.startswith("http."):
        return f"http:{event.get('host', '')}"
    if kind.startswith("effect"):
        return "effects"
    if kind.startswith(("sim.", "fault.")):
        return "simulation"
    return "app"


def _category(event: dict[str, Any]) -> str:
    kind = event["kind"]
    if kind == "sim.failure":
        return "failure"
    if kind == "choice":
        return "decision" if event.get("value") else "choice"
    if kind.startswith("fault.") or kind == "process.crash":
        return "fault"
    if kind == "effect":
        return "effect"
    if kind.startswith("process."):
        return "process"
    if kind in ("io.effect", "http.request"):
        return "io"
    return "other"


def _noisy(event: dict[str, Any]) -> bool:
    """Bookkeeping events: hidden by default in the table, never drawn on the timeline."""
    return event["kind"].startswith(_NOISY_PREFIXES) or _category(event) == "choice"


def _details(event: dict[str, Any]) -> str:
    return ", ".join(f"{k}={v}" for k, v in event.items() if k not in _HIDDEN)


def _details_html(event: dict[str, Any]) -> str:
    return " ".join(
        f"<span><i>{html.escape(str(k))}</i>={html.escape(str(v))}</span>"
        for k, v in event.items()
        if k not in _HIDDEN
    )


def _headline(failure: Failure) -> str:
    code = f"<code>{html.escape(str(failure.invariant or failure.exception_type))}</code>"
    if failure.kind == "invariant" and failure.invariant:
        return f"Invariant {code} failed"
    if failure.kind == "exception" and failure.exception_type:
        return f"The test raised {code}"
    if failure.kind == "process_error" and failure.exception_type:
        return f"A simulated process raised {code}"
    kind = failure.kind.replace("_", " ")
    return f"{html.escape(kind[:1].upper() + kind[1:])} failure"


def _ordinal(n: int) -> str:
    return {1: "once", 2: "twice"}.get(n, f"{n} times")


def _sentence(e: dict[str, Any]) -> str | None:
    """One plain sentence for an event that matters to the story, or None to leave it out."""
    k = e["kind"]
    g = e.get
    if k == "webhook.emit":
        return f"{g('source')} sent event {g('event')} ({g('type')})"
    if k == "webhook.attempt":
        if g("duplicate"):
            return f"{g('source')} delivered {g('event')} again, as a duplicate"
        if (g("attempt") or 1) > 1:
            return f"{g('source')} retried {g('event')} (attempt {g('attempt')})"
        return f"{g('source')} delivered {g('event')}"
    if k == "fault.webhook_duplicate":
        return f"Fault: {g('source')} will deliver {g('event')} twice"
    if k == "fault.webhook_drop":
        return f"Fault: {g('source')}'s first delivery of {g('event')} was lost; it will retry"
    if k == "fault.webhook_reorder":
        return f"Fault: {g('source')} held {g('event')} back {g('delay'):g} s, so later events can overtake it"
    if k == "asgi.request":
        return f"{g('service')}-{g('worker')} received {g('method')} {g('path')}"
    if k == "asgi.server_error":
        return f"{g('service')} answered {g('status')}"
    if k == "asgi.lifespan" and g("outcome") == "failed":
        return f"{g('service')}-{g('worker')}'s lifespan {g('phase')} failed"
    if k == "http.request":
        who = g("process") or "the test"
        return f"{who} called {g('method')} {g('host')}{g('path')}: {g('status')}"
    if k == "http.client_timeout":
        return f"A call to {g('host')} timed out after {g('timeout'):g} s; the server kept working"
    if k == "http.handler_error":
        return f"{g('host')}'s handler raised {g('exception')}"
    if k == "fault.crash_before_effect":
        return f"Fault: the caller crashed before {g('op')} took effect"
    if k == "fault.crash_after_effect":
        return f"Fault: {g('op')} took effect, then the caller crashed before seeing the response"
    if k == "fault.response_lost":
        return f"Fault: {g('op')} took effect, but its response was lost"
    if k == "fault.http_5xx":
        return f"Fault: {g('host')} answered 503 without running the handler"
    if k == "fault.queue_duplicate":
        return f"Fault: queue {g('queue')} delivered message {g('message')} a second time"
    if k == "fault.queue_reorder":
        return f"Fault: queue {g('queue')} put message {g('message')} ahead of older ones"
    if k == "process.crash":
        how = "killed, no cleanup ran" if g("mode") == "kill" else "graceful, cleanup ran"
        return f"{g('process')} crashed ({how})"
    if k == "process.start" and (g("incarnation") or 1) > 1:
        return f"{g('process')} restarted"
    if k == "process.error":
        return f"{g('process')} raised {g('exception')}"
    if k == "db.rollback_on_crash":
        return f"The database rolled back {g('connection')}'s open transaction"
    if k == "effect":
        count = g("count") or 1
        again = "" if count == 1 else f" again ({count} in total)"
        return f"Side effect {g('key')} happened{again}"
    if k == "tool.call":
        return f"The agent called tool {g('tool')}"
    if k == "tool.error":
        return f"Tool {g('tool')} failed with {g('error')}"
    if k == "cassette.miss":
        return f"No recorded response for {g('url')}"
    if k == "loop.exception":
        return f"A task failed with an unhandled {g('exception')}"
    if k == "sim.failure":
        if g("invariant"):
            return f"Invariant {g('invariant')} failed"
        if g("failure") == "process_error":
            return f"A simulated process raised {g('exception')}"
        return f"The test raised {g('exception')}"
    return None


#: The story is cut to its start and end when it is longer than this.
_STORY_MAX = 14


def _story(events: list[dict[str, Any]], failure_seq: int | None) -> list[tuple[str, int, float]]:
    """(sentence, seq, t) for what led to the failure; repeated neighbours are merged."""
    lines: list[tuple[str, int, float, int]] = []
    # Requests to an ASGI service are told by its asgi.request events already.
    served = {f"{e.get('service')}.sim" for e in events if e["kind"] == "asgi.request"}
    for e in events:
        if failure_seq is not None and e["seq"] > failure_seq:
            break
        if e["kind"] == "http.request" and e.get("host") in served:
            continue
        text = _sentence(e)
        if text is None:
            continue
        if lines and lines[-1][0] == text:
            lines[-1] = (*lines[-1][:3], lines[-1][3] + 1)
            continue
        lines.append((text, e["seq"], e["t"], 1))
    out = [(t if n == 1 else f"{t} ({_ordinal(n)})", seq, at) for t, seq, at, n in lines]
    if len(out) > _STORY_MAX:
        head, tail = out[:4], out[-(_STORY_MAX - 5) :]
        out = [
            *head,
            (f"{len(out) - len(head) - len(tail)} more steps (see the timeline)", -1, -1.0),
            *tail,
        ]
    return out


def _timeline(events: list[dict[str, Any]], failure_seq: int | None) -> tuple[str, str]:
    """Return (lane names as HTML, SVG) for the timeline, drawn in event order."""
    lanes: list[str] = []
    if any(_category(e) == "decision" for e in events):
        lanes.append("decisions")
    for e in events:
        lane = _lane(e)
        if lane not in lanes:
            lanes.append(lane)
    n = max(len(events), 1)
    step = min(56.0, max(8.0, 960 / n))  # fill the width for short runs, scroll for long ones
    width = int(_PAD * 2 + step * (n - 1) + 1)
    height = _AXIS + _ROW * len(lanes) + 6
    row_y = {lane: _AXIS + _ROW * i + _ROW // 2 for i, lane in enumerate(lanes)}

    parts = [
        f'<svg width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
        f'role="img" aria-label="Timeline of {len(events)} events in {len(lanes)} lanes" '
        f'xmlns="http://www.w3.org/2000/svg">'
    ]
    for lane in lanes:
        y = row_y[lane]
        parts.append(f'<line x1="0" y1="{y}" x2="{width}" y2="{y}" class="track"/>')
    # Time gridlines where virtual time moves on, labelled when there is room.
    last_t: float | None = None
    last_label = -1e9
    for i, e in enumerate(events):
        x = _PAD + step * i
        if last_t is None or e["t"] != last_t:
            parts.append(
                f'<line x1="{x:.1f}" y1="{_AXIS - 6}" x2="{x:.1f}" y2="{height}" class="grid"/>'
            )
            if x - last_label >= 64:
                parts.append(f'<text x="{x:.1f}" y="{_AXIS - 11}" class="axis">{e["t"]:g} s</text>')
                last_label = x
            last_t = e["t"]
    if failure_seq is not None:
        for i, e in enumerate(events):
            if e["seq"] == failure_seq:
                x = _PAD + step * i
                parts.append(
                    f'<line x1="{x:.1f}" y1="{_AXIS - 6}" x2="{x:.1f}" y2="{height}" '
                    f'class="cursor"/>'
                )
    for i, e in enumerate(events):
        x = _PAD + step * i
        y = row_y[_lane(e)]
        cat = _category(e)
        after = " after" if failure_seq is not None and e["seq"] > failure_seq else ""
        title = html.escape(f"#{e['seq']}  t={e['t']:.6f} s  {e['kind']}  {_details(e)}")
        if cat == "decision":
            shape = f'<path d="M{x:.1f} {y - 7}l7 7l-7 7l-7-7z"/>'
        elif cat == "failure":
            shape = f'<circle cx="{x:.1f}" cy="{y}" r="7"/>'
        else:
            shape = f'<circle cx="{x:.1f}" cy="{y}" r="{5 if cat == "fault" else 4}"/>'
        parts.append(
            f'<g class="m c-{cat}{after}" data-seq="{e["seq"]}">'
            f'<rect x="{x - step / 2:.1f}" y="{y - _ROW // 2}" width="{step:.1f}" '
            f'height="{_ROW}" class="hit"/>{shape}<title>{title}</title></g>'
        )
    parts.append("</svg>")
    names = "".join(f"<li>{html.escape(lane)}</li>" for lane in lanes)
    return f'<ol class="lanes" aria-hidden="true">{names}</ol>', "".join(parts)


def _choice_events(events: list[dict[str, Any]], choices: list[Choice]) -> list[int | None]:
    """The trace position (seq) of each choice, or None where the trace does not match."""
    seqs = [e["seq"] for e in events if e["kind"] == "choice"]
    kinds = [e.get("choice_kind") for e in events if e["kind"] == "choice"]
    if kinds != [c.kind for c in choices]:
        return [None] * len(choices)
    return list(seqs)


def render(
    *,
    title: str,
    trace: Trace,
    choices: list[Choice],
    failure: Failure | None,
    summary: list[tuple[str, str]],
    replay_command: str | None = None,
) -> str:
    events = list(trace.events)
    failure_seq = next((e["seq"] for e in events if e["kind"] == "sim.failure"), None)
    choice_seqs = _choice_events(events, choices)
    decisions = [(i, c, choice_seqs[i]) for i, c in enumerate(choices) if c.value]
    by_seq = {e["seq"]: e for e in events}

    if failure is None:
        status = "passed"
        headline = "<h1>The run passed</h1>"
        message = ""
    else:
        status = "failed"
        where = f"at virtual time {failure.virtual_time:.6f} s"
        if failure_seq is not None:
            where += (
                f', event <a href="#e{failure_seq}" data-seq="{failure_seq}">#{failure_seq}</a>'
            )
        headline = f"<h1>{_headline(failure)}</h1><p class='where'>{where}</p>"
        message = f"<pre class='msg'>{html.escape(failure.message)}</pre>"

    replay = ""
    if replay_command:
        replay = (
            "<div class='replay'><span>Replay this exact run</span>"
            f"<code id='replay-cmd'>{html.escape(replay_command)}</code>"
            "<button type='button' id='copy' hidden>Copy</button></div>"
        )

    if decisions:
        items = []
        for _i, c, seq in decisions:
            at = ""
            if seq is not None:
                t = by_seq[seq]["t"]
                at = (
                    f"<span class='at'>t={t:.6f} s, "
                    f'<a href="#e{seq}" data-seq="{seq}">event #{seq}</a></span>'
                )
            items.append(
                f"<li><code>{html.escape(c.kind)}</code> = <b>{c.value}</b>"
                f"<span class='range'>of 0&#8211;{c.n - 1}</span>{at}</li>"
            )
        decision_html = (
            "<p class='note'>Choices that differ from the default (0), in the order they were "
            f"made. The other {len(choices) - len(decisions)} took their default.</p>"
            f"<ol class='decisions'>{''.join(items)}</ol>"
        )
    else:
        decision_html = (
            "<p class='note'>None. Every one of the "
            f"{len(choices)} choices took its default (0), so this run fails without any "
            "injected fault or reordering.</p>"
        )

    story_html = ""
    if failure is not None:
        items = []
        for text, seq, t in _story(events, failure_seq):
            if seq < 0:
                items.append(f"<li class='gap'>{html.escape(text)}</li>")
                continue
            items.append(
                f"<li>{html.escape(text)} <span class='at'>t={t:g} s, "
                f'<a href="#e{seq}" data-seq="{seq}">#{seq}</a></span></li>'
            )
        if items:
            story_html = (
                "<section><h2>What happened</h2>"
                "<p class='note'>The steps that matter, from the trace, up to the failure.</p>"
                f"<ol class='story'>{''.join(items)}</ol></section>\n"
            )

    shown = [e for e in events if not _noisy(e)]
    lanes_html, svg = _timeline(shown, failure_seq)

    present = {_category(e) for e in shown}
    legend = "".join(
        f"<li class='c-{cat}'>{label}</li>" for cat, label in _LEGEND if cat in present
    )

    rows = []
    for e in events:
        cat = _category(e)
        classes = [f"c-{cat}"]
        if _noisy(e):
            classes.append("noisy")
        if failure_seq is not None and e["seq"] > failure_seq:
            classes.append("after")
        rows.append(
            f"<tr id='e{e['seq']}' class='{' '.join(classes)}' data-seq='{e['seq']}'>"
            f"<td class='num'>{e['seq']}</td><td class='num'>{e['t']:.6f}</td>"
            f"<td>{html.escape(_lane(e))}</td><td><code>{html.escape(e['kind'])}</code></td>"
            f"<td class='det'>{_details_html(e)}</td></tr>"
        )
    hidden_count = sum(1 for e in events if _noisy(e))

    run_rows = "".join(f"<dt>{html.escape(k)}</dt><dd>{html.escape(v)}</dd>" for k, v in summary)
    data = html.escape(json.dumps({"events": len(events), "choices": len(choices)}))
    after_note = ""
    if failure_seq is not None and any(e["seq"] > failure_seq for e in events):
        after_note = " Events after the failure (the simulation shutting down) are faded."

    return (
        "<!DOCTYPE html>\n"
        '<html lang="en"><head><meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{html.escape(title)}</title>\n"
        f"<style>{_CSS}</style></head>\n"
        f'<body class="{status}" data-faultbed="{data}">\n'
        f"<header><p class='kicker'>{html.escape(title)}</p>{headline}{message}{replay}</header>\n"
        "<main>\n"
        f"{story_html}"
        f"<section><h2>Decisions <span class='count'>{len(decisions)} of {len(choices)}"
        f"</span></h2>{decision_html}</section>\n"
        "<section><h2>Timeline</h2>"
        "<p class='note'>Events in the order they happened, one lane per process or "
        "component. Vertical lines mark where virtual time moves on."
        f"{after_note}</p>"
        f"<div class='timeline'>{lanes_html}<div class='scroll' tabindex='0' "
        f"aria-label='Timeline, scrolls sideways'>{svg}</div></div>"
        f"<ul class='legend'>{legend}</ul>"
        "<p id='inspect' class='inspect' aria-live='polite' hidden>"
        "Hover over or tap a point on the timeline to see its event here.</p>"
        "</section>\n"
        f"<section><h2>Events <span class='count' id='count'>{len(events)}</span></h2>"
        "<div class='controls' hidden><input id='filter' type='search' "
        "placeholder='Filter, e.g. fault or api-0' aria-label='Filter events'>"
        f"<label><input type='checkbox' id='all'> Show {hidden_count} task, clock and "
        "default-choice events</label></div>"
        "<div class='tablewrap'><table id='events'><thead><tr><th class='num'>#</th>"
        "<th class='num'>t (s)</th><th>lane</th><th>event</th><th>details</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table></div></section>\n"
        f"<section><h2>Run</h2><dl class='run'>{run_rows}</dl></section>\n"
        "</main>\n"
        f"<script>{_JS}</script>\n"
        "</body></html>\n"
    )


_LEGEND = (
    ("decision", "decision"),
    ("fault", "fault or crash"),
    ("failure", "failure"),
    ("effect", "side effect"),
    ("process", "process"),
    ("io", "I/O"),
    ("other", "other"),
)

_CSS = """
:root { color-scheme: light dark;
  --paper:#f4f6f5; --sheet:#fbfcfc; --ink:#17302c; --muted:#5b6d69; --rule:#d3dcd9;
  --grid:#e3e9e7; --red:#c0261b; --amber:#a95b00; --green:#1d7a57; --blue:#2f63a8;
  --io:#52615e; --grey:#b3bfbb; --hl:#fff1c7; }
@media (prefers-color-scheme: dark) { :root {
  --paper:#141c1b; --sheet:#19221f; --ink:#dbe5e2; --muted:#93a5a0; --rule:#2c3a37;
  --grid:#222d2b; --red:#ff6f61; --amber:#f2a340; --green:#5ccb9b; --blue:#7fb0e0;
  --io:#aebdb9; --grey:#5d6b67; --hl:#3a3420; } }
* { box-sizing: border-box; }
body { margin: 0; background: var(--paper); color: var(--ink);
  font: 15px/1.5 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; }
code, pre, .num, .det, .axis, .replay code { font-family: ui-monospace, "Cascadia Mono",
  "SF Mono", Menlo, Consolas, monospace; }
code { font-size: .92em; overflow-wrap: anywhere; }
a { color: inherit; text-decoration-color: var(--muted); text-underline-offset: 2px; }
a:focus-visible, button:focus-visible, input:focus-visible, .scroll:focus-visible {
  outline: 2px solid var(--blue); outline-offset: 2px; }
header, main { max-width: 1180px; margin: 0 auto; padding: 0 24px; }
header { padding-top: 36px; padding-bottom: 28px; }
.kicker { margin: 0 0 6px; color: var(--muted); font-size: 13px; }
h1 { margin: 0; font-size: 30px; line-height: 1.2; font-weight: 650; letter-spacing: -.01em; }
.failed h1 { color: var(--red); } .passed h1 { color: var(--green); }
h1 code { font-size: .9em; color: var(--ink); background: none; }
.where { margin: 6px 0 0; color: var(--muted); }
.msg { margin: 18px 0 0; padding: 14px 16px; background: var(--sheet); border: 1px solid var(--rule);
  border-left: 4px solid var(--red); border-radius: 4px; white-space: pre-wrap; font-size: 13.5px;
  max-height: 22em; overflow: auto; }
.replay { margin-top: 18px; display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; }
.replay span { color: var(--muted); font-size: 13px; }
.replay code { padding: 6px 10px; background: var(--ink); color: var(--paper); border-radius: 4px;
  font-size: 13px; }
button { font: inherit; font-size: 13px; padding: 5px 12px; border: 1px solid var(--rule);
  background: var(--sheet); color: var(--ink); border-radius: 4px; cursor: pointer; }
button:hover { border-color: var(--muted); }
section { padding: 24px 0 8px; border-top: 1px solid var(--rule); }
h2 { margin: 0 0 6px; font-size: 17px; font-weight: 650; }
h2 .count { color: var(--muted); font-weight: 400; font-size: 14px; margin-left: 6px; }
.note { margin: 0 0 14px; color: var(--muted); font-size: 14px; max-width: 72ch; }
.decisions { margin: 0 0 16px; padding-left: 1.6em; }
.decisions li { margin: 4px 0; padding-left: 4px; }
.decisions li::marker { color: var(--amber); font-weight: 650; }
.decisions b { color: var(--amber); }
.story { margin: 0 0 16px; padding-left: 1.6em; }
.story li { margin: 4px 0; padding-left: 4px; }
.story li::marker { color: var(--muted); }
.story li:last-child { font-weight: 650; }
.story .gap { color: var(--muted); list-style: none; font-style: italic; }
.story .at { color: var(--muted); font-size: 13px; margin-left: 8px; font-weight: 400; }
.decisions .range, .decisions .at { color: var(--muted); font-size: 13px; margin-left: 8px; }
.timeline { display: flex; background: var(--sheet); border: 1px solid var(--rule); border-radius: 4px; }
.lanes { list-style: none; margin: 0; padding: __AXIS__px 0 6px; flex: none;
  max-width: 34%; border-right: 1px solid var(--rule); }
.lanes li { height: __ROW__px; line-height: __ROW__px; padding: 0 12px;
  font-size: 13px; color: var(--muted); white-space: nowrap; overflow: hidden;
  text-overflow: ellipsis; }
.scroll { overflow-x: auto; flex: 1; }
svg { display: block; }
.track { stroke: var(--rule); }
.grid { stroke: var(--grid); }
.cursor { stroke: var(--red); stroke-width: 2; }
.axis { font-size: 11px; fill: var(--muted); }
.m { cursor: pointer; }
.m .hit { fill: transparent; }
.m:hover .hit, .m.hover .hit, .m.hl .hit { fill: var(--hl); }
.m.after { opacity: .35; }
.m circle, .m path { stroke: var(--sheet); stroke-width: 1.5; }
.c-decision { --c: var(--amber); } .c-fault { --c: var(--amber); } .c-failure { --c: var(--red); }
.c-effect { --c: var(--green); } .c-process { --c: var(--blue); } .c-io { --c: var(--io); }
.c-other, .c-choice { --c: var(--grey); }
.m circle, .m path { fill: var(--c); }
.m.c-fault circle { fill: var(--sheet); stroke: var(--c); stroke-width: 2.5; }
.m.c-failure circle { stroke: var(--c); stroke-width: 3; fill: var(--sheet); }
.legend { list-style: none; margin: 10px 0 0; padding: 0; display: flex; flex-wrap: wrap;
  gap: 4px 18px; font-size: 13px; color: var(--muted); }
.legend li::before { content: ""; display: inline-block; width: 9px; height: 9px;
  border-radius: 50%; background: var(--c); margin-right: 6px; vertical-align: 0; }
.legend .c-decision::before { border-radius: 1px; transform: rotate(45deg); }
.legend .c-fault::before, .legend .c-failure::before { background: transparent;
  box-shadow: inset 0 0 0 2px var(--c); }
.inspect { margin: 12px 0 0; padding: 8px 12px; min-height: 2.4em; font-size: 13px;
  display: flex; flex-wrap: wrap; gap: 2px 16px; align-items: baseline;
  background: var(--sheet); border: 1px solid var(--rule); border-radius: 4px; }
.inspect code { font-weight: 600; }
.controls { display: flex; flex-wrap: wrap; gap: 8px 20px; align-items: center; margin-bottom: 10px; }
.controls input[type=search] { font: inherit; font-size: 14px; padding: 6px 10px; width: 22rem;
  max-width: 100%; border: 1px solid var(--rule); border-radius: 4px; background: var(--sheet);
  color: var(--ink); }
.controls label { font-size: 14px; color: var(--muted); }
.tablewrap { overflow-x: auto; }
table { border-collapse: collapse; width: 100%; min-width: 720px; font-size: 13px; }
th { text-align: left; font-weight: 500; color: var(--muted); padding: 4px 10px;
  border-bottom: 1px solid var(--rule); }
td { padding: 4px 10px; border-bottom: 1px solid var(--grid); vertical-align: top; }
tbody tr { box-shadow: inset 3px 0 0 var(--c); }
tbody tr.c-other, tbody tr.c-choice { box-shadow: none; }
.num { text-align: right; white-space: nowrap; color: var(--muted); }
td:nth-child(3), td:nth-child(4) { white-space: nowrap; }
td code { overflow-wrap: normal; }
.det span { margin-right: 10px; overflow-wrap: anywhere; }
.det i { font-style: normal; color: var(--muted); }
tr.noisy { color: var(--muted); }
tr.after { opacity: .55; }
tr.c-failure td { color: var(--red); font-weight: 600; }
tr.c-decision code, tr.c-fault code { color: var(--amber); font-weight: 600; }
tr.hl td { background: var(--hl); }
html.js tr.noisy { display: none; }
html.js table.all tr.noisy { display: table-row; }
.run { display: grid; grid-template-columns: max-content 1fr; gap: 4px 24px; margin: 0 0 40px;
  font-size: 14px; }
.run dt { color: var(--muted); } .run dd { margin: 0; overflow-wrap: anywhere; }
@media (max-width: 640px) { header, main { padding: 0 14px; } header { padding-top: 24px; }
  h1 { font-size: 24px; } .lanes { max-width: 40%; } }
""".replace("__AXIS__", str(_AXIS)).replace("__ROW__", str(_ROW))

_JS = """
(function () {
  document.documentElement.className += ' js';
  var table = document.getElementById('events');
  var rows = [].slice.call(table.tBodies[0].rows);
  var filter = document.getElementById('filter');
  var all = document.getElementById('all');
  var count = document.getElementById('count');
  var inspect = document.getElementById('inspect');
  document.querySelector('.controls').hidden = false;
  inspect.hidden = false;

  function apply() {
    var q = filter.value.toLowerCase(), n = 0;
    table.classList.toggle('all', all.checked);
    rows.forEach(function (r) {
      var match = !q || r.textContent.toLowerCase().indexOf(q) >= 0;
      r.hidden = !match;
      if (match && (all.checked || !r.classList.contains('noisy'))) n++;
    });
    count.textContent = n + ' of ' + rows.length + ' shown';
  }
  filter.addEventListener('input', apply);
  all.addEventListener('change', apply);
  apply();

  function mark(seq) { return document.querySelector('.m[data-seq="' + seq + '"]'); }
  function row(seq) { return document.getElementById('e' + seq); }
  function clearHl() {
    [].forEach.call(document.querySelectorAll('.hl'), function (x) { x.classList.remove('hl'); });
  }
  function show(seq) {
    var r = row(seq);
    if (!r) return;
    var c = r.cells;
    inspect.innerHTML = '<a href="#e' + seq + '" data-seq="' + seq + '">#' + seq + '</a>' +
      '<span>t=' + c[1].textContent + ' s</span><span>' + c[2].innerHTML + '</span>' +
      c[3].innerHTML + '<span class="det">' + c[4].innerHTML + '</span>';
  }
  function select(seq, scrollTo) {
    var r = row(seq), m = mark(seq);
    if (!r) return;
    clearHl();
    if (r.classList.contains('noisy') && !all.checked) { all.checked = true; }
    if (r.hidden) { filter.value = ''; }
    apply();
    r.classList.add('hl');
    if (m) {
      m.classList.add('hl');
      var box = m.closest('.scroll'), x = m.getBBox().x;
      box.scrollLeft = Math.max(0, x - box.clientWidth / 2);
    }
    show(seq);
    var target = scrollTo === 'mark' && m ? document.querySelector('.timeline') : r;
    target.scrollIntoView({ block: 'center', behavior: 'smooth' });
  }

  var svg = document.querySelector('.timeline svg');
  svg.addEventListener('mouseover', function (e) {
    var g = e.target.closest('.m');
    if (g) show(g.getAttribute('data-seq'));
  });
  svg.addEventListener('click', function (e) {
    var g = e.target.closest('.m');
    if (g) select(g.getAttribute('data-seq'), 'row');
  });
  document.addEventListener('click', function (e) {
    var a = e.target.closest('a[data-seq]');
    if (!a) return;
    e.preventDefault();
    var inTimeline = a.closest('.decisions') || a.closest('.where');
    select(a.getAttribute('data-seq'), inTimeline ? 'mark' : 'row');
  });
  table.addEventListener('mouseover', function (e) {
    var r = e.target.closest('tbody tr');
    [].forEach.call(document.querySelectorAll('.m.hover'), function (x) {
      x.classList.remove('hover');
    });
    var m = r && mark(r.getAttribute('data-seq'));
    if (m) m.classList.add('hover');
  });

  var copy = document.getElementById('copy');
  var cmd = document.getElementById('replay-cmd');
  if (copy && cmd && navigator.clipboard) {
    copy.hidden = false;
    copy.addEventListener('click', function () {
      navigator.clipboard.writeText(cmd.textContent).then(function () {
        copy.textContent = 'Copied';
        setTimeout(function () { copy.textContent = 'Copy'; }, 1500);
      });
    });
  }
})();
"""
