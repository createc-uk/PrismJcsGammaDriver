# PrismJcsGammaDriver

Prism driver for the **John Caunt Scientific RMS30-102ASx ASCII gamma probe**.
Reads continuously from RS485/USB serial, a TCP serial bridge, or a Beckhoff PLC
over ADS. A shared ADS connection supports up to four independently configured probes.

Measurements and status use standard Prism **StringValue** and **BoolValue**
JSON messages. The probe streams continuously at approximately 1 Hz; there
are no input topics or acquisition commands.

Forked from [Aliyu Bala's JCS probe driver](https://github.com/aliyu-createc/jcs_gamma_probe_driver)
including upstream devel commit `53a7bcc`. The device protocol, ADS seqlock,
calibration, threshold hysteresis and four-probe dashboard are retained.

## Message interface

Each probe publishes the following NATS subjects under its configured `topic_prefix`.
The table uses the first ADS probe's prefix, `jcs.import_drum`. The other ADS
prefixes in `config/probes.yaml` are `jcs.llw_drum`, `jcs.hdri_drum` and
`jcs.fuel_drum`. The serial and TCP examples use `jcs.probe_1`.

| Topic | Serialization | Description |
|---|---|---|
| `jcs.import_drum.Dose` | Prism JSON `StringValue` | Latest calibrated dose rate as a decimal string in µSv/h. |
| `jcs.import_drum.AverageDose` | Prism JSON `StringValue` | Mean of up to ten valid calibrated readings, as a decimal string in µSv/h. |
| `jcs.import_drum.Healthy` | Prism JSON `BoolValue` | True when the reading is fresh and all four hardware health bits are OK. |
| `jcs.import_drum.OverloadOK` | Prism JSON `BoolValue` | True when fresh and the probe reports no overload. |
| `jcs.import_drum.LifetimeCountsOK` | Prism JSON `BoolValue` | True when fresh and the lifetime counts bit reports OK. |
| `jcs.import_drum.HTOK` | Prism JSON `BoolValue` | True when fresh and the probe reports no HT fault. |
| `jcs.import_drum.CountsOK` | Prism JSON `BoolValue` | True when fresh and the probe reports that counts are present. |
| `jcs.import_drum.Alarm` | Prism JSON `BoolValue` | Dose-threshold alarm with hysteresis. |
| `jcs.import_drum.Status` | Prism JSON `StringValue` | `WAITING`, `OK`, `WARNING`, `STALE` or `ERROR`. |
| `jcs.import_drum.Raw` | Prism JSON `StringValue` | ASCII input frame, including rejected frames. Enable with the driver's `--publish-raw` flag. |

Example wire payloads are `{"dataType":"StringValue","value":"1.3"}` and
`{"dataType":"BoolValue","value":true}`.

Dose and average are published only for fresh, validated frames. An individual
OK flag is false if its bit reports a fault or current health is unavailable.
Alarm starts publishing after the first valid reading and retains its last
known value during data loss. Status, health and a known alarm repeat
periodically. Use Status and message receipt age to treat missing or stale
values as unknown.

Version 2 replaces the bespoke binary Reading/Status/Raw schema; no custom
protobuf types or decoder are required. See [wire contract](docs/wire-contract.md).

### Receive and send with Docker

Use the standalone Prism image tagged `prism`, which includes
`/app/bin/prism_app`. The driver and dashboard image ships the Prism Python
binding. If you need to build the CLI image, initialize the submodules in
[Docker](#docker) and run this from the driver project root:

```bash
docker build -t prism --build-arg PSM_MESSAGING_BACKENDS=nats --build-arg PSM_BUILD_TESTS=OFF --build-arg PSM_BUILD_TARGETS=prism_app external/prism
```

Run one receiver per topic. Replace `jcs.import_drum` with your probe's
`topic_prefix`. The commands use Linux host networking and the default NATS
broker at `localhost:4222`. For a different broker, add `--server` and `--port`
with the host and port from the driver's effective NATS URL.

```bash
docker run --rm --network host prism /app/bin/prism_app receive --type StringValue --name jcs.import_drum.Dose --display line
docker run --rm --network host prism /app/bin/prism_app receive --type StringValue --name jcs.import_drum.AverageDose --display line
docker run --rm --network host prism /app/bin/prism_app receive --type BoolValue --name jcs.import_drum.Healthy --display line
docker run --rm --network host prism /app/bin/prism_app receive --type BoolValue --name jcs.import_drum.OverloadOK --display line
docker run --rm --network host prism /app/bin/prism_app receive --type BoolValue --name jcs.import_drum.LifetimeCountsOK --display line
docker run --rm --network host prism /app/bin/prism_app receive --type BoolValue --name jcs.import_drum.HTOK --display line
docker run --rm --network host prism /app/bin/prism_app receive --type BoolValue --name jcs.import_drum.CountsOK --display line
docker run --rm --network host prism /app/bin/prism_app receive --type BoolValue --name jcs.import_drum.Alarm --display line
docker run --rm --network host prism /app/bin/prism_app receive --type StringValue --name jcs.import_drum.Status --display line
docker run --rm --network host prism /app/bin/prism_app receive --type StringValue --name jcs.import_drum.Raw --display line
```

The driver has no input subjects. To test a consumer, subscribe with the
`jcs.test` prefix and send a sample of either type:

```bash
docker run --rm --network host prism /app/bin/prism_app send --type StringValue --name jcs.test.Dose --value 1.3 --display line
docker run --rm --network host prism /app/bin/prism_app send --type BoolValue --name jcs.test.Healthy --value true --display line
```

## Dependencies and build

Requires Python 3.10 or newer. Native Prism is pinned from `develop` as a Git submodule at
`0d4396899e7fe63323c13bedfeae4d3377af6542` (`prism-messaging` 1.3.2).
Access to Createc's private Prism and NatsMessaging repositories is required to
build it. Only their pinned Git references are stored in this repository.

Runtime dependencies are Prism and PyYAML. Serial mode adds pyserial;
ADS mode adds pyads. The Docker image includes both transport extras. The native
Prism Python extension currently requires OpenCV libraries even though this driver
does not handle images. NATS is the only enabled Prism transport.

### Native Linux

```bash
git clone https://github.com/createc-uk/PrismJcsGammaDriver.git
cd PrismJcsGammaDriver
sudo apt-get install build-essential gcc-11 g++-11 cmake git ninja-build pkg-config \
  python3-dev python3-venv libopencv-dev libsodium-dev libssl-dev
python3 -m venv .venv
source .venv/bin/activate
./scripts/install_prism.sh
python -m pip install '.[serial,ads]'
```

The installation script initializes only Prism's NATS and HTTP dependency
submodules. It builds the native Python extension from the recorded revision.
It does not download an unrelated package named `prism` from PyPI.
This revision uses GCC 11: GCC 12 exposes a missing `<algorithm>` include in
Prism's metrics collector. Both the native script and Docker select GCC 11 and
leave the `develop` source unchanged. `PRISM_C_COMPILER` and
`PRISM_CXX_COMPILER` can override the native script's compiler selection.

### Docker

Initialize the private dependencies on the host using your existing Git access:

```bash
git submodule update --init external/prism
git -C external/prism submodule update --init deps/NatsWrapper deps/cpp-httplib
docker build -t createc/prism-jcs-gamma-driver:local .
```

The image uses Python 3.11 on Debian Bookworm. The build stage compiles native
Prism; the runtime stage contains the installed driver and required shared
libraries. Git metadata and credentials are excluded from the build context.

## Configure and run

Start an existing NATS broker, or run `nats-server` locally. The default is
`nats://127.0.0.1:4222`. Set `NATS_URL`, pass `--nats-url`, or change `bus.url`.
Use a host/port URL without embedded credentials. For authenticated deployments,
use native Prism's authentication options/configuration (for example a credentials
file through `--prism-arg=--credentials-file=/path/to/client.creds`).

Three example configurations are provided:

| File | Input |
|---|---|
| `config/serial.yaml` | One serial probe, `/dev/ttyUSB0`, 9600 baud |
| `config/tcp.yaml` | One raw TCP probe stream, localhost port 3241 |
| `config/probes.yaml` | Existing four-probe PLC mapping, one shared ADS connection |

Validate without connecting to any hardware or broker:

```bash
prism-jcs-gamma --config config/probes.yaml --check-config
```

Run the selected input:

```bash
prism-jcs-gamma --config config/serial.yaml
prism-jcs-gamma --config config/tcp.yaml
prism-jcs-gamma --config config/probes.yaml
```

Run **one** of these commands for the intended connection. Do not run two ADS
processes with the same client AMS Net ID. Set `expected_serial` to a quoted
four-digit serial to detect incorrect probe-to-channel mappings.

The example four-probe config matches the AutoSAS PLC tested on 17 December 2026. PLC symbol groups may differ per installation; override both symbols per probe in the deployment YAML.

| Probe | Name | Expected serial | ADS message / counter suffix |
|---|---|---|---|
| `probe_1` | Import Drum Probe | `0157` | `GVL_DoseProbeA.sRawMessageA` / `nRxSequenceA` |
| `probe_2` | LLW Drum Probe | `0158` | `GVL_DoseProbeB.sRawMessageB` / `nRxSequenceB` |
| `probe_3` | HDRI Drum Probe | `0155` | `GVL_DoseProbeC.sRawMessageC` / `nRxSequenceC` |
| `probe_4` | Fuel Drum Probe | `0156` | `GVL_DoseProbeD.sRawMessageD` / `nRxSequenceD` |

The PLC endpoint is `172.31.1.100`, AMS ID `5.176.89.72.1.1`, runtime ADS port
`851`. The configured client ID is `172.31.1.89.1.1`; change it and the PLC return
route when running on another host. [ADS interface details](docs/protocol-and-ads.md).

### Quick start with Docker Compose (Linux)

With Docker Compose v2 and Git access to the private dependencies:

```bash
git clone https://github.com/createc-uk/PrismJcsGammaDriver.git
cd PrismJcsGammaDriver
git submodule update --init external/prism
git -C external/prism submodule update --init deps/NatsWrapper deps/cpp-httplib
cp config/probes.yaml probes.local.yaml
nano probes.local.yaml
```

Set the local AMS Net ID to this PC's registered identity, and check the PLC
return route and source IP. Do not reuse the example ID on another active host.
The local config is ignored by Git and mounted read-only in both services.
Start your existing NATS broker separately. The default bus URL is localhost
port 4222; edit the YAML or set `NATS_URL` if it is elsewhere.

```bash
docker compose up -d --build
```

This builds a single driver image and starts the driver and dashboard using
Linux host networking. Open **http://localhost:8081** on the Docker host.
Starting the driver also starts the dashboard. The WebUI is available even
while NATS is offline, shows "Waiting for NATS" and retries the broker without
closing the HTTP server. The dashboard subscribes to Prism only; there is one
ADS client. No NATS service is created. The UI is loopback-only by default.
Docker Desktop requires supported and enabled host networking; the default
deployment is tested on Linux.

```bash
docker compose ps
docker compose logs -f driver dashboard
docker compose down
```

Optional Compose settings (shell environment or a local `.env` file):

| Variable | Default |
|---|---|
| `JCS_CONFIG` | `./probes.local.yaml` (must exist) |
| `NATS_URL` | empty; use `bus.url` in the YAML |
| `JCS_DASHBOARD_PORT` | `8081` (loopback only) |

After editing the YAML, use `docker compose restart driver dashboard`.
For a changed environment variable use `docker compose up -d` to recreate the
containers. Do not run alongside another driver with the same ADS identity
or another publisher on the same probe topics. `./probe.sh start`,
`./probe.sh rebuild` and `./plot.sh` remain shortcuts for individual services.

For direct serial in Docker, pass the device explicitly:

```bash
docker run --rm --network host --device /dev/ttyUSB0 \
  -v "$PWD/config:/app/config:ro" createc/prism-jcs-gamma-driver:local \
  --config /app/config/serial.yaml
```

The Windows serial bridge remains available:

```powershell
python serial_bridge.py --port COM6 --bind 0.0.0.0 --tcp-port 3241
```

Set `tcp_host: host.docker.internal` when a Docker Desktop container reads that
Windows bridge. The bridge forwards probe bytes to its client; it accepts no
probe commands. Native Windows execution requires a compatible native Prism
Python build. ADS installation/routing on Windows differs from Linux.

## Browser dashboard

```bash
prism-jcs-gamma-dashboard --config config/probes.yaml --port 8080
```

Open **http://127.0.0.1:8080**. The dashboard subscribes to Prism; it never opens
a second probe/ADS connection. It shows up to four panels with dose, the driver's
average, configured threshold, alarm and the four individual health flags. Missing data is not zero.
The viewer ages measurements by local receipt time and marks non-fresh status as stale.

HTTP binds to loopback by default. `--host` can change the bind address. Its
`/api/data` JSON is only a local presentation interface; all inter-process probe
messages use standard Prism types. The page has no external assets.

## Behaviour and configuration

- Calibration is applied before averaging and alarm evaluation.
- The average contains at most the latest ten valid readings, and resets on
  reconnect or a stale interval. It is not a fixed-duration time average.
- Alarm asserts at `dose >= dose_threshold_usvh`, and clears only below
  `threshold - alarm_hysteresis_usvh`. It uses instantaneous calibrated dose.
- A health fault is published with its reading and produces `WARNING`.
- Invalid frames never update dose, sequence or freshness, and cannot clear an alarm.
- CRC verification defaults to enabled. `verify_crc: false` disables checksum
  comparison only; frame layout, health digits and numeric validation still apply.
- `stale_timeout` defaults to 5 seconds, `status_interval` to 1 second and
  `retry_interval` to 5 seconds. Timers use a monotonic clock.
- Serial/TCP read timeouts default to 0.2 seconds. ADS timeout is per request;
  status publication runs independently of the blocking reader.
- ADS initial/reconnect baselines discard retained PLC values, accept only stable
  even sequences, and allow sequence wrap. Each probe has independent state.
- Config rejects unknown keys, duplicate YAML keys, invalid mode-specific fields,
  duplicate topic prefixes/symbols, invalid numbers and malformed AMS IDs.
- Native Prism options can be passed explicitly with repeated
  `--prism-arg=...`; topic names come from this driver's YAML.

Core NATS has no retained-message/durable-delivery guarantee. The primitive
topics have no shared timestamp or sequence; use local arrival age and Status
to detect missing or stale data. Individual fields are not an atomic snapshot.

## Tests

The public CI tests the protocol, independent probe state, serial/TCP framing,
ADS seqlocks, configuration, primitive topic contract and dashboard without needing
private Prism source. For this subset, install the listed public test dependencies:

```bash
python -m pip install 'PyYAML>=6,<7' pyserial==3.5
PYTHONPATH=src python -m unittest discover -s tests -v
```

With native Prism installed and `nats-server` available, enable the real transport
integration tests:

```bash
JCS_TEST_NATS_SERVER="$(command -v nats-server)" PYTHONPATH=src \
  python -m unittest discover -s tests -p test_prism_integration.py -v
```

These start an isolated broker and simulated TCP probe; they do not contact the
configured PLC. Physical serial and live PLC acceptance testing remain deployment
checks. The full native/container workflow can be run manually in GitHub with a
read-only `PRISM_READ_TOKEN` secret that can read Prism and NatsMessaging.
