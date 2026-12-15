# Live verification — Palworld 1.0 → 1.1 transition (U12)

Date: 2026-12-15 (UTC), macOS arm64 Docker host
Branch/commit verified: `release/1.1.10` @ `2fc2c4128e5585d161b117c110a6a58e03145be7` (includes U12a `rcon-cli` 1.7.7 pin)
Image under test: `palworld-server:1.1.10` (`sha256:c8314798509dd0927a0fb3a8fd902cb34d0a4bee665ebfc2f147d58721527613`), built from HEAD at 2026-12-15T04:33:30Z
`rcon-cli` in image: `/usr/local/bin/rcon-cli` sha256 `252c1951aa37f2efaf23398110b00f2c1e49b613b4805e153a01dd0642f82e2b` (1.7.7)
Earlier partial run retained as baseline evidence: commit `71b6052370af7e954b131cc18ecfd4612891152e`, image `sha256:582283e00074504b15023b9498636e5ea3558a63cbf3f472c6e1b4eb66722b66` (`rcon-cli` 1.10.0). Its RCON/healthcheck findings are superseded by the 1.7.7 re-verification below; its 1.0 install evidence is preserved in §7.

## Result summary

| Step | Result |
|---|---|
| Fresh image build from HEAD (`linux/arm64`) | **PASS** — exit 0; image ID `sha256:c8314798…527613`; `rcon-cli` sha256 matches 1.7.7 |
| Phase A: 1.0 boot with `UPDATE_ON_START=false`, `CHECK_VERSION_UPDATE=true` | **PASS** — REST `/v1/api/info` HTTP 200 `v1.0.5.102999`; appmanifest buildid `25247047`; Docker health `healthy` |
| 1.0 healthcheck + RCON with `rcon-cli` 1.7.7 | **PASS** — manual `healthcheck --json` exit 0, overall `healthy` (RCON 21.79 ms); direct RCON works; prior 1.10.0 timeout finding resolved |
| Phase A: `CHECK_VERSION_UPDATE` detect-only | **PASS** — real public build `27199143` detected at 04:39:49Z; logged `Palworld update detected`, REST `/v1/api/announce OK`; no `app_update`/download/verify; manifest and all 5 file hashes unchanged |
| Phase A graceful stop (`docker stop -t 60`) | **PASS** — exit 0, 34 s; announce → shutdown API → `Server stopped successfully`; container exit code 0; no SIGKILL/force stop |
| Phase B: `UPDATE_ON_START=true` apply 1.1 | **PASS after automatic 0x6 recovery** — first `app_update` logged `Error! App '2394010' state is 0x6 after update job.`; manager performed `.steamcmd-recovery` metadata recovery, retried once, and SteamCMD completed `Success! App '2394010' fully installed.`; buildid became `27199143` |
| 1.1 boot / REST | **PASS** — `Game version is v1.1.0.106683`; REST `/v1/api/info` HTTP 200 `version: v1.1.0.106683` |
| 1.1 INI regeneration | **PASS** — regenerated at boot (`Generating server settings...`, 82 defaults / 46 overrides / 37 new settings); `ServerName="Palworld U12 Test"`, `ServerPlayerMaxNum=8`, `AdminPassword` present/non-empty/matches env (hidden) |
| 1.1 healthcheck + RCON | **PASS** — manual `healthcheck --json` exit 0 in 1.255 s, overall `healthy`, all 4 checks healthy (RCON 18.97 ms); Docker health `healthy` (FailingStreak 0); direct `rcon-cli` `Info` 65.4 ms and `ShowPlayers` 60.7 ms, exit 0 |
| Phase B post-update `CHECK_VERSION_UPDATE` check | **PASS** — 04:54:17Z check saw public `27199143`; 04:54:26Z logged `Server files are up to date` |
| Cleanup | **PASS** — Phase B graceful stop exit 0 (34 s), container removed (`docker rm` exit 0), image and evidence retained |

**Key caveat:** the first `app_update` attempt for 1.1 did hit `state is 0x6`; it was recovered automatically by the built-in metadata-recovery retry, and 1.1 then applied and booted successfully. The strict "no `state is 0x6` failure" expectation in the U12 instructions was therefore not met literally on the first attempt; the observed failure and recovery are recorded truthfully in §4.

## 1. Image build and environment

- Repo: `/Users/supersunho/Projects/docker/docker-palworld-server`, branch `release/1.1.10`, HEAD `2fc2c4128e5585d161b117c110a6a58e03145be7`.
- Build command (log `/tmp/palworld-u12/build-1.1.log`):
  ```bash
  docker buildx build --platform linux/arm64 -t palworld-server:1.1.10 .
  ```
  Exit code `0`. Image ID/digest `sha256:c8314798509dd0927a0fb3a8fd902cb34d0a4bee665ebfc2f147d58721527613`, architecture `arm64`, OS `linux`, created `2026-12-15T04:33:30.06921026Z`, label `version=1.1.10`.
