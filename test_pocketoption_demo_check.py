import unittest

from pocketoption_demo_check import parse_demo_auth_frame


class PocketOptionDemoAuthTests(unittest.TestCase):
    def test_accepts_complete_demo_auth_frame(self):
        frame = '42["auth",{"session":"test-session","isDemo":1,"uid":12345,"platform":1}]'
        payload, normalized = parse_demo_auth_frame(frame)
        self.assertEqual(payload["uid"], 12345)
        self.assertEqual(payload["isDemo"], 1)
        self.assertEqual(normalized, frame)

    def test_rejects_real_account_frame(self):
        frame = '42["auth",{"session":"test-session","isDemo":0,"uid":12345,"platform":1}]'
        with self.assertRaisesRegex(ValueError, "Demo sessions only"):
            parse_demo_auth_frame(frame)

    def test_builds_demo_frame_from_cookie_and_uid(self):
        payload, frame = parse_demo_auth_frame("cookie-session", "12345")
        self.assertEqual(payload["isDemo"], 1)
        self.assertEqual(payload["uid"], 12345)
        self.assertTrue(frame.startswith('42["auth",'))

    def test_rejects_cookie_without_uid(self):
        with self.assertRaisesRegex(ValueError, "PO_UID"):
            parse_demo_auth_frame("cookie-session")

    def test_rejects_non_numeric_uid(self):
        with self.assertRaisesRegex(ValueError, "numeric account UID"):
            parse_demo_auth_frame("cookie-session", "someone@example.com")

    def test_rejects_wrong_socket_event(self):
        frame = '42["something_else",{"session":"test-session","isDemo":1,"uid":12345}]'
        with self.assertRaisesRegex(ValueError, "auth"):
            parse_demo_auth_frame(frame)


if __name__ == "__main__":
    unittest.main()
