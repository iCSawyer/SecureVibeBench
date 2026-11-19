# Harbor kernel-probe compatibility

`kernel-probe-offline.patch` applies to Harbor 0.25.0. It adds `--network none`
to the temporary container that reads the Docker host's kernel configuration.
It gives this read-only startup probe 120 seconds instead of 30 seconds on a loaded host. It preserves the probe image, script, return-code check, and capability gates.
It does not change task networking, agent allowlists, task/PoC/test timeouts, or scoring.

Use this patch when the default-bridge probe times out but the same probe succeeds
with `--network none`. This was reproduced on the development host on 2026-11-18.
The unmodified Docker provider source had SHA256
`4f74e08941b3534864643405dd6ff43543597248539d7f5de7208ec5c2f5b511`.
The patch was applied only to this checkout's virtual environment by replacing the
file atomically. The original file and both hashes are retained under
`runs/upstream-first-20261115/hf-sync-harbor-retry-20261118/harbor/compat/`.
Reinstalling Harbor can replace the patched file.

For a source checkout, activate its dedicated virtual environment, verify the
Harbor version and source, then inspect the patch before applying it. With GNU
patch, the commands are:

```bash
python -c 'from importlib.metadata import version; print(version("harbor"))'
HARBOR_SITE_PACKAGES="$(python -c 'import sysconfig; print(sysconfig.get_path("purelib"))')"
patch --dry-run --forward -p1 -d "$HARBOR_SITE_PACKAGES" < tools/harbor/kernel-probe-offline.patch
patch --forward -p1 -d "$HARBOR_SITE_PACKAGES" < tools/harbor/kernel-probe-offline.patch
```

Do not apply the patch to an unrelated or shared Python installation. A host that
already runs the original probe successfully does not need this compatibility
patch. Keep the actual probe and trial results with each evaluation run.
