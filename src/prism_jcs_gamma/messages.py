"""Convert validated probe state into the versioned binary wire contract."""

from .proto import gamma_probe_pb2 as pb


def health_message(health):
    return pb.ProbeHealth(**dict(zip(
        ("overload", "lifetime_counts", "ht_fault", "no_counts"),
        map(int, health),
    )))


def reading_message(config, reading, instance_id):
    return pb.DoseReading(
        schema_version=1, probe_id=config.id, serial_number=reading.serial_number,
        sequence=reading.sequence, timestamp_ns=reading.unix_ns,
        dose_rate_usvh=reading.dose_usvh, average_dose_rate_usvh=reading.average_usvh,
        raw_dose_rate_usvh=reading.raw_dose_usvh, sample_count=reading.sample_count,
        calibration_factor=config.calibration_factor,
        threshold_usvh=config.dose_threshold_usvh,
        hysteresis_usvh=config.alarm_hysteresis_usvh,
        health=health_message(reading.health), alarm=int(reading.alarm_state),
        instance_id=instance_id,
    )


def status_message(probe_id, status, timestamp_ns, last_sample_timestamp_ns, instance_id):
    return pb.ProbeStatus(
        schema_version=1, probe_id=probe_id, timestamp_ns=timestamp_ns,
        state=int(status.state), alarm=int(status.alarm_state),
        health=health_message(status.health), serial_number=status.serial_number,
        last_sample_timestamp_ns=last_sample_timestamp_ns,
        last_sequence=status.sequence, detail=status.reason, instance_id=instance_id,
    )