- `rcon-cli` verification inside image (`/tmp/palworld-u12/evidence/rcon-cli-1.7.7-image.txt`):
  ```text
  252c1951aa37f2efaf23398110b00f2c1e49b613b4805e153a01dd0642f82e2b  /usr/local/bin/rcon-cli
  -rwxr-xr-x 1 fex fex 5374114 Aug 17 01:06 /usr/local/bin/rcon-cli
  ```
- Healthcheck config in image: `CMD-SHELL /usr/local/bin/healthcheck || exit 1`, interval 30 s, timeout 10 s, retries 3, start-period 5 m.
- Isolated test resources: `/tmp/palworld-u12/data` (Palworld install), `/tmp/palworld-u12/backups`, `/tmp/palworld-u12/logs`, `/tmp/palworld-u12/env` (mode 0600; secrets not printed), loopback ports `127.0.0.1:18211→8211/udp` and `127.0.0.1:18212→8212/tcp`. Container name `palworld-u12c`. No other containers were touched.
- Manager log timestamps are KST (UTC+9); timestamps below are converted to UTC unless marked KST.

## 2. Phase A — Palworld 1.0 with `UPDATE_ON_START=false` (detect-only)

Container `palworld-u12c` started `2026-12-15T04:33:43Z` (ID `9270eb5d357f1e339bda740936184d11fef22d653e62ff01d98e87af8fd530bc`, saved in `/tmp/palworld-u12/evidence/phase-a-container-id.txt`) with `--env-file /tmp/palworld-u12/env -e UPDATE_ON_START=false -e CHECK_VERSION_UPDATE=true -e BACKUP_ENABLED=false` and the mounts/ports above.

### 1.0 boot, REST, healthcheck, RCON

- REST `GET http://127.0.0.1:18212/v1/api/info` with Basic auth returned HTTP 200 at `04:33:52Z`:
  ```json
  {"version": "v1.0.5.102999", "servername": "Palworld U12 Test", "description": "A Palworld dedicated server", "worldguid": "<redacted>"}
  ```
  Saved at `/tmp/palworld-u12/evidence/phase-a-rest-info.json`.
- Logs (`/tmp/palworld-u12/logs/phase-a-startup-docker-logs.clean.txt`): `Game version is v1.0.5.102999`, `REST API started on port 8212`, `Running Palworld dedicated server on :8211`, `rcon-cli available and ready`, `RCON client initialized successfully`, `RCON executed the command. Info` at 13:33:55 KST (04:33:55Z).
- Manual healthcheck at `04:34:09Z` (`/tmp/palworld-u12/evidence/phase-a-healthcheck.json`, exit 0):
  - `overall_status: healthy`
  - `server_process: healthy` (`Found 3 Palworld server process(es)`, 4.88 ms)
  - `system_resources: healthy` (1001.08 ms)
  - `rest_api: healthy` (`REST API responding normally`, 6.57 ms)
  - `rcon: healthy` (`RCON responding normally`, **21.79 ms**)
- Docker health during Phase A: `healthy`, `FailingStreak=0`.

### Hashes before detection (`04:34Z`, `/tmp/palworld-u12/evidence/hashes-phase-a-before-detection.txt`)

| File | SHA-256 | Size |
|---|---|---:|
| `steamapps/appmanifest_2394010.acf` | `6e216ce90c4319c5124b2fd7be98cd5b215d876c9f973fea230a03cfd7282e71` | — |
| `PalServer.sh` | `05aeb3fe80ebec203fe078215be1c9b089fea3949d7297df66126d8746cdbbdd` | — |
| `Pal/Binaries/Linux/PalServer-Linux-Shipping` | `8d5c5cb6277a46713df2ad329d7b6887068b39fa98fcf84b8a5dfa3a00caa666` | — |
| `Pal/Content/Paks/Pal-LinuxServer.pak` | `8cb60497f18b047897a3dd16445b0be4e654797eea655fe9fe0b65991dc33d6b` | — |
| `Pal/Saved/Config/LinuxServer/PalWorldSettings.ini` | `515fe825304f5052cb23e46929e513f4dab97aeae8c7d15e825a22fc3e7e7481` | 3398 |

Manifest before detection (`/tmp/palworld-u12/evidence/phase-a-manifest-before-detection.txt`): `appid 2394010`, `buildid 25247047`, `LastUpdated 1797301551` (2026-12-15T02:25:51Z), `SizeOnDisk 4932070576`, `StateFlags 4`.

### `CHECK_VERSION_UPDATE` detect-only loop (real public 1.1 detection)

