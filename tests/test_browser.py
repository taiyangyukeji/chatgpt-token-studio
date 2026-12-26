"""Offline integration: every browser request is fulfilled locally with fake data."""
import asyncio
import json
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from playwright.async_api import async_playwright

from gettoken.browser import (LoginError, ensure_logged_in, read_session,
                              open_private_browser)
from gettoken.totp import totp

FAKE_CREDENTIALS = {"email": "test@example.com", "password": "test-password",
                    "totp_secret": "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"}


class BrowserTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # Exercise the full flow without adding random wall-clock delays to every test.
        self.pacing_patch = patch("gettoken.browser.wait_after_action")
        self.pacing = self.pacing_patch.start()
        self.addCleanup(self.pacing_patch.stop)
        self.playwright = await async_playwright().start()
        self.browser, self.context = await open_private_browser(self.playwright, headless=True)
        self.submissions = []
        self.mode = "totp"
        self.api_status = 200
        self.completed_at = None
        self.session_requests = []
        self.password_entry = None
        self.session_html = None
        self.mail_submitted_at = None
        self.mail_read_at = None
        self.mail_then_totp = False
        self.split_email_code = False
        self.home_modal = None
        await self.context.route("**/*", self.route)
        self.page = await self.context.new_page()

    async def asyncTearDown(self):
        await self.context.close()
        await self.browser.close()
        await self.playwright.stop()

    async def route(self, route):
        request = route.request
        url = urlsplit(request.url)
        path = url.path
        headers = {"content-type": "text/html; charset=utf-8"}
        body = ""
        if url.hostname in ("www.mail.com", "www.gmx.com"):
            if path == "/":
                body = '<button onclick="location.href=\'/login\'">Log in</button>'
            elif path == "/login":
                body = '''<form action="/inbox" method="post"><input name="username" type="email">
                <input name="password" type="password"><button type="submit">Log in</button></form>'''
            elif path == "/inbox":
                self.mail_submitted_at = time.monotonic()
                body = '<div role="row" onclick="location.href=\'/message\'">OpenAI Your login code</div>'
            elif path == "/message":
                self.mail_read_at = time.monotonic()
                body = '<p>OpenAI: Your verification code is 123456</p>'
            await route.fulfill(content_type="text/html", body=body)
            return
        if path == "/api/auth/session":
            self.session_requests.append(time.monotonic())
            if self.session_html is not None:
                await route.fulfill(status=self.api_status, content_type="text/html",
                                    body=self.session_html)
                return
            logged_in = "fixture-session=ok" in request.headers.get("cookie", "")
            data = {
                "accessToken": "fake-integration-token", "user": {"email": "test@example.com"},
                "expires": "2099-01-01T00:00:00Z", "extra": {"keep": ["完整内容", 1, None]}
            } if logged_in else {}
            self.response_text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
            await route.fulfill(status=self.api_status, content_type="application/json",
                                body=self.response_text)
            return
        if path == "/" and url.hostname == "chatgpt.com":
            if self.home_modal:
                body = self.home_modal_page(url.query.removeprefix("step=") or self.home_modal)
            else:
                body = '<button onclick="location.href=\'https://auth.openai.com/email\'">Log in</button>'
        elif path == "/email":
            body = self.form('<input type="email" name="email">',
                             "/email-verification" if self.password_entry else "/password")
        elif path == "/email-verification":
            field = (' '.join(f'<input maxlength="1" inputmode="numeric" name="digit{i}">' for i in range(6))
                     if self.split_email_code else '<input autocomplete="one-time-code" name="code">')
            body = self.form(field,
                             "/otp" if self.mail_then_totp else "/complete",
                             "检查你的收件箱，输入邮件验证码")
            if self.password_entry == "link":
                body += '<a href="https://auth.openai.com/password">使用密码继续</a>'
            elif self.password_entry == "button":
                body += '<button onclick="location.href=\'https://auth.openai.com/password\'">使用密码继续</button>'
        elif path == "/password":
            body = self.form('<input type="password" name="password">', "/otp")
        elif path == "/otp":
            prompt = "Enter the code from your authenticator app" if self.mode == "totp" else "Check your email for the code"
            body = self.form('<input autocomplete="one-time-code" name="code">', "/complete", prompt)
        elif path == "/submitted":
            payload = request.post_data_json
            self.submissions.append(payload)
            await route.fulfill(json={"ok": True})
            return
        elif path == "/complete":
            self.completed_at = time.monotonic()
            headers["set-cookie"] = "fixture-session=ok; Path=/; Secure; HttpOnly; SameSite=Lax"
            body = "Logged in"
        else:
            # This route handler blocks all real network traffic, including third-party hosts.
            await route.abort()
            return
        await route.fulfill(status=200, headers=headers, body=body)

    def home_modal_page(self, step):
        """Sign-in dialog rendered on the home page; the URL stays on chatgpt.com."""
        post = ('<script>async function post(values, next) {'
                "try { await fetch('/submitted', {method: 'POST',"
                " headers: {'Content-Type': 'application/json'}, body: JSON.stringify(values)});"
                " } catch (error) {} location.href = next;}</script>")
        header = ('<header><button onclick="location.href=\'https://auth.openai.com/email\'">登录</button>'
                  '<button>免费注册</button></header>')
        if step == "email":
            return header + post + '''<div role="dialog">登录到 ChatGPT
            <input type="email" name="email">
            <button onclick="post({email: document.querySelector('input[type=email]').value}, '/?step=code')">继续</button>
            </div>'''
        if step == "password":
            return header + post + '''<div role="dialog">输入密码
            <input type="password" name="password">
            <button onclick="post({password: document.querySelector('input[type=password]').value},
            'https://auth.openai.com/otp')">继续</button></div>'''
        return header + post + '''<div role="dialog">查看收件箱
        <p>请输入我们刚刚发送到 test@email.com 的验证码</p>
        <input placeholder="验证码" inputmode="numeric" name="code">
        <button onclick="post({code: document.querySelector('input[placeholder]').value}, '/complete')">继续</button>
        <button onclick="location.href='/?step=password'">使用密码继续</button>
        <button>重新发送验证码</button></div>'''

    def form(self, field, next_path, prompt=""):
        target = ("https://chatgpt.com" if next_path == "/complete" else "https://auth.openai.com") + next_path
        return f'''<p>{prompt}</p><form>{field}<button type="submit">Continue</button></form>
        <script>document.querySelector('form').onsubmit = async event => {{
            event.preventDefault();
            const values = Object.fromEntries(new FormData(event.target));
            await fetch('/submitted', {{method: 'POST', headers: {{'Content-Type': 'application/json'}}, body: JSON.stringify(values)}});
            location.href = '{target}';
        }};</script>'''

    async def test_login_totp_delays_token_and_next_run_is_fresh(self):
        messages = []
        stages = []
        result = await ensure_logged_in(self.page, FAKE_CREDENTIALS, timeout=60, notify=messages.append,
                                        on_step=lambda code, text: stages.append(code))
        self.assertEqual(stages, ["opening", "email", "password", "totp", "waiting", "extract"])
        self.assertEqual(result["accessToken"], "fake-integration-token")
        self.assertEqual(result["rawText"], self.response_text)
        self.assertEqual(json.loads(result["rawText"])["extra"], {"keep": ["完整内容", 1, None]})
        self.assertEqual(len(self.context.pages), 1)
        self.assertTrue(self.page.url.endswith("/complete"))
        self.assertEqual(self.submissions[:2], [{"email": "test@example.com"}, {"password": "test-password"}])
        code = self.submissions[2]["code"]
        # The code can cross a time boundary after submission.
        self.assertIn(code, [totp(FAKE_CREDENTIALS["totp_secret"], time.time() - delta) for delta in [0, 30]])
        self.assertNotIn(FAKE_CREDENTIALS["password"], " ".join(messages))
        self.assertGreaterEqual(self.session_requests[0] - self.completed_at, 10)
        await self.page.evaluate("localStorage.setItem('fixture', 'previous-run')")
        await self.context.close()
        await self.browser.close()
        self.browser, self.context = await open_private_browser(self.playwright, headless=True)
        self.assertEqual(await self.context.cookies(), [])
        await self.context.route("**/*", self.route)
        self.page = await self.context.new_page()
        await self.page.goto("https://chatgpt.com")
        self.assertIsNone(await self.page.evaluate("localStorage.getItem('fixture')"))
        self.submissions.clear()
        self.session_requests.clear()
        await ensure_logged_in(self.page, FAKE_CREDENTIALS, timeout=60, notify=messages.append)
        self.assertEqual(len(self.submissions), 3)
        self.assertGreaterEqual(self.session_requests[0] - self.completed_at, 10)

    async def test_email_screen_switches_to_password_button(self):
        self.password_entry = "button"
        await ensure_logged_in(self.page, FAKE_CREDENTIALS, timeout=40, notify=lambda _: None)
        self.assertEqual(list(self.submissions[0]), ["email"])
        self.assertEqual(list(self.submissions[1]), ["password"])
        self.assertEqual(list(self.submissions[2]), ["code"])
        self.assertEqual(len(self.submissions), 3)
        self.assertGreaterEqual(self.session_requests[0] - self.completed_at, 10)

    async def test_supported_mailboxes_read_code_without_chat_password(self):
        self.password_entry = "button"
        for domain in ("mail.com", "email.com", "gmx.com"):
            with self.subTest(domain=domain):
                credentials = {**FAKE_CREDENTIALS, "email": "test@" + domain,
                               "mail_password": "fake-mail-password", "totp_secret": ""}
                self.submissions.clear()
                # Keep the fixture session identity consistent with this account.
                from gettoken.browser import read_session as real_read_session
                async def matching_session(page, expected_email):
                    return await real_read_session(page, "test@example.com")
                with patch("gettoken.browser.read_session", side_effect=matching_session):
                    result = await ensure_logged_in(self.page, credentials, timeout=45, notify=lambda _: None)
                self.assertEqual(result["accessToken"], "fake-integration-token")
                self.assertEqual(self.submissions, [{"email": "test@" + domain}, {"code": "123456"}])
                self.assertGreaterEqual(self.mail_read_at - self.mail_submitted_at, 10)
                self.assertEqual(len(self.context.pages), 2)
                for extra in list(self.context.pages):
                    if extra != self.page:
                        await extra.close()

    async def test_two_factor_card_prefers_password_over_email_code(self):
        self.password_entry = "button"
        self.mail_then_totp = True
        credentials = {**FAKE_CREDENTIALS, "email": "test@mail.com", "mail_password": "fake-mail-password"}
        from gettoken.browser import read_session as real_read_session
        async def matching_session(page, expected_email):
            return await real_read_session(page, "test@example.com")
        with patch("gettoken.browser.read_session", side_effect=matching_session):
            with patch("gettoken.browser.read_email_code") as reader:
                await ensure_logged_in(self.page, credentials, timeout=60, notify=lambda _: None)
        reader.assert_not_called()
        self.assertEqual(self.submissions[0], {"email": "test@mail.com"})
        self.assertEqual(self.submissions[1], {"password": "test-password"})
        self.assertEqual(len(self.submissions), 3)
        self.assertIn(self.submissions[2]["code"],
                      [totp(FAKE_CREDENTIALS["totp_secret"], time.time() - delta) for delta in [0, 30]])

    async def test_email_code_split_inputs_are_verified_before_submission(self):
        self.password_entry = "button"
        self.split_email_code = True
        credentials = {**FAKE_CREDENTIALS, "email": "test@mail.com", "mail_password": "fake-mail-password",
                       "totp_secret": ""}
        from gettoken.browser import read_session as real_read_session
        async def matching_session(page, expected_email):
            return await real_read_session(page, "test@example.com")
        messages = []
        with patch("gettoken.browser.read_session", side_effect=matching_session):
            with patch("gettoken.browser.read_email_code", return_value="123456") as reader:
                await ensure_logged_in(self.page, credentials, timeout=40, notify=messages.append)
        self.assertGreater(reader.call_args.kwargs["timeout"], 20)
        self.assertEqual(self.submissions[1], {f"digit{i}": digit for i, digit in enumerate("123456")})
        self.assertTrue(any("已确认邮件验证码完整填入" in text for text in messages))

    async def test_home_page_modal_email_then_email_code(self):
        # 输入邮箱后首页弹窗直接要求验证码，地址栏仍停留在 chatgpt.com。
        self.home_modal = "email"
        credentials = {"email": "test@email.com", "password": "", "mail_password": "fake-mail-password",
                       "totp_secret": ""}
        from gettoken.browser import read_session as real_read_session
        async def matching_session(page, expected_email):
            return await real_read_session(page, "test@example.com")
        with patch("gettoken.browser.read_session", side_effect=matching_session):
            with patch("gettoken.browser.read_email_code", return_value="123456") as reader:
                result = await ensure_logged_in(self.page, credentials, timeout=60, notify=lambda _: None)
        self.assertEqual(reader.await_count, 1)
        self.assertEqual(self.submissions, [{"email": "test@email.com"}, {"code": "123456"}])
        self.assertEqual(result["accessToken"], "fake-integration-token")

    async def test_home_page_modal_code_screen_switches_to_password(self):
        self.home_modal = "code"
        credentials = {**FAKE_CREDENTIALS, "email": "test@mail.com", "mail_password": "fake-mail-password"}
        from gettoken.browser import read_session as real_read_session
        async def matching_session(page, expected_email):
            return await real_read_session(page, "test@example.com")
        with patch("gettoken.browser.read_session", side_effect=matching_session):
            with patch("gettoken.browser.read_email_code") as reader:
                await ensure_logged_in(self.page, credentials, timeout=60, notify=lambda _: None)
        reader.assert_not_called()
        self.assertEqual(self.submissions[0], {"password": "test-password"})
        self.assertEqual(len(self.submissions), 2)
        self.assertIn(self.submissions[1]["code"],
                      [totp(FAKE_CREDENTIALS["totp_secret"], time.time() - delta) for delta in [0, 30]])

    async def test_two_factor_card_uses_mail_only_when_password_entry_missing(self):
        self.password_entry = "hidden"
        credentials = {**FAKE_CREDENTIALS, "email": "test@mail.com", "mail_password": "fake-mail-password"}
        from gettoken.browser import read_session as real_read_session
        async def matching_session(page, expected_email):
            return await real_read_session(page, "test@example.com")
        with patch("gettoken.browser.read_session", side_effect=matching_session):
            with patch("gettoken.browser.PASSWORD_ENTRY_GRACE", 0):
                with patch("gettoken.browser.read_email_code", return_value="123456") as reader:
                    await ensure_logged_in(self.page, credentials, timeout=40, notify=lambda _: None)
        self.assertEqual(reader.await_count, 1)
        self.assertEqual(self.submissions[1], {"code": "123456"})

    async def test_email_screen_switches_to_password_link(self):
        self.password_entry = "link"
        await ensure_logged_in(self.page, FAKE_CREDENTIALS, timeout=40, notify=lambda _: None)
        self.assertEqual(list(self.submissions[1]), ["password"])
        self.assertEqual(len(self.submissions), 3)

    async def test_email_code_waits_for_manual_input(self):
        self.mode = "email"
        task = asyncio.create_task(ensure_logged_in(self.page, FAKE_CREDENTIALS, timeout=30, notify=lambda _: None))
        try:
            field = self.page.locator('input[autocomplete="one-time-code"]')
            await field.wait_for(timeout=15000)
            await asyncio.sleep(1)
            self.assertEqual(await field.input_value(), "")
            await field.fill("654321")
            await field.press("Enter")
            self.assertEqual((await task)["accessToken"], "fake-integration-token")
        finally:
            if not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

    async def test_session_rate_limit_stops(self):
        await self.page.goto("https://chatgpt.com")
        self.api_status = 429
        with self.assertRaises(LoginError):
            await read_session(self.page)

    async def test_html_response_is_not_saved_as_token(self):
        await self.page.goto("https://chatgpt.com")
        self.session_html = "<h1>Verification required</h1>"
        self.assertIsNone(await read_session(self.page))
        self.assertEqual(len(self.context.pages), 1)


if __name__ == "__main__":
    unittest.main()
