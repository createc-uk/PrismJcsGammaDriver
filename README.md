# PrismJcsGammaDriver

Prism driver for the **John Caunt Scientific RMS30-102ASx ASCII gamma probe**.
Reads continuously from RS485/USB serial, a TCP serial bridge, or a Beckhoff PLC
over ADS. A shared ADS connection supports up to four independently configured probes.

Measurements and status use **binary protobuf through native Prism binary endpoints**.
There are no Boolean or String measurement/control topics. The probe streams at
approximately 1 Hz, so no trigger or acquisition command is needed.

Forked from [Aliyu Bala's JCS probe driver](https://github.com/aliyu-createc/jcs_gamma_probe_driver)
at `adaf64a7de2a6f3da63e960df781da0be9e553a4`. The device protocol, ADS seqlock,
calibration, threshold hysteresis and four-probe dashboard are retained.

## Message interface

Each configured `topic_prefix` has these outputs:

| Default topic, probe 1 | Protobuf type | Published when |
|---|---|---|
| `jcs.probe_1.Reading` | `createc.jcs_gamma.v1.DoseReading` | Each fresh, accepted frame |
| `jcs.probe_1.Status` | `createc.jcs_gamma.v1.ProbeStatus` | State changes, each reading and periodic heartbeat |
| `jcs.probe_1.Raw` | `createc.jcs_gamma.v1.RawFrame` | Each received complete frame, only with `--publish-raw` |

The other default prefixes are `jcs.probe_2`, `jcs.probe_3` and `jcs.probe_4`.
All names are configurable in YAML. The driver has no input topics.

`DoseReading` contains the raw and calibrated dose rate, ten-valid-sample average,
sample count, threshold and hysteresis, four typed health flags, alarm enum,
serial number, sequence, process instance UUID and receipt timestamp. Dose values
are `double`, in **µSv/h**. Sequence and Unix nanosecond timestamps are integers.
The serial number remains text to preserve leading zeroes.

`ProbeStatus` uses `WAITING`, `OK`, `WARNING`, `STALE` and `ERROR` states.
Health is `UNKNOWN`, `OK` or `FAULT`; alarm is `UNKNOWN`, `INACTIVE` or `ACTIVE`.
Startup is unknown. Loss of valid data preserves the last alarm and changes health
to unknown. A fresh status heartbeat never refreshes the last measurement time.
Status `detail` is a human-readable explanation, not a control value.

See [the schema](proto/gamma_probe.proto) and
[wire contract](docs/wire-contract.md). There is no image or spectrum payload.

## Dependencies and build

Requires Python 3.10 or newer. Native Prism is pinned from `develop` as a Git submodule at
`0d4396899e7fe63323c13bedfeae4d3377af6542` (`prism-messaging` 1.3.2).
Access to Createc's private Prism and NatsMessaging repositories is required to
build it. Only their pinned Git references are stored in this repository.

Runtime dependencies are Prism, protobuf and PyYAML. Serial mode adds pyserial;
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

The four-probe config retains these installation settings:

| Probe | Name | Expected serial | ADS message / counter suffix |
|---|---|---|---|
| `probe_1` | Import Drum Probe | `0157` | `GVL_DoseProbes.sRawMessageA` / `nRxSequenceA` |
| `probe_2` | LLW Drum Probe | `0158` | `GVL_DoseProbes.sRawMessageB` / `nRxSequenceB` |
| `probe_3` | HDRI Drum Probe | `0155` | `GVL_DoseProbes.sRawMessageC` / `nRxSequenceC` |
| `probe_4` | Fuel Drum Probe | `0156` | `GVL_DoseProbes.sRawMessageD` / `nRxSequenceD` |

The PLC endpoint is `172.31.1.100`, AMS ID `5.176.89.72.1.1`, runtime ADS port
`851`. The configured client ID is `172.31.1.89.1.1`; change it and the PLC return
route when running on another host. [ADS interface details](docs/protocol-and-ads.md).

On Linux, the supplied Compose file uses host networking for the existing ADS
return route and an existing NATS broker:

```bash
docker compose up --build driver dashboard
```

`./probe.sh start`, `./probe.sh rebuild` and `./plot.sh` are shortcuts for the same
Compose services. Config is mounted read-only; restart the services after edits.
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
average, threshold, alarm and four health flags. Missing data is not zero.
Stale samples retain their original timestamp and create gaps in the plot.

HTTP binds to loopback by default. `--host` can change the bind address. Its
`/api/data` JSON is only a local presentation interface; all inter-process probe
messages use the protobuf contract over Prism. The page has no external assets.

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

The timestamp is the host's receipt time; the probe protocol does not provide an
acquisition timestamp. Synchronise clocks between publishing and viewing hosts.
Core NATS has no retained-message/durable-delivery guarantee. Status repeats, and
the continuously streaming probe supplies new readings. Native transport may
buffer during reconnect, so consumers must use receipt timestamps, instance IDs
and sequences to detect delayed or repeated delivery.

## Tests

The public CI tests the protocol, independent probe state, serial/TCP framing,
ADS seqlocks, configuration, protobuf contract and dashboard without needing
private Prism source. For this subset, install the listed public test dependencies:

```bash
python -m pip install 'protobuf>=4.25.3,<5' 'PyYAML>=6,<7' pyserial==3.5 grpcio-tools==1.62.3
PYTHONPATH=src python -m unittest discover -s tests -v
./scripts/generate_proto.sh
git diff --exit-code -- src/prism_jcs_gamma/proto/gamma_probe_pb2.py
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