The manager's update-check task has a 300 s initial delay and a 21600 s interval. Monitoring started at 13:34:14 KST (04:34:14Z); the first check ran at **13:39:14 KST (04:39:14Z)**, exactly 300 s later. Log evidence (`/tmp/palworld-u12/logs/phase-a-after-detection-docker-logs.clean.txt`, KST):

```text
[INFO] 2026-12-15T13:39:14 Periodic update check started
[INFO] 2026-12-15T13:39:45 Executing: FEXBash -c '/home/steam/steamcmd/steamcmd.sh +login anonymous +app_info_print 2394010 +quit'
[INFO] 2026-12-15T13:39:49 [SteamCMD][out] 				"buildid"		"27199143"
[INFO] 2026-12-15T13:39:49 [SteamCMD][out] 				"timeupdated"		"1797303653"
[INFO] 2026-12-15T13:39:49 SteamCMD commands completed successfully
[INFO] 2026-12-15T13:39:49 Palworld update detected
[2026-12-15 13:39:49] [LOG] REST accessed endpoint /v1/api/announce OK
[INFO] 2026-12-15T13:39:49 API call completed /announce
```

- `timeupdated 1797303653` = 2026-12-15T03:00:53Z; public buildid = `27199143` (Palworld 1.1 "Side by Side"), installed buildid = `25247047`.
- Source event key at `src/server_manager.py:916-919` is `update_available`; the log text is `Palworld update detected`. The announced message text is `"A new Palworld update is available. It will be applied on next server restart."` The Palworld game log records the REST announce success; the message body itself is not echoed in container logs. Discord notifications are disabled in this env, so the exercised path was the in-game REST announce.
- **Detect-only assertions:**
  - No `app_update`, `downloading, progress`, or `verifying update` lines in Phase A logs (0 occurrences after check start); only read-only `+app_info_print 2394010` ran.
  - Manifest after detection (`/tmp/palworld-u12/evidence/phase-a-manifest-after-detection.txt`) is byte-identical: buildid still `25247047`, `LastUpdated 1797301551`, `SizeOnDisk 4932070576`, `StateFlags 4`, sha256 `6e216ce9…d7282e71`.
  - All 5 hashes after detection (`/tmp/palworld-u12/evidence/hashes-phase-a-after-detection.txt`) are identical to the before-detection table above.
- Note: the SteamCMD warm-up during Phase A self-updated SteamCMD itself (`Downloading update... Update complete` ~42,739 KB) inside `/home/steam/steamcmd`; it did not touch the live Palworld install (`/tmp/palworld-u12/data` hashes/manifest unchanged).

### Phase A graceful stop

- `docker stop -t 60 palworld-u12c` requested `04:40:26Z`, returned **exit 0** at `04:41:00Z` (elapsed **34 s**; `/tmp/palworld-u12/evidence/phase-a-stop-timing.txt`).
- Container state after stop: `exited`, `Running=false`, `ExitCode=0`, `OOMKilled=false`, `FinishedAt=2026-12-15T04:41:00.196524635Z`.
- Shutdown log excerpt (`/tmp/palworld-u12/logs/phase-a-stop-docker-logs.clean.txt`, KST):
  ```text
  [WARN] Graceful shutdown initiated...
  [INFO] Forwarding SIGTERM to server manager (PID: 17)...
  [INFO] Waiting for server manager to finish graceful shutdown...
  Received SIGTERM; initiating graceful shutdown...
  Received shutdown signal...
  [2026-12-15 13:40:26] [LOG] REST accessed endpoint /v1/api/announce OK
  [2026-12-15 13:40:56] [LOG] REST accessed endpoint /v1/api/shutdown OK
  REST API stopped
  Shutdown handler: cleanup.
  [INFO] 2026-12-15T13:41:00 Server stopped successfully
  [INFO] Server exited with code: 0
  ```
- No `server_force_stop`, `SIGKILL`, or kill lines. The stop sequence used the announce → 30 s wait → REST `/v1/api/shutdown` path; Palworld's shutdown handler cleaned up and exited on its own. (`process_manager.stop_server()` does not call a separate `save_world` endpoint; the Palworld shutdown endpoint performs the save/exit.)

## 3. Phase B — `UPDATE_ON_START=true` applies Palworld 1.1

A new container `palworld-u12c` (ID `4468436b9195d8163c4a9df8aad75642ccf6df1a923855d3986773ccd2577924`) was started from the same data at **2026-12-15T04:41:07Z** with `--env-file /tmp/palworld-u12/env -e UPDATE_ON_START=true -e CHECK_VERSION_UPDATE=true -e BACKUP_ENABLED=false` and the same mounts/ports (`/tmp/palworld-u12/evidence/phase-b-container-id.txt`).

