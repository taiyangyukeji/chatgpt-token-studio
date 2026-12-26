"""Regression fixtures for actual webmail layout patterns and retained mailbox tabs."""
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from playwright.async_api import Error, async_playwright

from gettoken.browser import fill_email_code, open_private_browser, visible
from gettoken.mailbox import MailboxError, read_email_code, extract_email_code, extract_ocr_code
from gettoken.local_ocr import OcrUnavailable


class CodeExtractionTests(unittest.TestCase):
    def test_screenshot_chinese_template_spaced_digits_and_fullwidth(self):
        for text in ("你的临时 ChatGPT 登录代码\n输入此临时验证码以继续:\n\n654321",
                     "输入此临时验证码以继续：\n6\n5\n4\n3\n2\n1",
                     "临时登录代码：６５４３２１", "验 证 码：6 5 4 3 2 1"):
            self.assertEqual(extract_email_code(text), "654321")
        for text in ("验证码: 1 2 3 4 5 6 7", "verification code 1234567",
                     "验证码: 123456\n验证码: 654321"):
            self.assertIsNone(extract_email_code(text))

    def test_ocr_numeric_card_without_chinese_prompt_requires_unique_code(self):
        self.assertEqual(extract_ocr_code({"lines": ["ChatGPT", "11/23/2026", "6 5 4 3 2 1"]}), "654321")
        for lines in (["ChatGPT", "123456", "654321"], ["Invoice", "654321"],
                      ["ChatGPT", "1234567"], ["ChatGPT", "verification code 123456", "654321"]):
            self.assertIsNone(extract_ocr_code({"lines": lines}))


class MailboxTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.playwright = await async_playwright().start()
        self.browser, self.context = await open_private_browser(self.playwright, headless=True)
        self.subject_only = False
        self.no_mail = False
        self.image_only = False
        await self.context.route("**/*", self.route)
        self.page = await self.context.new_page()
        await self.page.goto("https://auth.openai.com/code")
        self.pacing = patch("gettoken.browser.wait_after_action")
        self.pacing.start()
        self.addCleanup(self.pacing.stop)
        self.delay = patch("gettoken.mailbox.MAIL_POST_LOGIN_DELAY", 0)
        self.delay.start()
        self.addCleanup(self.delay.stop)
        self.credentials = {"email": "demo@email.com", "mail_password": "fake-mail-password"}

    async def asyncTearDown(self):
        await self.context.close()
        await self.browser.close()
        await self.playwright.stop()

    async def route(self, route):
        url = urlsplit(route.request.url)
        if url.hostname == "auth.openai.com":
            body = '<form><input name="code" autocomplete="one-time-code"><button>Continue</button></form>'
        elif url.hostname == "www.mail.com":
            if url.path == "/":
                body = '<a href="/login">Log in</a>'
            elif url.path == "/login":
                body = '<form action="/inbox" method="post"><input type="email"><input type="password"><button type="submit">Log in</button></form>'
            elif url.path == "/inbox":
                if self.no_mail:
                    body = "Inbox: No new messages"
                elif self.subject_only:
                    body = '<div onclick="location.href=\'/message\'">Your ChatGPT verification code</div>'
                else:
                    body = '<div role="row" onclick="location.href=\'/message\'">OpenAI<br>Your verification code</div>'
            elif url.path == "/message":
                body = ('<h1>ChatGPT</h1><canvas aria-label="email image"></canvas>' if self.image_only else
                        '<a href="/inbox">Inbox</a><h1>OpenAI verification</h1><iframe srcdoc="<p>Your verification code is: 654321</p>"></iframe>')
            else:
                await route.abort()
                return
        else:
            await route.abort()
            return
        await route.fulfill(content_type="text/html", body=body)

    async def test_multiline_row_and_srcdoc_body_keep_mail_tab(self):
        messages = []
        self.assertEqual(await read_email_code(self.page, self.credentials, timeout=15,
                                               notify=messages.append), "654321")
        self.assertEqual(len(self.context.pages), 2)
        self.assertFalse(self.context.pages[1].is_closed())
        self.assertTrue(any("邮件正文" in text for text in messages))
        self.assertFalse(any("654321" in text for text in messages))

    async def test_subject_without_generic_row_container(self):
        self.subject_only = True
        self.assertEqual(await read_email_code(self.page, self.credentials, timeout=15,
                                               notify=lambda _: None), "654321")

    async def test_transient_dom_error_retries_instead_of_closing(self):
        calls = 0
        async def changing_frame(locator):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise Error("fixture detached frame")
            return await visible(locator)
        with patch("gettoken.browser.visible", side_effect=changing_frame):
            result = await read_email_code(self.page, self.credentials, timeout=15, notify=lambda _: None)
        self.assertEqual(result, "654321")
        self.assertGreater(calls, 1)

    async def test_unreadable_body_uses_local_ocr_and_preserves_mail_tab(self):
        self.image_only = True
        messages = []
        with patch("gettoken.mailbox.OCR_DELAY", 0):
            with patch("gettoken.local_ocr.recognize_image", return_value={"lines": ["ChatGPT", "654321"]}) as ocr:
                result = await read_email_code(self.page, self.credentials, timeout=15, notify=messages.append)
        self.assertEqual(result, "654321")
        self.assertEqual(ocr.await_count, 1)
        self.assertTrue(ocr.call_args.args[0].startswith(b"\x89PNG"))
        self.assertEqual(len(self.context.pages), 2)
        self.assertTrue(any("本机 OCR 已识别" in text for text in messages))

    async def test_unavailable_ocr_does_not_close_inbox_or_repeat_process(self):
        self.image_only = True
        with patch("gettoken.mailbox.OCR_DELAY", 0):
            with patch("gettoken.local_ocr.recognize_image", side_effect=OcrUnavailable("fixture")) as ocr:
                with self.assertRaises(MailboxError):
                    await read_email_code(self.page, self.credentials, timeout=4, notify=lambda _: None)
        self.assertEqual(ocr.await_count, 1)
        self.assertEqual(len(self.context.pages), 2)

    async def test_timeout_retains_logged_in_mailbox_and_reports_stage(self):
        self.no_mail = True
        with self.assertRaisesRegex(MailboxError, "阶段.*查找验证邮件.*已保留"):
            await read_email_code(self.page, self.credentials, timeout=4, notify=lambda _: None)
        self.assertEqual(len(self.context.pages), 2)
        self.assertEqual(urlsplit(self.context.pages[1].url).path, "/inbox")

    async def test_single_code_field_rejects_empty_or_cleared_code(self):
        field = self.page.locator('input[name="code"]')
        for code in ("", None, "12345", "1234567"):
            with self.assertRaises(MailboxError):
                await fill_email_code(self.page, field, code)
        await fill_email_code(self.page, field, "654321")
        self.assertEqual(await field.input_value(), "654321")
        async def clear_field():
            await field.fill("")
        with patch("gettoken.browser.wait_after_action", side_effect=clear_field):
            with self.assertRaisesRegex(MailboxError, "阻止空框提交"):
                await fill_email_code(self.page, field, "654321")

    async def test_six_separate_boxes_receive_complete_code(self):
        await self.page.set_content('<form>' + '<input maxlength="1">' * 6 + '</form>')
        fields = self.page.locator("input")
        await fill_email_code(self.page, fields.first, "654321")
        self.assertEqual([await fields.nth(i).input_value() for i in range(6)], list("654321"))


if __name__ == "__main__":
    unittest.main()
