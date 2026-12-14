"""Probe only (2-3 step 1): does the host deliver a response in two pieces?

Not linked from any page. Sends one NDJSON line at once and a second after a
pause, so a client can record when each piece arrives.
"""
import json
import time

from flask import Blueprint, Response, request, stream_with_context

stream_probe_bp = Blueprint("stream_probe", __name__)

PROBE_PAGE = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>stream probe</title><body style="font:15px/1.6 -apple-system,sans-serif;margin:16px">
<p>delay <input id="d" value="2" size="3">s pad <input id="p" value="0" size="5"> <button id="go">run</button></p>
<pre id="out"></pre><script>
document.getElementById('go').onclick = async () => {
  const out = document.getElementById('out'); out.textContent = '';
  const t0 = performance.now(), log = s => out.textContent += s + '\\n';
  const r = await fetch('/api/_probe/stream?delay=' + d.value + '&pad=' + p.value + '&t=' + Date.now(), {cache: 'no-store'});
  log('headers ' + Math.round(performance.now() - t0) + 'ms');
  const reader = r.body.getReader(), dec = new TextDecoder(); let buf = '';
  for (;;) {
    const {done, value} = await reader.read(); if (done) break;
    buf += dec.decode(value, {stream: true}); let i;
    while ((i = buf.indexOf('\\n')) >= 0) { const line = JSON.parse(buf.slice(0, i)); buf = buf.slice(i + 1);
      log(line.part + ' arrived ' + Math.round(performance.now() - t0) + 'ms (server ' + line.server_ms + 'ms)'); }
  }
  log('done ' + Math.round(performance.now() - t0) + 'ms');
};
</script>"""


@stream_probe_bp.route("/_probe/stream")
def stream_probe_page():
    return Response(PROBE_PAGE, mimetype="text/html", headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"})


@stream_probe_bp.route("/api/_probe/stream")
def stream_probe():
    delay = min(max(float(request.args.get("delay") or 2), 0), 8)
    pad = min(max(int(request.args.get("pad") or 0), 0), 16384)
    started = time.monotonic()

    def line(part):
        body = {"part": part, "server_ms": int((time.monotonic() - started) * 1000)}
        if pad:
            body["pad"] = " " * pad
        return json.dumps(body) + "\n"

    def generate():
        yield line("first")
        time.sleep(delay)
        yield line("final")

    return Response(stream_with_context(generate()), mimetype="application/x-ndjson",
                    headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no", "X-Robots-Tag": "noindex"})