### Timeline (UTC; KST = UTC+9)

| Time (UTC) | Event |
|---|---|
| 04:41:07Z | Container started; `Server files exist, checking for updates via SteamCMD...`; SteamCMD warm-up started |
| 04:41:45Z | First `+app_update 2394010 validate` executed (`13:41:45 KST`) |
| 04:41:53Z | **First attempt failed:** `Error! App '2394010' state is 0x6 after update job.` |
| 04:41:55Z | `SteamCMD state 0x6 metadata recovery attempted`; old appmanifest moved to `.steamcmd-recovery` |
| 04:42:00Z | Recovery retry `+app_update 2394010 validate` started (`13:42:00 KST`) |
| 04:48:45Z | `Success! App '2394010' fully installed.` (retry took ~6m45s) |
| 04:48:47Z | `SteamCMD commands completed successfully`, `SteamCMD retry after metadata recovery`, `Server file download completed after recovery`; `Generating server settings...`; `Starting Palworld server...`; `Game version is v1.1.0.106683` |
| 04:49:17Z | `Palworld server started successfully!`, `Server operational. Monitoring in progress...` |
| 04:49:14Z–04:49:15Z | Docker health check reports `Overall Status: HEALTHY` (exit 0) |
| 04:54:17Z | Post-update `Periodic update check started`; sees public `27199143` |
| 04:54:26Z | `Server files are up to date` (no update announcement) |
| 04:54:37Z→04:55:11Z | Graceful `docker stop -t 60` exit 0 (34 s); `Server stopped successfully`, exit code 0 |
| 04:55:12Z | `docker rm palworld-u12c` exit 0; no test container remains |

### 0x6 failure and automatic recovery (exact logs)

`/tmp/palworld-u12/evidence/phase-b-0x6-excerpt.txt` and `/tmp/palworld-u12/logs/phase-b-docker-logs.clean.txt` (KST):

```text
[INFO] 2026-12-15T13:41:45 Executing: FEXBash -c '/home/steam/steamcmd/steamcmd.sh +force_install_dir /home/steam/palworld_server +login anonymous +app_update 2394010 validate +quit'
[INFO] 2026-12-15T13:41:47 [SteamCMD][out] [  0%] Checking for available updates...
[INFO] 2026-12-15T13:41:47 [SteamCMD][out] [----] Verifying installation...
[INFO] 2026-12-15T13:41:48 [SteamCMD][out] Connecting anonymously to Steam Public...OK
[INFO] 2026-12-15T13:41:51 [SteamCMD][out]  Update state (0x3) reconfiguring, progress: 0.00 (0 / 0)
[INFO] 2026-12-15T13:41:53 [SteamCMD][out]  Update state (0x0) unknown, progress: 0.00 (0 / 0)
[INFO] 2026-12-15T13:41:53 [SteamCMD][out] Error! App '2394010' state is 0x6 after update job.
[ERROR] 2026-12-15T13:41:55 SteamCMD commands failed
[INFO] 2026-12-15T13:41:55 SteamCMD state 0x6 metadata recovery attempted
[INFO] 2026-12-15T13:41:55 Running SteamCMD warm-up to trigger any pending self-update
[INFO] 2026-12-15T13:42:00 SteamCMD warm-up completed successfully
[INFO] 2026-12-15T13:42:00 Executing: FEXBash -c '/home/steam/steamcmd/steamcmd.sh +force_install_dir /home/steam/palworld_server +login anonymous +app_update 2394010 validate +quit'
```

Recovery artifacts: `/tmp/palworld-u12/data/.steamcmd-recovery/app-2394010-20261215T044155737654Z/steamapps/appmanifest_2394010.acf` holds the moved pre-update manifest (`buildid 25247047`, `StateFlags 6`, `LastUpdated 1797301551`, `SizeOnDisk 4932070576`). The retry then ran a full update download/verify (`Update state (0x61) downloading` → `Update state (0x81) verifying update` → `Success! App '2394010' fully installed.`) and completed at 04:48:45Z. The server was **not** forced onto a fallback 1.0 boot; `SteamCMD retry after metadata recovery` / `Server file download completed after recovery` was logged, and the server booted 1.1.

### Manifest and file hashes before/after 1.1

Manifest after update (`/tmp/palworld-u12/evidence/phase-b-manifest-after-update.acf`):
- `appid 2394010`, `buildid 27199143`, `LastUpdated 1797310123` (2026-12-15T04:48:43Z), `SizeOnDisk 4919534948`, `StateFlags 4`.
- sha256 `ed4d36f5699d1a31b18574fc78d6ae6f7551e92e79e42d631bad469d7126c403` (789 bytes).

Hash comparison (`/tmp/palworld-u12/evidence/hashes-phase-a-before-detection.txt` vs `/tmp/palworld-u12/evidence/hashes-phase-b-after-update.txt`):

