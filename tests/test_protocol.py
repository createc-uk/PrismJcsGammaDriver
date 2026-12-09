import unittest

from prism_jcs_gamma.protocol import FrameBuffer, HealthFlag, crc_ccitt, parse_frame


def frame(dose="12.5", health="1111", serial="0042"):
    payload = f"$06,{serial},{health},{dose}*"
    return (payload + f"{crc_ccitt(payload):04X}\r").encode("ascii")


class ProtocolTests(unittest.TestCase):
    def test_manufacturer_crc_and_captured_frame(self):
        self.assertEqual(crc_ccitt("123456789"), 0xE5CC)
        self.assertEqual(crc_ccitt("$06,0133,1111,000000000.0*"), 0x96CE)
        result = parse_frame(b"$06,0157,1111,000000000.0*637B\r\n")
        self.assertEqual(result.serial_number, "0157")
        self.assertEqual(result.dose_usvh, 0)

    def test_health_bits_have_fixed_order_and_typed_values(self):
        result = parse_frame(frame(health="1101"))
        self.assertEqual(result.health, (HealthFlag.OK, HealthFlag.OK, HealthFlag.FAULT, HealthFlag.OK))

    def test_invalid_frames_are_rejected_even_when_crc_is_disabled(self):
        invalid = (b"garbage", frame(dose="-1"), frame(dose="nan"), frame(dose="inf"),
                   frame(health="11x1"), frame(serial="42"), frame(dose="1e3"),
                   frame().replace(b"$06", b"$07"), b"$06,0042,1111,1*ZZZZ", b"\xff")
        for raw in invalid:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parse_frame(raw, verify_crc=False)

    def test_crc_mismatch_rejected_by_default(self):
        raw = b"$06,0042,1111,12.5*0000"
        with self.assertRaisesRegex(ValueError, "CRC"):
            parse_frame(raw)
        self.assertEqual(parse_frame(raw, verify_crc=False).dose_usvh, 12.5)

    def test_stream_accepts_cr_crlf_lf_and_partial_coalesced_chunks(self):
        a, b = frame(), frame("20")
        decoder = FrameBuffer()
        self.assertEqual(decoder.feed(a[:7]), [])
        self.assertEqual(decoder.feed(a[7:] + b"\n" + b + b"\n"), [a[:-1], b[:-1]])
        self.assertEqual(decoder.feed(b"\r\n\n"), [])
        self.assertEqual(decoder.feed(a[:-1] + b"\n"), [a[:-1]])

    def test_oversized_input_is_bounded_and_resynchronises(self):
        decoder = FrameBuffer()
        self.assertEqual(decoder.feed(b"x" * 100000), [])
        self.assertLessEqual(len(decoder.buffer), 128)
        self.assertEqual(decoder.feed(b"\r" + frame()), [b"", frame()[:-1]])
        self.assertEqual(decoder.discarded_frames, 1)
