"""Self-contained HTML failure report (brief §5.9, ADR-0006): standard library only.

One file with inline CSS, an SVG timeline (one lane per process or component, faults and
effects marked) and a filterable event table. Everything comes from the run's trace.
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
_NOISY = {"task.create", "task.finish", "clock.advance", "choice"}


def _lane(event: dict[str, Any]) -> str:
    kind = event["kind"]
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


def _color(kind: str) -> str:
    if kind == "sim.failure":
        return "#c62828"
    if kind.startswith("fault.") or kind == "process.crash":
        return "#ef6c00"
    if kind == "effect":
        return "#2e7d32"
    if kind.startswith("process."):
        return "#1565c0"
    if kind in ("io.effect", "http.request"):
        return "#6a1b9a"
    return "#78909c"


def _details(event: dict[str, Any]) -> str:
    return ", ".join(f"{k}={v}" for k, v in event.items() if k not in _HIDDEN)


def _timeline(events: list[dict[str, Any]], end: float) -> str:
    lanes: list[str] = []
    for e in events:
        lane = _lane(e)
        if lane not in lanes:
            lanes.append(lane)
    width, left, row, pad = 1000, 190, 30, 14
    span = max(end, 1e-9)
    height = row * len(lanes) + 36
    parts = [
        f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="timeline" '
        f'xmlns="http://www.w3.org/2000/svg">'
    ]
    for i, lane in enumerate(lanes):
        y = 20 + i * row
        parts.append(f'<text x="{pad}" y="{y + 5}" class="lane">{html.escape(lane)}</text>')
        parts.append(f'<line x1="{left}" y1="{y}" x2="{width - pad}" y2="{y}" class="track"/>')
    for e in events:
        x = left + (width - pad - left) * (e["t"] / span)
        y = 20 + lanes.index(_lane(e)) * row
        r = 6 if e["kind"] in ("sim.failure", "process.crash") else 4
        title = html.escape(f"t={e['t']:.6f}s {e['kind']} {_details(e)}")
        parts.append(
            f'<circle cx="{x:.1f}" cy="{y}" r="{r}" fill="{_color(e["kind"])}">'
            f"<title>{title}</title></circle>"
        )
    parts.append(
        f'<text x="{left}" y="{height - 10}" class="axis">0 s</text>'
        f'<text x="{width - pad}" y="{height - 10}" class="axis" text-anchor="end">{end:.3f} s</text>'
    )
    parts.append("</svg>")
    return "".join(parts)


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
    end = events[-1]["t"] if events else 0.0
    shown = [e for e in events if e["kind"] not in _NOISY]
    decisions = [(i, c) for i, c in enumerate(choices) if c.value]

    if failure is None:
        headline = "<p class='ok'>The run passed.</p>"
    else:
        what = failure.invariant or failure.exception_type or failure.kind
        headline = (
            f"<p class='bad'><b>{html.escape(failure.kind)}</b>: <code>{html.escape(str(what))}</code>"
            f" at virtual t={failure.virtual_time:.6f}s (trace event {failure.trace_position})</p>"
            f"<pre class='msg'>{html.escape(failure.message)}</pre>"
        )
    rows = "".join(
        f"<tr><th>{html.escape(k)}</th><td>{html.escape(v)}</td></tr>" for k, v in summary
    )
    decision_rows = (
        "".join(
            f"<tr><td>{i}</td><td><code>{html.escape(c.kind)}</code></td><td>{c.value} / {c.n}</td></tr>"
            for i, c in decisions
        )
        or "<tr><td colspan='3'>none: every choice took its benign default (0)</td></tr>"
    )
    event_rows = "".join(
        f"<tr class='{html.escape(e['kind'].split('.')[0])}' "
        f"style='border-left:4px solid {_color(e['kind'])}'>"
        f"<td>{e['t']:.6f}</td><td>{html.escape(_lane(e))}</td>"
        f"<td><code>{html.escape(e['kind'])}</code></td><td>{html.escape(_details(e))}</td></tr>"
        for e in shown
    )
    replay = f"<p>Replay: <code>{html.escape(replay_command)}</code></p>" if replay_command else ""
    data = html.escape(json.dumps({"events": len(events), "choices": len(choices)}))
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<style>
:root {{ color-scheme: light dark; --fg:#1b1f23; --muted:#5f6b76; --line:#d0d7de; --bg:#ffffff; --bad:#c62828; --ok:#2e7d32; }}
@media (prefers-color-scheme: dark) {{ :root {{ --fg:#e6edf3; --muted:#9aa7b4; --line:#30363d; --bg:#0d1117; --bad:#ff7b72; --ok:#7ee787; }} }}
body {{ font: 14px/1.5 system-ui, sans-serif; color: var(--fg); background: var(--bg);
       max-width: 1100px; margin: 2rem auto; padding: 0 1rem; }}
h1 {{ font-size: 1.4rem; margin-bottom: .2rem; }} h2 {{ font-size: 1.05rem; margin-top: 2rem; }}
code, pre {{ font: 12.5px ui-monospace, SFMono-Regular, Menlo, monospace; }}
.bad {{ color: var(--bad); }} .ok {{ color: var(--ok); }}
pre.msg {{ background: rgba(198,40,40,.08); padding: .6rem; white-space: pre-wrap; border-radius: 6px; }}
table {{ border-collapse: collapse; width: 100%; }}
th, td {{ text-align: left; padding: 3px 8px; border-bottom: 1px solid var(--line); vertical-align: top; }}
th {{ color: var(--muted); font-weight: 500; width: 14rem; }}
#events td:first-child {{ padding-left: 12px; }}
svg {{ width: 100%; height: auto; border: 1px solid var(--line); border-radius: 6px; }}
svg .lane {{ font-size: 15px; fill: var(--muted); }} svg .axis {{ font-size: 13px; fill: var(--muted); }}
code {{ overflow-wrap: anywhere; }} td {{ overflow-wrap: anywhere; }}
svg .track {{ stroke: var(--line); }}
input {{ font: inherit; padding: 4px 8px; width: 20rem; margin-bottom: .5rem; }}
.legend span {{ margin-right: 1rem; }} .legend i {{ display:inline-block; width:10px; height:10px; border-radius:50%; margin-right:4px; }}
</style></head><body data-faultbed="{data}">
<h1>{html.escape(title)}</h1>
{headline}
{replay}
<h2>Run</h2><table>{rows}</table>
<h2>Decisions ({len(decisions)} of {len(choices)} choices deviate from the default)</h2>
<table><tr><th>#</th><th>choice</th><th>value</th></tr>{decision_rows}</table>
<h2>Timeline</h2>
<p class="legend"><span><i style="background:#c62828"></i>failure</span><span><i style="background:#ef6c00"></i>fault / crash</span><span><i style="background:#2e7d32"></i>side effect</span><span><i style="background:#1565c0"></i>process</span><span><i style="background:#6a1b9a"></i>I/O effect</span><span><i style="background:#78909c"></i>other</span></p>
{_timeline(shown, end)}
<h2>Events ({len(shown)} shown; task, clock and choice events omitted)</h2>
<input id="filter" placeholder="filter, e.g. fault or webhook" aria-label="filter events">
<table id="events"><tr><th>t (s)</th><th>lane</th><th>event</th><th>details</th></tr>{event_rows}</table>
<script>
document.getElementById('filter').addEventListener('input', function () {{
  var q = this.value.toLowerCase();
  document.querySelectorAll('#events tr:not(:first-child)').forEach(function (r) {{
    r.style.display = r.textContent.toLowerCase().indexOf(q) >= 0 ? '' : 'none';
  }});
}});
</script>
</body></html>
"""