| File | Before (1.0, buildid 25247047) | After (1.1, buildid 27199143) | Result |
|---|---|---|---|
| `steamapps/appmanifest_2394010.acf` | `6e216ce90c4319c5124b2fd7be98cd5b215d876c9f973fea230a03cfd7282e71` | `ed4d36f5699d1a31b18574fc78d6ae6f7551e92e79e42d631bad469d7126c403` | CHANGED (build 25247047 → 27199143) |
| `PalServer.sh` | `05aeb3fe80ebec203fe078215be1c9b089fea3949d7297df66126d8746cdbbdd` | `1b2f93568fac87b70873a10897b247fa84dcfff9b0fb656c7b4f053199db9099` | CHANGED |
| `Pal/Binaries/Linux/PalServer-Linux-Shipping` | `8d5c5cb6277a46713df2ad329d7b6887068b39fa98fcf84b8a5dfa3a00caa666` | `1edd65d584300e0b57005d2191e875d7cb6d9e6db387b37093b0d6556c3b94e0` | CHANGED (198,264,280 bytes) |
| `Pal/Content/Paks/Pal-LinuxServer.pak` | `8cb60497f18b047897a3dd16445b0be4e654797eea655fe9fe0b65991dc33d6b` | `9a44f6f8147553f353591ecd398ae712541e6e8e847fc80d33b17a5e576b0c3a` | CHANGED (4,556,022,688 bytes) |
| `Pal/Saved/Config/LinuxServer/PalWorldSettings.ini` | `515fe825304f5052cb23e46929e513f4dab97aeae8c7d15e825a22fc3e7e7481` | `515fe825304f5052cb23e46929e513f4dab97aeae8c7d15e825a22fc3e7e7481` | SAME content (regenerated, 3398 bytes) |

### 1.1 boot and REST API

- Logs (`/tmp/palworld-u12/logs/phase-b-docker-logs.clean.txt`):
  ```text
  [INFO] 2026-12-15T13:48:47 SteamCMD commands completed successfully
  [INFO] 2026-12-15T13:48:47 SteamCMD retry after metadata recovery
  [INFO] 2026-12-15T13:48:47 Server file download completed after recovery
  Generating server settings...
  [INFO] 2026-12-15T13:48:47 Parsed 82 default settings from: /home/steam/palworld_server/DefaultPalWorldSettings.ini
  [INFO] 2026-12-15T13:48:47 Auto settings generation successful: 82 defaults, 46 overrides, 37 new settings
  [INFO] 2026-12-15T13:48:47 Server settings file generated successfully
  Starting Palworld server...
  Game version is v1.1.0.106683
  REST API started on port 8212
  Running Palworld dedicated server on :8211
  [INFO] 2026-12-15T13:49:17 Server process is running and stable
  [INFO] 2026-12-15T13:49:17 REST API is ready
  Palworld server started successfully!
  Server operational. Monitoring in progress...
  ```
- REST `GET http://127.0.0.1:18212/v1/api/info` at 04:50Z returned HTTP 200 (`/tmp/palworld-u12/evidence/phase-b-rest-info.json`):
  ```json
  {"version": "v1.1.0.106683", "servername": "Palworld U12 Test", "description": "A Palworld dedicated server", "worldguid": "<redacted>"}
  ```

### 1.1 INI regeneration

- At 04:48:47Z the manager logged `Generating server settings...` and `Server settings file generated successfully` (82 defaults, 46 overrides, 37 new settings), then `Engine settings file generated successfully`.
- `/tmp/palworld-u12/data/Pal/Saved/Config/LinuxServer/PalWorldSettings.ini`: size 3398 bytes, mtime `1797310127` (2026-12-15T04:48:47Z), sha256 `515fe825304f5052cb23e46929e513f4dab97aeae8c7d15e825a22fc3e7e7481` (byte-identical to the pre-update baseline because the same env/generator values were used).
- Key checks (password value not printed):
  ```text
  ServerName="Palworld U12 Test"
  ServerPlayerMaxNum=8
  AdminPassword_present=True non_empty=True length=23 matches_env=True value=<redacted>
  ```

### 1.1 healthcheck (manual JSON + Docker HEALTHCHECK)

- `docker exec palworld-u12c /usr/local/bin/healthcheck --json` at 04:50:04Z (`/tmp/palworld-u12/evidence/phase-b-healthcheck.json`): exit code `0`, elapsed **1.255 s** (well within the Docker `HEALTHCHECK` timeout of 10 s):
  - `overall_status: healthy`
  - `server_process: healthy` (`Found 3 Palworld server process(es)`, 4.58 ms)
  - `system_resources: healthy` (1001.45 ms)
  - `rest_api: healthy` (`REST API responding normally`, 15.52 ms, HTTP 200, authenticated true)
  - `rcon: healthy` (`RCON responding normally`, **18.97 ms**, command `Info`)
