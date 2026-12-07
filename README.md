# Blue Zone + DGX Spark Monitor

A two-window Windows viewer for the Blue Zone and DGX Spark cockpit feeds. Each window shows live CPU, GPU, memory, storage, workloads, and recent history. The DGX Spark feed can also show jobs and agent activity.

## Start the feeds

- **Blue Zone** runs the read-only telemetry server. From `spark-cockpit` on the Linux host, run `python3 -m cockpit.monitor` for local access. For a separate viewer machine, pass `--host <server-ip> --allow <viewer-ip>` using the two machines' private IPv4 addresses. The TV page is available at `/tv`, and the default port is 8765.
- **DGX Spark** runs the Linux cockpit. Follow the [Spark installation instructions](spark-cockpit/README.md#install-on-the-spark-once-by-the-account-that-will-run-jobs) if you do not already have a feed.

## Open the panel

On Windows, open [`spark-cockpit/tv-app`](spark-cockpit/tv-app/) and run the following in PowerShell.

```powershell
npm.cmd ci
Copy-Item config.example.json config.json
```

Set `blueZoneUrl` and `url` in `config.json` to the Blue Zone and DGX Spark base URLs, then run `npm.cmd start`. Blue Zone opens on the left and DGX Spark on the right. See the [viewer instructions](spark-cockpit/tv-app/README.md) for single-host, fullscreen, and startup options.

## Run the server tests

On Linux, run `python3 -m pytest tests` from `spark-cockpit`.
