import base64
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest

from gettoken.browser import LoginError, is_totp_challenge, session_result, trusted_auth_url
from gettoken.__main__ import account_paths, main
from gettoken.security import ProfileLock, crypt, save_secret, load_secret
from gettoken.totp import parse_card, totp, mailbox_provider
from gettoken.mailbox import extract_email_code, trusted_mail_url, recent_message


class TotpTests(unittest.TestCase):
    def test_new_card_formats_and_explicit_ambiguous_password(self):
        seed = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
        for separator in ("---", "----"):
            value = parse_card("test@email.com----chat-pass---- mail pass " + separator + seed)
            self.assertEqual(value["password"], "chat-pass")
            self.assertEqual(value["mail_password"], " mail pass ")
            self.assertEqual(value["totp_secret"], seed)
        value = parse_card("test@gmx.com----mail-pass----chat-pass")
        self.assertEqual(value["mail_password"], "mail-pass")
        self.assertEqual(value["password"], "chat-pass")
        self.assertEqual(value["totp_secret"], "")
        value = parse_card("test@mail.com----mail-pass----" + seed, "mail")
        self.assertEqual(value["password"], seed)
        self.assertEqual(value["totp_secret"], "")
        with self.assertRaises(ValueError):
            parse_card("test@other.com----mail-pass----chat-pass", "mail")
        self.assertEqual(mailbox_provider("TEST@EMAIL.COM"), "mail.com")
        self.assertIsNone(mailbox_provider("test@mail.com.evil.test"))
        value = parse_card("test@mail.com----chat-pass----" + seed + "----" + seed)
        self.assertEqual(value["mail_password"], seed)

    def test_mail_first_card_with_totp(self):
        seed = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
        value = parse_card("test@email.com----mail-pass----chat-pass----" + seed, "mailtotp")
        self.assertEqual(value["email"], "test@email.com")
        self.assertEqual(value["mail_password"], "mail-pass")
        self.assertEqual(value["password"], "chat-pass")
        self.assertEqual(value["totp_secret"], seed)
        value = parse_card("test@gmx.com---- mail pass ---- chat pass ----" + seed, "mailtotp")
        self.assertEqual(value["mail_password"], " mail pass ")
        self.assertEqual(value["password"], " chat pass ")
        with self.assertRaises(ValueError):
            parse_card("test@other.com----mail-pass----chat-pass----" + seed, "mailtotp")
        with self.assertRaises(ValueError):
            parse_card("test@mail.com----mail-pass----chat-pass", "mailtotp")
        with self.assertRaises(ValueError):
            parse_card("test@mail.com----mail-pass----chat-pass----bad-seed", "mailtotp")

    def test_mail_code_requires_context_and_trusted_provider(self):
        self.assertEqual(extract_email_code("Your verification code is: 123456"), "123456")
        self.assertEqual(extract_email_code("验证码：654321"), "654321")
        for text in ("Invoice 123456", "verification code: 1234567"):
            self.assertIsNone(extract_email_code(text))
        self.assertTrue(trusted_mail_url("https://navigator.gmx.com/mail", "gmx.com"))
        for url in ("https://gmx.com.evil.test", "http://gmx.com", "https://gmx.com:444"):
            self.assertFalse(trusted_mail_url(url, "gmx.com"))
        self.assertFalse(recent_message("1000000000000", 2000000000))
        self.assertTrue(recent_message("2000000000000", 2000000000))
        self.assertFalse(recent_message("2020-01-01T00:00:00Z", 2000000000))

    def test_rfc6238_vectors(self):
        timestamps = [59, 1111111109, 1111111111, 1234567890, 2000000000, 20000000000]
        vectors = {
            "sha1": (b"12345678901234567890", ["94287082", "07081804", "14050471", "89005924", "69279037", "65353130"]),
            "sha256": (b"12345678901234567890123456789012", ["46119246", "68084774", "67062674", "91819424", "90698825", "77737706"]),
            "sha512": (b"1234567890123456789012345678901234567890123456789012345678901234", ["90693936", "25091201", "99943326", "93441116", "38618901", "47863826"]),
        }
        for algorithm, (key, codes) in vectors.items():
            for timestamp, code in zip(timestamps, codes):
                with self.subTest(algorithm=algorithm, timestamp=timestamp):
                    secret = base64.b32encode(key).decode()
                    self.assertEqual(totp(secret, timestamp, digits=8, algorithm=algorithm), code)

    def test_card_labels_ignored_password_preserved(self):
        value = parse_card("test@example.com---- pass word ----GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ----账号----密码----2fa码")
        self.assertEqual(value["password"], " pass word ")
        self.assertEqual(value["email"], "test@example.com")

    def test_invalid_secret_has_no_secret_in_error(self):
        with self.assertRaises(ValueError) as caught:
            parse_card("test@example.com----secret-password----sensitive-bad-seed")
        self.assertNotIn("sensitive", str(caught.exception))


