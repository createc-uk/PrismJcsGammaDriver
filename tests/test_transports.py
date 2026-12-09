from dataclasses import replace
import socket
import threading
import types
import unittest
from unittest.mock import Mock, patch

from prism_jcs_gamma.config import ConnectionConfig, ProbeConfig
from prism_jcs_gamma.transports import AdsTransport, StreamTransport, TransportError, make_transport


class StreamTests(unittest.TestCase):
    def test_tcp_fragmented_cr_frames_timeout_eof_and_close(self):
        receiving, sending = socket.socketpair()
        self.addCleanup(sending.close)
        receiving.settimeout(0.01)
        config = ConnectionConfig(mode="tcp", tcp_host="bridge", read_timeout=0.01)
        transport = StreamTransport(config, ProbeConfig())
        self.addCleanup(transport.close)
        with patch("prism_jcs_gamma.transports.socket.create_connection", return_value=receiving):
            transport.connect()
        sending.sendall(b"partial")
        self.assertEqual(transport.poll(), [])
        sending.sendall(b" frame\rsecond\r\n")
        self.assertEqual(transport.poll(), [("probe_1", b"partial frame"), ("probe_1", b"second")])
        self.assertEqual(transport.poll(), [])
        sending.close()
        with self.assertRaises(TransportError):
            transport.poll()
        transport.close()
        self.assertIsNone(transport.connection)

    def test_serial_uses_bounded_reads_and_handles_cr_without_newline(self):
        connection = Mock()
        connection.in_waiting = 100000
        connection.read.side_effect = [b"first\rsec", b"ond\r", b""]
        serial = types.SimpleNamespace(Serial=Mock(return_value=connection), EIGHTBITS=8,
                                       PARITY_NONE="N", STOPBITS_ONE=1)
        transport = StreamTransport(ConnectionConfig(), ProbeConfig())
        with patch.dict("sys.modules", {"serial": serial, "pyads": None}):
            transport.connect()
            self.assertEqual(transport.poll(), [("probe_1", b"first")])
            self.assertEqual(transport.poll(), [("probe_1", b"second")])
            self.assertEqual(transport.poll(), [])
        connection.read.assert_called_with(4096)
        transport.close()
        connection.close.assert_called_once_with()

    def test_missing_optional_dependency_is_explicit(self):
        with patch.dict("sys.modules", {"serial": None}):
            with self.assertRaisesRegex(ImportError, "pyserial"):
                make_transport(ConnectionConfig(), (ProbeConfig(),)).connect()


class AdsTests(unittest.TestCase):
    def setUp(self):
        self.plc = Mock()
        self.ads = types.SimpleNamespace(ADSError=type("ADSError", (Exception,), {}),
                                        PLCTYPE_STRING="STRING", PLCTYPE_UDINT="UDINT",
                                        Connection=Mock(return_value=self.plc), open_port=Mock(),
                                        close_port=Mock(), set_local_address=Mock())
        self.modules = patch.dict("sys.modules", {"pyads": self.ads})
        self.modules.start()
        self.addCleanup(self.modules.stop)
        self.config = ConnectionConfig(mode="ads", ads_host="192.0.2.10", ads_ams_net_id="1.2.3.4.1.1",
                                       ads_local_ams_net_id="192.0.2.20.1.1")
        self.probes = tuple(replace(ProbeConfig(), id=f"p{i}", ads_message_symbol=f"raw{i}",
                                   ads_counter_symbol=f"seq{i}") for i in range(4))
        self.transport = AdsTransport(self.config, self.probes)
        self.addCleanup(self.transport.close)

    def read(self, *values):
        self.plc.read_by_name.side_effect = values

    def test_shared_connection_skips_retained_odd_and_torn_frames(self):
        self.read(8, 8, 8, 8)
        self.transport.connect()
        self.ads.Connection.assert_called_once_with("1.2.3.4.1.1", 851, "192.0.2.10")
        self.ads.set_local_address.assert_called_once_with("192.0.2.20.1.1")
        self.plc.set_timeout.assert_called_once_with(2000)
        self.read(8, "retained", 8, 9, 10, "torn", 12, 10, "fresh", 10)
        self.assertEqual(list(self.transport.poll()), [("p3", b"fresh")])
        self.plc.write_by_name.assert_not_called()

    def test_fresh_identical_readings_are_not_deduplicated_by_value(self):
        self.transport.probes = self.probes[:1]
        self.read(0)
        self.transport.connect()
        for sequence in (2, 4):
            self.read(sequence, "same", sequence)
            self.assertEqual(list(self.transport.poll()), [("p0", b"same")])
        self.read(4, "same", 4)
        self.assertEqual(list(self.transport.poll()), [])

    def test_sequence_wrap_and_reconnect_baselines(self):
        self.transport.probes = self.probes[:1]
        self.read(0xFFFFFFFE)
        self.transport.connect()
        self.read(0, "wrapped", 0)
        self.assertEqual(list(self.transport.poll()), [("p0", b"wrapped")])
        self.read(0)
        self.transport.connect()
        self.read(0, "retained after reconnect", 0)
        self.assertEqual(list(self.transport.poll()), [])
        self.assertEqual(self.plc.close.call_count, 1)

    def test_invalid_ascii_isolated_to_affected_feed(self):
        self.read(0, 0, 0, 0)
        self.transport.connect()
        self.read(2, "\ufffd", 2, 2, "two", 2, 2, "three", 2, 2, "four", 2)
        self.assertEqual(list(self.transport.poll()), [("p0", b""), ("p1", b"two"), ("p2", b"three"), ("p3", b"four")])

    def test_connection_failures_are_reported_and_closed(self):
        self.plc.open.side_effect = self.ads.ADSError("route missing")
        with self.assertRaisesRegex(TransportError, "route missing"):
            self.transport.connect()
        self.plc.close.assert_called_once_with()
        self.assertIsNone(self.transport.connection)

    def test_read_failure_is_reported_as_reconnectable(self):
        self.read(0, 0, 0, 0)
        self.transport.connect()
        self.read(self.ads.ADSError("read failed"))
        with self.assertRaisesRegex(TransportError, "read failed"):
            list(self.transport.poll())

    def test_fresh_sample_is_yielded_before_later_channel_failure(self):
        self.read(0, 0, 0, 0)
        self.transport.connect()
        self.read(2, "first", 2, self.ads.ADSError("next channel failed"))
        samples = self.transport.poll()
        self.assertEqual(next(samples), ("p0", b"first"))
        with self.assertRaisesRegex(TransportError, "next channel failed"):
            next(samples)

    def test_cancellation_stops_between_ads_request_stages(self):
        self.read(0, 0, 0, 0)
        self.transport.connect()
        stop = threading.Event()
        self.transport.stop_event = stop
        self.plc.read_by_name.reset_mock()

        def read_until_stop(symbol, datatype):
            if datatype == "STRING":
                stop.set()
                return "interrupted"
            return 2

        self.plc.read_by_name.side_effect = read_until_stop
        self.assertEqual(list(self.transport.poll()), [])
        self.assertEqual(self.plc.read_by_name.call_count, 2)

    def test_cancellation_stops_connect_baseline_without_extra_reads(self):
        stop = threading.Event()
        self.transport.stop_event = stop

        def stop_at_first_baseline(symbol, datatype):
            stop.set()
            return 0

        self.plc.read_by_name.side_effect = stop_at_first_baseline
        self.transport.connect()
        self.assertEqual(self.plc.read_by_name.call_count, 1)
        self.transport.close()
        self.plc.close.assert_called_once_with()
