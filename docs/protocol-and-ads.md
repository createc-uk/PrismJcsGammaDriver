# Probe protocol and ADS interface

## RMS30-102ASx frame

The probe streams ASCII at approximately 1 Hz:

```text
$06,SSSS,HHHH,DDDDDDDDD.D*CCCC\r
```

| Field | Meaning |
|---|---|
| `06` | Send-data command |
| `SSSS` | Four-digit probe serial |
| `HHHH` | Overload, lifetime counts, HT fault, no counts; `1` = OK, `0` = fault |
| Dose | Nonnegative decimal dose rate, µSv/h |
| `CCCC` | Four hexadecimal CRC digits |

CRC uses polynomial `0x1021`, initial value `0x1D0F`, no reflected processing,
and no final XOR. Include every ASCII byte from `$` through `*`, inclusive.
Exclude the checksum and CR/LF. The manufacturer example retained from the
original driver is `$06,0133,1111,000000000.0*96CE`.

The input stream accepts CR, LF and CRLF terminators and fragmented/coalesced
reads. An overlong frame is discarded up to its terminator. Incorrect syntax,
invalid health digits, non-ASCII bytes, nonfinite/negative dose and incorrect
serial mapping are rejected. CRC is checked by default.

## PLC symbols

Connection path: probe → EL6022 RS485 terminal → PLC receiver → ADS → driver.
The PLC must already collect complete serial frames. The driver only reads
existing ADS symbols; it does not configure the terminal, change PLC variables,
download logic or create the PLC-side return route.

For each probe, provide:

| PLC type | Example | Contract |
|---|---|---|
| `STRING(80)` | `GVL_Gamma.sRawMessage` | One complete ASCII probe frame; not WSTRING |
| `UDINT` | `GVL_Gamma.nRxSequence` | Odd while the string is being replaced, even when stable |

Use a single writer. Increment the sequence to odd before changing the string,
then increment to even after assigning the complete frame. Advance it for every
received frame even if the dose is unchanged. A counter updated only after the
string does not prevent a torn read.

```iecst
IF bNewCompleteFrame THEN
    GVL_Gamma.nRxSequence := GVL_Gamma.nRxSequence + UDINT#1;
    GVL_Gamma.sRawMessage := sCompletedFrame;
    IF GVL_Gamma.nRxSequence = UDINT#4294967295 THEN
        GVL_Gamma.nRxSequence := UDINT#0;
    ELSE
        GVL_Gamma.nRxSequence := GVL_Gamma.nRxSequence + UDINT#1;
    END_IF
END_IF
```

Initialise the string empty and the non-retained sequence to zero. The driver
reads sequence, string, sequence and accepts matching even values that differ
from that probe's baseline. On initial connect and reconnect it first records
the current counter, so retained messages are not mistaken for newly received
probe data. Sequence wrap from `4294967294` to `0` is accepted.

One ADS connection services all configured probes. Each has independent sequence,
freshness, calibration, average and alarm state. A malformed frame affects its
own probe. A connection/read exception marks the shared connection's probes as
failed, closes it and retries. Status heartbeats continue while reads block.

## Routing

Supply the actual PLC IP, PLC AMS Net ID, runtime ADS port and symbols. The
client AMS Net ID must be distinct and registered in the PLC's return route.
`851` is the runtime ADS port, not the TCP port; plain ADS normally uses TCP
`48898`. The client opens its local AdsLib route, but the PLC-side return route
must already be configured.

Linux Docker host networking uses the host's PLC-facing address. Bridge/NAT
networking changes return routing requirements. WSL connectivity from Windows
does not establish that the Linux AdsLib route is correct. Match the return route
to the machine/container actually running the driver, and use only one active
process per local AMS Net ID.
