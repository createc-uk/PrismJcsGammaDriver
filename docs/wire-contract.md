# Binary probe interface

Schema: [`proto/gamma_probe.proto`](../proto/gamma_probe.proto), package
`createc.jcs_gamma.v1`. Generated Python classes are checked in under
`prism_jcs_gamma.proto.gamma_probe_pb2` and require protobuf 4.25.3 or newer.
Regenerate with `scripts/generate_proto.sh` using the pinned dev compiler.

## Framing and consumers

The payload passed to Prism is `message.SerializeToString()`. Prism's native
binary endpoint adds its NATS binary framing. A raw NATS subscription must
implement Prism's framing/reassembly before decoding protobuf. The native Prism
receiver and Prism's browser binary receiver provide that reassembly.

```python
from prism_jcs_gamma.bus import PrismBus
from prism_jcs_gamma.proto.gamma_probe_pb2 import DoseReading

with PrismBus("nats://127.0.0.1:4222", "DoseConsumer") as bus:
    def received(payload):
        sample = DoseReading.FromString(payload)
        if sample.schema_version != 1:
            raise ValueError("Unsupported schema")
        print(sample.probe_id, sample.dose_rate_usvh, sample.alarm)
    receiver = bus.subscribe("jcs.probe_1.Reading", received)
    input("Listening; press Enter to stop\n")
```

For processing rather than inspection, also validate probe ID, enum values,
finite nonnegative doses, positive timestamp and sequence, and freshness. The
dashboard demonstrates these checks. A valid reading always carries known
health and alarm states. A status can contain unknown values during startup
or data loss.

## Ordering and freshness

Every process run creates a 16-byte UUID in `instance_id`. `sequence` increments
only on accepted frames and resets on a new process. Reject duplicate or older
sequences within an instance; permit the reset only when switching to a new
instance. Timestamps are Unix nanoseconds at host receipt.

`ProbeStatus.last_sample_timestamp_ns` and `last_sequence` refer to the last
accepted sample. The status message's own `timestamp_ns` is its publication
time. Do not use heartbeat arrival as evidence of a fresh dose. A status arriving
before any reading may describe healthy source activity, but the consumer still
has no measurement value.

An alarm of `ACTIVE` can coexist with `STALE` or `ERROR`; it is the last known
alarm, not a new dose. Health changes to `UNKNOWN` on data loss. `ALARM_UNKNOWN`
is distinct from `ALARM_INACTIVE`.

Core NATS delivery is live and best effort. A synchronous flush detects some
delivery failures but does not confirm subscriber processing. Native reconnect
buffering may deliver delayed frames; they keep their original receipt timestamp.
The driver does not implement a separate replay queue or request/reply service.

## Compatibility

This is a new domain schema, not Prism's generic `DoubleValue` or GeGi spectrum
type. Consumers must generate this schema or use the included generated Python
module. All fields use stable protobuf field numbers; extend with new numbers.
Never reuse a removed field number or change its meaning. Increment the contract
version/package for incompatible semantics. No Boolean/String scalar topics or
JSON measurement payloads are emitted.

Names/IDs, serial numbers and diagnostic detail are the only textual fields.
Raw frames are `bytes`, disabled by default. No images are involved.
