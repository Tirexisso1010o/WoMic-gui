"""Unit tests for input validation."""

from __future__ import annotations

import unittest

from womic_gui import validation


class IPv4Tests(unittest.TestCase):
    def test_accepts_and_normalises(self):
        self.assertEqual(validation.validate_ipv4(" 192.168.1.7 "), "192.168.1.7")
        self.assertEqual(validation.validate_ipv4("10.0.0.1"), "10.0.0.1")

    def test_leading_zeros_get_a_specific_error(self):
        with self.assertRaises(validation.ValidationError) as ctx:
            validation.validate_ipv4("192.168.001.7")
        self.assertIn("leading zero", str(ctx.exception))

    def test_rejects_junk_with_helpful_message(self):
        for bad in ("", "   ", "999.1.1.1", "192.168.1", "phone.local"):
            with self.subTest(bad=bad):
                with self.assertRaises(validation.ValidationError) as ctx:
                    validation.validate_ipv4(bad)
                self.assertTrue(str(ctx.exception))

    def test_rejects_unusable_addresses(self):
        for bad in ("0.0.0.0", "255.255.255.255", "224.0.0.1"):
            with self.subTest(bad=bad):
                with self.assertRaises(validation.ValidationError):
                    validation.validate_ipv4(bad)


class MacTests(unittest.TestCase):
    def test_accepts_common_spellings(self):
        expected = "1a:2b:3c:4d:5e:6f"
        for text in (
            "1A:2B:3C:4D:5E:6F",
            "1a-2b-3c-4d-5e-6f",
            "1a2b.3c4d.5e6f",
            "1A2B3C4D5E6F",
            " 1a:2B:3c:4D:5e:6F ",
        ):
            with self.subTest(text=text):
                self.assertEqual(validation.validate_mac(text), expected)

    def test_rejects_junk(self):
        for bad in ("", "1a:2b:3c", "zz:2b:3c:4d:5e:6f", "1a2b3c4d5e6f70", "1a:2b:3c:4d:5e"):
            with self.subTest(bad=bad):
                with self.assertRaises(validation.ValidationError):
                    validation.validate_mac(bad)

    def test_looks_like_mac(self):
        self.assertTrue(validation.looks_like_mac("1a:2b:3c:4d:5e:6f"))
        self.assertTrue(validation.looks_like_mac("1A2B3C4D5E6F"))
        self.assertFalse(validation.looks_like_mac("192.168.1.5"))
        self.assertFalse(validation.looks_like_mac(""))


class TransportTests(unittest.TestCase):
    def test_label_normalisation(self):
        self.assertEqual(validation.transport_label("wifi"), "Wifi")
        self.assertEqual(validation.transport_label("Wi-Fi"), "Wifi")
        self.assertEqual(validation.transport_label("BT"), "Bluetooth")
        with self.assertRaises(validation.ValidationError):
            validation.transport_label("carrier-pigeon")

    def test_validate_endpoint_routes_by_transport(self):
        self.assertEqual(validation.validate_endpoint("192.168.1.9", "Wifi"), "192.168.1.9")
        self.assertEqual(
            validation.validate_endpoint("AABBCCDDEEFF", "Bluetooth"), "aa:bb:cc:dd:ee:ff"
        )
        with self.assertRaises(validation.ValidationError):
            validation.validate_endpoint("192.168.1.9", "Bluetooth")


class PortTests(unittest.TestCase):
    def test_coerces_strings(self):
        self.assertEqual(validation.validate_port("8125"), 8125)
        self.assertEqual(validation.validate_port(41925), 41925)

    def test_rejects_out_of_range(self):
        for bad in ("0", "-1", "70000", "abc", ""):
            with self.subTest(bad=bad):
                with self.assertRaises(validation.ValidationError):
                    validation.validate_port(bad)


class DescribeTests(unittest.TestCase):
    def test_never_raises(self):
        self.assertEqual(validation.describe_endpoint("", "Wifi"), "no target set")
        self.assertIn("192.168.1.8", validation.describe_endpoint("192.168.1.8", "Wifi"))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