class SecurityTests(unittest.TestCase):
    def test_dpapi_roundtrip_and_tamper(self):
        secret = b"sample-password-that-must-not-appear-in-file"
        encrypted = crypt(secret)
        self.assertNotIn(secret, encrypted)
        self.assertEqual(crypt(encrypted, decrypt=True), secret)
        with self.assertRaises(Exception):
            crypt(encrypted[:-1], decrypt=True)

    def test_profile_lock_exclusive_and_released(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "lock"
            with ProfileLock(path):
                with self.assertRaises(Exception):
                    with ProfileLock(path):
                        self.fail("second lock acquired")
            with ProfileLock(path):
                pass

    def test_account_path_rejects_traversal(self):
        for account in ["..", "../escape", "a/b", "a:b", "", "a" * 65]:
            with self.assertRaises(ValueError):
                account_paths(Path("."), account)

    def test_status_redacts_and_export_does_not_clobber(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            data = root / "data"
            paths = account_paths(data, "default")
            session = {"accessToken": "fake-token-never-log", "expires": "2099-01-01T00:00:00Z"}
            full_response = {**session, "user": {"email": "test@example.com"},
                             "extra": {"nested": ["保留全部字段", 42, None]}}
            session["rawText"] = json.dumps(full_response, ensure_ascii=False, indent=2) + "\n"
            save_secret(paths["session"], session)
            self.assertEqual(load_secret(paths["session"]), session)
            output = StringIO()
            error = StringIO()
            with redirect_stdout(output), redirect_stderr(error):
                self.assertEqual(main(["--data-dir", str(data), "status"]), 0)
                self.assertEqual(main(["--data-dir", str(data), "export", "--out", str(root / "export.txt")]), 0)
                self.assertEqual(main(["--data-dir", str(data), "export", "--out", str(root / "export.txt")]), 1)
                self.assertEqual(main(["--data-dir", str(data), "export", "--out", str(paths["session"]), "--force"]), 1)
            self.assertNotIn("fake-token", output.getvalue() + error.getvalue())
            self.assertEqual((root / "export.txt").read_bytes(), session["rawText"].encode("utf-8"))
            self.assertEqual(load_secret(paths["session"]), session)


class SessionTests(unittest.TestCase):
    def test_email_prompt_with_alternative_totp_link_is_manual(self):
        self.assertTrue(is_totp_challenge("Enter the code from your authenticator app"))
        self.assertFalse(is_totp_challenge("Check your email. Or use your authenticator app."))

    def test_session_validates_identity_and_expiry(self):
        data = {"accessToken": "fake-token", "user": {"email": "test@example.com"},
                "expires": "2099-01-01T00:00:00Z"}
        self.assertIsNotNone(session_result(data, "TEST@example.com"))
        with self.assertRaises(LoginError):
            session_result(data, "other@example.com")
        for expires in ["2020-01-01T00:00:00Z", "invalid", "2099-01-01T00:00:00"]:
            self.assertIsNone(session_result({**data, "expires": expires}))
        for value in [{}, [], {"accessToken": ""}, {"accessToken": 123}]:
            self.assertIsNone(session_result(value))

    def test_credentials_only_go_to_exact_https_hosts(self):
        self.assertTrue(trusted_auth_url("https://auth.openai.com/log-in"))
        for url in ["https://auth.openai.com.evil.test/", "http://chatgpt.com/",
                    "https://evil.test/", "https://chatgpt.com:444/"]:
            self.assertFalse(trusted_auth_url(url))


class VersionTests(unittest.TestCase):
    def test_version_is_single_source_and_exposed(self):
        from gettoken import version
        from gettoken.desktop import VERSION as desktop_version
        self.assertRegex(version.VERSION, r"^\d+\.\d+\.\d+$")
        self.assertEqual(desktop_version, version.VERSION)
        output = StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit) as exit_ctx:
            main(["--version"])
        self.assertEqual(exit_ctx.exception.code, 0)
        self.assertIn(version.VERSION, output.getvalue())


if __name__ == "__main__":
    unittest.main()