- Docker health history (`/tmp/palworld-u12/evidence/phase-b-docker-health.json`):
  - 04:48:11Z: exit 1 `UNHEALTHY` (`No Palworld server processes found`) — during update/before boot
  - 04:48:43Z: exit 1 `UNHEALTHY` (`No Palworld server processes found`) — still before boot
  - 04:49:14Z: exit 0 `Overall Status: HEALTHY` (duration ~1.19 s)
  - 04:49:45Z, 04:50:16Z: exit 0 `Overall Status: HEALTHY`
  - Final state: `Health=healthy`, `FailingStreak=0` (the two pre-boot failures were below retries=3 and were followed by success).
- Healthcheck binary output is `CMD-SHELL /usr/local/bin/healthcheck || exit 1`; JSON was verified separately via `--json`.

### Direct RCON with `rcon-cli` 1.7.7

- Binary in running container: sha256 `252c1951aa37f2efaf23398110b00f2c1e49b613b4805e153a01dd0642f82e2b` (`/usr/local/bin/rcon-cli`).
- Note: the container environment exposes `ADMIN_PASSWORD` (not `RCON_PASSWORD`); `scripts/healthcheck.py` maps `ADMIN_PASSWORD` to `RCON_PASSWORD` for `rcon-cli`. The direct test derived `RCON_PASSWORD="$ADMIN_PASSWORD"` inside the container shell (secret never printed or placed in host argv), matching the healthcheck invocation. Evidence: `/tmp/palworld-u12/evidence/phase-b-rcon-direct.txt`.
- `Info`: **exit 0**, **65.4 ms**; stdout:
  ```text
  Weird. This response is for another request.
  Welcome to Pal Server[v1.1.0.106683] Palworld U12 Test
  ```
- `ShowPlayers`: **exit 0**, **60.7 ms**; stdout:
  ```text
  Weird. This response is for another request.
  name,playeruid,steamid
  ```
  (no players connected). The extra first line is a harmless `rcon-cli` 1.7.7 response-framing artifact; commands succeed quickly and return the expected payload.
- This confirms the U12a fix: `rcon-cli` 1.7.7 works against both Palworld 1.0.5 and 1.1.0 with sub-second responses, unlike the earlier 1.10.0 image.

### Post-update `CHECK_VERSION_UPDATE`

With `CHECK_VERSION_UPDATE=true` in Phase B, the first 300 s-delayed check ran at 13:54:17 KST (04:54:17Z), queried `+app_info_print 2394010`, saw public `buildid 27199143`, and logged at 13:54:26 KST (04:54:26Z):

```text
[INFO] 2026-12-15T13:54:17 Periodic update check started
[INFO] 2026-12-15T13:54:26 [SteamCMD][out] 				"buildid"		"27199143"
[INFO] 2026-12-15T13:54:26 Server files are up to date
```

No announce occurred because installed buildid equals public buildid.

## 4. Findings and anomalies

1. **First 1.1 `app_update` hit `state is 0x6`; automatic metadata recovery succeeded on retry.** At 13:41:53 KST the first `+app_update 2394010 validate` failed with `Error! App '2394010' state is 0x6 after update job.` after `Update state (0x3) reconfiguring` → `Update state (0x0) unknown`. The manager logged `SteamCMD state 0x6 metadata recovery attempted`, moved the old manifest into `/tmp/palworld-u12/data/.steamcmd-recovery/app-2394010-20261215T044155737654Z/steamapps/appmanifest_2394010.acf`, re-warmed SteamCMD, and retried once at 13:42:00 KST; the retry downloaded/verified and completed `Success! App '2394010' fully installed.` at 13:48:45 KST. Result: 1.1 applied and booted, with no fallback to 1.0. **Residual risk:** the literal "no `state is 0x6` failure" expectation was not met on the first attempt; this transition depends on the built-in one-retry recovery path (which worked here, costing an extra ~10 s before the successful retry).
2. **Docker health checks fail transiently while the update runs.** Because the update took longer than the 5-minute start-period, health checks at 04:48:11Z and 04:48:43Z reported `UNHEALTHY` (`No Palworld server processes found`) while SteamCMD was still finishing; they did not reach 3 consecutive failures, and the next check at 04:49:14Z reported `HEALTHY`. The container reached `healthy` ~8m07s after start, immediately after the 1.1 boot.
3. **SteamCMD self-update in Phase A.** The warm-up updated SteamCMD itself (`~42,739 KB`) under `/home/steam/steamcmd`; this did not modify the live Palworld install (manifest and all 5 hashes unchanged). The later `app_update` used the updated SteamCMD (version `1794537082`).
4. **INI regenerated but byte-identical.** The 1.1 settings generation wrote the INI at 04:48:47Z (mtime changed; logs show 82 defaults / 46 overrides / 37 new settings), but the resulting bytes/hash match the pre-update 1.0 file because the same env/generator inputs produced the same values. All required keys (`ServerName`, `ServerPlayerMaxNum=8`, `AdminPassword`) are present and correct.
5. **Direct `rcon-cli` requires `RCON_PASSWORD` env.** Running `rcon-cli` with no password env fails auth (expected); the healthcheck path sets `RCON_PASSWORD` from `ADMIN_PASSWORD`. Direct verification with that env succeeded in ~65 ms. No secrets were printed.
6. **Prior 1.10.0 RCON timeout findings are resolved.** The earlier partial run on image `582283e00074` (`rcon-cli` 1.10.0) saw 10 s RCON timeouts and healthcheck warning/Docker timeout. On this image (`rcon-cli` 1.7.7), 1.0.5 healthcheck is `healthy` with RCON 21.79 ms, and 1.1.0 healthcheck is `healthy` with RCON 18.97 ms and total runtime 1.255 s.

