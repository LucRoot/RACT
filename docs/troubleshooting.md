# RACT Troubleshooting Guide

Common problems and how to fix them.

## Installation issues

**Symptom:** `ModuleNotFoundError: No module named 'ract'` after install.  
**Cause:** The package was installed into a different Python environment or the editable install was not performed from the repo root.  
**Fix:** Activate the correct virtual environment and reinstall from the project root:

```bash
.venv/Scripts/python -m pip install -e .
```

## Provider connection failures

**Symptom:** `ract doctor` reports a provider as unreachable or every plan fails with a timeout.  
**Cause:** The provider endpoint in `ract.yaml` is wrong, the local model server is not running, or a firewall is blocking the port.  
**Fix:** Check the endpoint with curl and verify the model server is healthy:

```bash
curl http://127.0.0.1:11435/v1/health
```

Then update `ract.yaml` so the provider URL matches the running server.

The failed request says which of these happened:

- `nothing is answering at <url> (connection refused)`: a server on this machine
  refused the connection; nothing is listening on that port.
- `nothing is answering at <url>`: a server on this machine did not take the
  connection within half a second. On Windows a refusal is often reported this way, so this
  can be a stopped server or one that is stuck.
- `<url> did not answer within N s; a model that thinks can need minutes:
  raise timeout in this provider's block in ract.yaml`: the server took the
  connection but sent no reply within the provider's `timeout` (60 s by
  default, 600 s for a `local` provider). A loop step asks for the whole
  reply at once, so a model that is still thinking sends nothing until it is
  done. A streamed reply that pauses that long between parts, or a server
  that is busy or stuck, looks the same. Raise `timeout` (in seconds) in that
  provider's block.
- `<url> did not answer within N s`: a server on another machine did not take
  the connection within the provider's `timeout`; a firewall that drops
  packets looks like this.
- `could not connect to <url>`: a server on another machine could not be reached
  (wrong host name, no route, or refused).

`ract doctor` checks a provider with the same wait, the provider's `timeout`,
and names it as N s: it says `did not answer within N s` for the streaming
check. For the chat and tool calling checks, a server that took the connection
but did not answer gives `unknown`, not a failure, with `did not answer within
N s; the route may be busy, run doctor again`, and its next step says to raise
`timeout` for a slow model. A chat check that cannot connect in that time fails
with `could not connect within N s; check that the server is running and the
url is right`.

## Thermal throttling during long runs

**Symptom:** Model calls slow to a crawl or the host becomes unresponsive during a council run.  
**Cause:** The local model servers are pushing the CPU/GPU past its thermal ceiling and the OS is throttling.  
**Fix:** Check `max_temp_c` from the health endpoint. If it is near 96 °C, stop the council and let the machine cool, or reduce concurrency by running one model stream at a time.

```bash
curl -s http://127.0.0.1:11435/v1/health | python -c "import sys,json; print(json.load(sys.stdin)['thermal']['max_temp_c'])"
```

## Git push failures

**Symptom:** `ract release` or a manual `git push` is rejected with a permission error.  
**Cause:** GitHub authentication is missing or the remote URL uses HTTPS without a token.  
**Fix:** Ensure `gh auth status` shows an authenticated user, or switch the remote to SSH:

```bash
git remote set-url origin git@github.com:LucRoot/RACT.git
```

## No consolidation candidates found

**Symptom:** `ract consolidate scan --json` returns an empty `issues` list.  
**Cause:** The scanned modules are not similar enough to meet the default similarity threshold.  
**Fix:** Lower the thresholds or restrict the scan to a smaller set of files:

```bash
ract consolidate scan --similarity-threshold 0.7 --merge-threshold 0.6 --paths src/ract
```
