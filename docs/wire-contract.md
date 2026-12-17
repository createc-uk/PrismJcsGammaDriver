# Standard Prism topic contract

One configurable prefix per probe (ADS defaults `jcs.import_drum`, `jcs.llw_drum`, `jcs.hdri_drum`, `jcs.fuel_drum`).
No custom message types, input topics or trigger commands.

| Suffix | Prism type | Meaning |
|---|---|---|
| Dose | StringValue | Calibrated instantaneous decimal dose rate (µSv/h) |
| AverageDose | StringValue | Mean of up to ten valid calibrated readings (µSv/h) |
| Healthy | BoolValue | True only when fresh and all hardware health flags are OK |
| OverloadOK | BoolValue | Fresh overload health bit is 1 (no overload) |
| LifetimeCountsOK | BoolValue | Fresh lifetime counts health bit is 1 |
| HTOK | BoolValue | Fresh HT health bit is 1 (no HT fault) |
| CountsOK | BoolValue | Fresh counts health bit is 1 (no no-counts fault) |
| Alarm | BoolValue | Threshold alarm; last known during data loss; absent until first valid reading |
| Status | StringValue | WAITING, OK, WARNING, STALE, ERROR |
| Raw | StringValue | Optional ASCII input frame, including rejected frames |

The wire encoding is the existing Prism JSON codec, for example
`{"dataType":"StringValue","value":"1.3"}` or
`{"dataType":"BoolValue","value":true}`.

No dose or average is published for an invalid or stale frame. Status/health
and known alarm values are published on state changes and periodic heartbeats.
All four individual health flags preserve the manufacturer's bit order (1 = OK,
0 = fault). Each topic is true only for a fresh, validated OK bit; false also
includes unknown/unavailable health on startup, invalid input or staleness.
Use Status and receipt freshness to distinguish fault from unavailable. An inactive last-known alarm
is not a confirmation of current safety. Consumers must check freshness and
Status; lack of messages does not imply zero dose or no alarm. The driver
does not perform safety control.

Fields are independently published; there is no atomic snapshot, source
timestamp, sequence number or delivery guarantee in this simplified wire
interface. The driver retains the internal PLC counter/CRC/serial validation,
alarm hysteresis and independent probe state. The dashboard uses local receipt
age. It displays the configured expected serial rather than a transmitted
serial, and displays all four individual hardware health flags.

Version 2 removes the old bespoke binary messages. Use the default
`json_string_receiver` / `json_bool_receiver` tools with the desired subject.