## 5. U12 acceptance V11

Plan V11 acceptance: observed 1.0 detect-only (install file hashes unchanged), then restart applies 1.1 with boot, INI, 0x6, and health recorded in `docs/verification-1.1.0.md`.

| V11 observation | Recorded result |
|---|---|
| 1.0 installed/running; detect-only notification only, install file hashes unchanged | **PASS** — §2: real public build `27199143` detected by `CHECK_VERSION_UPDATE`; `Palworld update detected` + REST announce; no `app_update`/download/verify; manifest buildid `25247047` and all 5 hashes unchanged |
| Restart applies 1.1 via `UPDATE_ON_START` | **PASS (with 0x6 recovery)** — §3: first attempt logged `state is 0x6`, automatic metadata recovery retried and succeeded; manifest buildid became `27199143` |
| 1.1 boot | **PASS** — `Game version is v1.1.0.106683`; REST `/v1/api/info` HTTP 200 `v1.1.0.106683` |
| 1.1 INI | **PASS** — regenerated at boot; `ServerName="Palworld U12 Test"`, `ServerPlayerMaxNum=8`, `AdminPassword` present/non-empty/matches env (hidden) |
| 0x6 status recorded | **RECORDED** — first attempt failed with `state is 0x6`; automatic recovery retry succeeded. Literal "no 0x6" expectation not met, but full behavior and recovery are documented |
| 1.1 health | **PASS** — manual healthcheck JSON exit 0 in 1.255 s, overall `healthy`, all 4 checks healthy (RCON 18.97 ms); Docker health `healthy`; direct `rcon-cli` 1.7.7 `Info`/`ShowPlayers` exit 0 in 65.4/60.7 ms |

**Conclusion:** V11 acceptance as worded in the Plan (all listed observations recorded in `docs/verification-1.1.0.md`) is **satisfied**, including the truthful record of the initial `state is 0x6` failure and its successful automatic recovery. If the prompt's "no `state is 0x6` failure" is treated as a hard zero-tolerance gate rather than an observation to record, that specific sub-expectation is **not** met on the first attempt; the product recovered automatically and completed the 1.1 apply.

## 6. Cleanup and evidence locations

- Phase B `docker stop -t 60 palworld-u12c`: requested 04:54:37Z, exit 0 at 04:55:11Z (34 s); `Server stopped successfully`, `Server exited with code: 0`; state `exited`, `ExitCode=0`, `OOMKilled=false` (`/tmp/palworld-u12/evidence/phase-b-stop-timing.txt`, `phase-b-container-state.txt`, `logs/phase-b-final-docker-logs.clean.txt`).
- `docker rm palworld-u12c`: exit 0; `docker ps -a --filter name=palworld-u12c` shows 0 containers remaining. Image `palworld-server:1.1.10` (`sha256:c8314798…527613`) kept.
- No git add/commit/push/reset/stash/clean was run; only `docs/verification-1.1.0.md` (and the `docs/` directory) was created in the repo. `.sense/**`, source, config, Dockerfile, README untouched.
- Evidence kept under `/tmp/palworld-u12/`:
  - `build-1.1.log`, `env` (0600, secrets not printed)
  - `logs/phase-a-startup-docker-logs.clean.txt`, `logs/phase-a-after-detection-docker-logs.clean.txt`, `logs/phase-a-stop-docker-logs.clean.txt`, `logs/phase-b-docker-logs.clean.txt`, `logs/phase-b-final-docker-logs.clean.txt`, `logs/phase-b-0x6-logs.clean.txt`
  - `evidence/phase-a-container-id.txt`, `phase-a-rest-info.json`, `phase-a-healthcheck.json`, `hashes-phase-a-before-detection.txt`, `hashes-phase-a-after-detection.txt`, `phase-a-manifest-before-detection.txt`, `phase-a-manifest-after-detection.txt`, `phase-a-stop-timing.txt`, `phase-a-container-state.txt`
  - `evidence/phase-b-container-id.txt`, `phase-b-0x6-excerpt.txt`, `phase-b-success-excerpt.txt`, `phase-b-manifest-after-update.acf`, `hashes-phase-b-after-update.txt`, `phase-b-rest-info.json`, `phase-b-healthcheck.json`, `phase-b-docker-health.json`, `phase-b-container-config.txt`, `phase-b-rcon-direct.txt`, `phase-b-image-inspect.txt`, `phase-b-stop-timing.txt`, `phase-b-container-state.txt`, `phase-b-docker-stop.out`, `phase-b-docker-rm.out`
  - `evidence/image-inspect-1.1.10.txt`, `rcon-cli-1.7.7-image.txt`, `phase-a-*`, `phase-b-*`
  - `data/.steamcmd-recovery/app-2394010-20261215T044155737654Z/steamapps/appmanifest_2394010.acf` (preserved moved 1.0 manifest, buildid 25247047)

## 7. Preserved earlier partial-run baseline evidence (commit `71b6052`, image `582283e00074`)

The earlier U12 run created the preserved Palworld 1.0 install and baseline evidence before 1.1 was published. It is retained here for provenance; its RCON/health findings (with `rcon-cli` 1.10.0) are superseded by §2–§4 above.

- **1.0 install (earlier run):** image `sha256:582283e00074…` built from `71b6052`; SteamCMD `+app_update 2394010 validate` installed buildid `25247047` in ~7m23s (02:18:28Z → 02:25:51Z), game version `v1.0.5.102999`, download size 4,932,070,576 bytes; REST `/v1/api/info` HTTP 200 `v1.0.5.102999`. Initial appmanifest: `appid 2394010`, `buildid 25247047`, `SizeOnDisk 4932070576`, `LastUpdated 1797301551` (2026-12-15T02:25:51Z), `StateFlags 4`.
- **Initial 1.0 baseline hashes (earlier run):** manifest `d4f77aef80783cbc83072a81c0e29ed43ae45589e957a383cab4e55ecf47c50c`; `PalServer.sh` `05aeb3fe80ebec203fe078215be1c9b089fea3949d7297df66126d8746cdbbdd`; `Pal/Binaries/Linux/PalServer-Linux-Shipping` `8d5c5cb6277a46713df2ad329d7b6887068b39fa98fcf84b8a5dfa3a00caa666`; `Pal/Content/Paks/Pal-LinuxServer.pak` `8cb60497f18b047897a3dd16445b0be4e654797eea655fe9fe0b65991dc33d6b`; initial `PalWorldSettings.ini` `017a180363af3f3a6b32febe43bec905f3f0020d366cac6bf9673c6292f2685c` (3400 bytes). After the earlier restart, INI was regenerated to `515fe825304f5052cb23e46929e513f4dab97aeae8c7d15e825a22fc3e7e7481` (3398 bytes) and manifest to `6e216ce90c4319c5124b2fd7be98cd5b215d876c9f973fea230a03cfd7282e71` — the exact 1.0 state that Phase A started from in this run.
- **Earlier detect-only fixture:** with public build still `25247047`, a temporary lowered fixture (`25247046`) in the isolated appmanifest produced `Periodic update check started` (11:31:23 KST), `Palworld update detected` (11:31:33 KST), REST `/v1/api/announce OK`, zero `app_update`/download/verify, and unchanged hashes; original manifest was restored (`d4f77aef…`). This confirmed the same detect-only behavior before the real 1.1 publication; the current run replaces the fixture with natural detection of public build `27199143`.
- **Earlier `UPDATE_ON_START` restart on current build:** restart at 02:37:45Z ran SteamCMD validate, completed with `Success! App '2394010' fully installed.` at 02:38:06Z, `state is 0x6` occurrences = 0, server booted `v1.0.5.102999`, INI/REST checked. (This was an up-to-date validate on the same build, not a cross-version update.)
- **Earlier findings (historical, superseded):** with `rcon-cli` 1.10.0 against Palworld `v1.0.5.102999`, RCON commands timed out at 10 s; manual `healthcheck --json` exited 0 with overall `warning` in 11.19 s and Docker `HEALTHCHECK` killed it at its 10 s timeout. Those findings motivated U12a (`rcon-cli` 1.7.7 pin); on the final image both 1.0.5 and 1.1.0 healthchecks are `healthy` with fast RCON as documented in §2–§4.
