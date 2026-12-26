"""Fresh private browser login and delayed, same-origin session extraction."""
import asyncio
import json
from datetime import datetime, timezone
import re
import random
import time
from urllib.parse import urlsplit

from .totp import totp
from .totp import mailbox_provider
from .mailbox import MailboxError, read_email_code

ORIGIN = "https://chatgpt.com"
SESSION_URL = ORIGIN + "/api/auth/session"
AUTH_HOSTS = {"chatgpt.com", "auth.openai.com", "auth0.openai.com"}
LOGIN_BUTTON = re.compile(r"^(log\s*in|sign\s*in|登录|登入)$", re.I)
PASSWORD_BUTTON = re.compile(r"^(continue\s+with\s+(?:a\s+)?password|use\s+(?:a\s+)?password(?:\s+instead)?|"
                             r"sign\s*in\s+with\s+(?:a\s+)?password|使用密码继续|使用密码登录|改用密码(?:登录)?)$", re.I)
POST_LOGIN_DELAY = 10
ACTION_DELAY_MIN = 2
ACTION_DELAY_MAX = 6
PASSWORD_ENTRY_GRACE = 20
SUBMIT_BUTTON = re.compile(r"^(continue|log\s*in|sign\s*in|verify|submit|next|"
                           r"继续|登录|登入|验证|确认|确定|下一步)$", re.I)
# 首页级回退时不能命中页头的“登录”按钮。
PAGE_SUBMIT_BUTTON = re.compile(r"^(continue|verify|submit|next|继续|验证|确认|确定|下一步)$", re.I)
EMAIL_SELECTOR = 'input[type="email"], input[name="email"], input[autocomplete="username"]'
OTP_SELECTOR = ('input[autocomplete="one-time-code"], input[name="code"], input[name="otp"], '
                'input[name="totp"], input[name="token"], input[id="code"], input[inputmode="numeric"], '
                'input[placeholder*="验证码"], input[aria-label*="验证码"], input[placeholder="Code"], '
                'input[placeholder*="code"]')


class LoginError(Exception):
    pass


async def wait_after_action():
    """Give each navigation, click and completed input a separate settling interval."""
    await asyncio.sleep(random.uniform(ACTION_DELAY_MIN, ACTION_DELAY_MAX))


async def fill_field(field, value):
    await field.fill(value, timeout=5000)
    await wait_after_action()


async def fill_email_code(page, field, code):
    """Handle both one field and six individual boxes, and reject empty/truncated fills."""
    if not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}", code):
        raise MailboxError("未识别到完整的六位邮件验证码，未提交。")
    if not trusted_auth_url(page.url):
        raise MailboxError("登录页面已变化，未填写邮件验证码。")
    fields = [field]
    if await field.get_attribute("maxlength") == "1":
        form = field.locator("xpath=ancestor::form[1]")
        scope = form if await form.count() else page
        boxes = scope.locator('input[maxlength="1"]')
        fields = []
        for index in range(await boxes.count()):
            candidate = boxes.nth(index)
            if await candidate.is_visible() and await candidate.is_enabled():
                fields.append(candidate)
        if len(fields) != 6:
            raise MailboxError("验证码分格输入框尚未完整加载，未提交。")
        for candidate, digit in zip(fields, code):
            if not trusted_auth_url(page.url):
                raise MailboxError("登录页面已变化，已停止填写验证码。")
            await fill_field(candidate, digit)
    else:
        await fill_field(field, code)
    actual = "".join([await candidate.input_value(timeout=3000) for candidate in fields])
    if actual != code:
        raise MailboxError("邮件验证码未完整填入或被页面清空，已阻止空框提交。")
    return fields[-1]


def trusted_auth_url(url: str) -> bool:
    parsed = urlsplit(url)
    return (parsed.scheme == "https" and parsed.hostname in AUTH_HOSTS
            and parsed.port in (None, 443))


def session_result(data: object, expected_email: str | None = None) -> dict | None:
    if not isinstance(data, dict):
        return None
    token = data.get("accessToken")
    if not isinstance(token, str) or not token.strip():
        return None
    user = data.get("user") if isinstance(data.get("user"), dict) else {}
    actual_email = user.get("email")
    if expected_email and (not isinstance(actual_email, str)
                           or actual_email.casefold() != expected_email.casefold()):
        raise LoginError("登录账号与配置邮箱不一致，已停止保存。")
    expires = data.get("expires")
    if expires:
        try:
            expiry = datetime.fromisoformat(expires.replace("Z", "+00:00"))
            if expiry.tzinfo is None or expiry <= datetime.now(timezone.utc):
                return None
        except (ValueError, TypeError, AttributeError):
            return None
    return {"accessToken": token, "expires": expires, "email": actual_email,
            "verifiedAt": datetime.now(timezone.utc).isoformat(), "source": SESSION_URL}


def is_totp_challenge(text: str) -> bool:
    text = text.lower()
    # Some email prompts contain a link offering an authenticator as an alternative.
    if is_email_challenge(text):
        return False
    return any(word in text for word in (
        "authenticator", "authentication app", "totp", "验证器", "身份验证应用"))


def is_email_challenge(text: str) -> bool:
    return any(word in text.lower() for word in (
        "check your email", "check your inbox", "sent to your email", "email verification code",
        "email code", "we sent", "sent a code", "resend", "enter the code we",
        "检查邮箱", "检查你的收件箱", "查看收件箱", "收件箱", "查看邮箱", "发送至邮箱", "发送到",
        "邮件验证码", "邮箱验证码", "验证码已发送", "重新发送验证码", "重新发送", "邮件已发送"))


async def read_session(page, expected_email=None):
    """Request the complete session response from the existing logged-in page."""
    if urlsplit(page.url).netloc != "chatgpt.com" or not page.url.startswith("https://"):
        return None
    from playwright.async_api import Error
    try:
        response = await page.evaluate("""async () => {
            const controller = new AbortController();
            const timer = setTimeout(() => controller.abort(), 8000);
            try {
                const response = await fetch('/api/auth/session', {
                    credentials: 'same-origin', cache: 'no-store',
                    redirect: 'error', signal: controller.signal
                });
                return {status: response.status, body: await response.text()};
            } finally { clearTimeout(timer); }
        }""")
        if response["status"] == 429:
            raise LoginError("会话接口限流，请稍后重试。")
        if response["status"] >= 500:
            raise LoginError("ChatGPT 会话服务暂时不可用，请稍后重试。")
        if response["status"] != 200:
            return None
        raw_text = response["body"]
        result = session_result(json.loads(raw_text), expected_email)
        if result is not None:
            result["rawText"] = raw_text
        return result
    except (Error, ValueError):
        return None


async def visible(locator):
    for index in range(await locator.count()):
        candidate = locator.nth(index)
        if await candidate.is_visible() and await candidate.is_enabled():
            return candidate
    return None


async def page_text(page):
    """Sign-in dialogs can be embedded, so every frame is read for challenge wording."""
    from playwright.async_api import Error
    texts = []
    for frame in page.frames:
        try:
            texts.append(await frame.locator("body").inner_text(timeout=2000))
        except Error:
            continue
    return "\n".join(texts).lower()


async def challenge_controls(page):
    """Return the visible password-entry, email, password and code controls in any frame."""
    from playwright.async_api import Error
    password_entry = email = password = code = None
    for frame in page.frames:
        try:
            if password_entry is None:
                password_entry = await visible(frame.get_by_role("button", name=PASSWORD_BUTTON))
                if password_entry is None:
                    password_entry = await visible(frame.get_by_role("link", name=PASSWORD_BUTTON))
                if password_entry is None:
                    password_entry = await visible(frame.get_by_text(PASSWORD_BUTTON))
            if email is None:
                email = await visible(frame.locator(EMAIL_SELECTOR))
            if password is None:
                password = await visible(frame.locator('input[type="password"]'))
            if code is None:
                code = await visible(frame.locator(OTP_SELECTOR))
        except Error:
            continue
    return password_entry, email, password, code


async def submit(page, field):
    # Prefer the field's own form, then its dialog, so page-level buttons are never clicked.
    form = field.locator("xpath=ancestor::form[1]")
    dialog = field.locator('xpath=ancestor::*[@role="dialog" or @aria-modal="true"][1]')
    button = None
    if await form.count():
        button = await visible(form.first.get_by_role("button", name=SUBMIT_BUTTON))
        if button is None:
            button = await visible(form.first.locator('button[type="submit"], input[type="submit"]'))
    if button is None and await dialog.count():
        button = await visible(dialog.first.get_by_role("button", name=SUBMIT_BUTTON))
        if button is None:
            button = await visible(dialog.first.locator('button[type="submit"], input[type="submit"]'))
    if button is None:
        # 首页弹窗既不在 form 里，也不一定带 dialog 角色。
        body = field.locator("xpath=ancestor::body[1]")
        if await body.count():
            button = await visible(body.first.get_by_role("button", name=PAGE_SUBMIT_BUTTON))
            if button is None:
                button = await visible(body.first.locator('button[type="submit"], input[type="submit"]'))
    if button is None:
        button = await visible(page.get_by_role("button", name=PAGE_SUBMIT_BUTTON))
    if button is not None:
        await button.click(timeout=5000)
    else:
        await field.press("Enter", timeout=5000)
    await wait_after_action()


async def ensure_logged_in(page, credentials: dict, *, timeout: float = 300,
                           manual: bool = False, notify=print, on_step=None):
    """At most one email/password/TOTP submission per run; challenges stay manual."""
    from playwright.async_api import Error
    deadline = time.monotonic() + timeout
    submitted = set()
    last_message = None
    last_probe = 0.0
    seen_auth = False
    home_since = None
    last_step = None
    use_mail = bool(credentials.get("mail_password") and mailbox_provider(credentials.get("email", "")))
    # 带 2FA 的卡密优先走密码登录，再验证 2FA，而不是等待邮件验证码。
    prefer_password = bool(credentials.get("totp_secret") and credentials.get("password"))
    mail_failed = False
    challenge_since = time.time()
    password_entry_at = 0.0
    password_entry_clicks = 0
    email_hint = (credentials.get("email") or "").casefold()

    def step(code, text):
        nonlocal last_step
        if code != last_step:
            if on_step:
                on_step(code, text)
            last_step = code

    def message(text):
        nonlocal last_message
        if text != last_message:
            notify(text)
            last_message = text

    def email_prompt(text):
        """A code page is an email prompt when it names the mailbox, in any language."""
        if is_email_challenge(text):
            return True
        if not email_hint or "@" not in email_hint:
            return False
        local, _, domain = email_hint.partition("@")
        value = text.casefold()
        return email_hint in value or (domain in value and local[:3] in value)

    step("opening", "正在打开 ChatGPT 官网")
    await page.goto(ORIGIN, wait_until="domcontentloaded", timeout=45000)
    await wait_after_action()
    while time.monotonic() < deadline:
        if page.is_closed():
            raise LoginError("浏览器已关闭，会话尚未保存。")
        parsed = urlsplit(page.url)
        if parsed.hostname in AUTH_HOSTS - {"chatgpt.com"} or parsed.path.startswith("/auth/"):
            seen_auth = True
        attempted = bool(submitted & {"email", "password", "email_otp", "otp"})
        at_home = (parsed.scheme == "https" and parsed.netloc == "chatgpt.com"
                   and not parsed.path.startswith(("/auth/", "/api/")))
        controls = None
        if at_home and not manual:
            # 验证码弹窗有时直接渲染在官网首页，地址栏不会跳到 auth.openai.com。
            candidate = await challenge_controls(page)
            if any(candidate[index] is not None for index in (1, 2, 3)):
                controls = candidate
        if at_home and (manual or controls is None) and (seen_auth or manual or attempted):
            if home_since is None:
                home_since = time.monotonic()
                step("waiting", "登录已返回官网，等待至少 10 秒")
                message("已返回官网，等待至少 10 秒后在当前登录页面读取完整 session 内容。")
            if (time.monotonic() - home_since >= POST_LOGIN_DELAY
                    and time.monotonic() - last_probe >= 3):
                last_probe = time.monotonic()
                step("extract", "正在读取完整 Token 信息")
                result = await read_session(page, credentials.get("email"))
                if result:
                    return result
            await asyncio.sleep(0.5)
            continue
        home_since = None
        if manual:
            step("manual", "请在浏览器中完成验证")
            message("请在浏览器完成登录；完成后会自动读取并保存会话。")
            await asyncio.sleep(0.5)
            continue
        if not trusted_auth_url(page.url):
            step("manual", "当前页面需要人工处理")
            message("当前页面需要人工处理；返回官网完成登录后会自动继续。")
            await asyncio.sleep(0.5)
            continue
        try:
            text = await page_text(page)
            # 2FA cards prefer the password entry; otherwise use the delivered email code.
            if controls is None:
                controls = await challenge_controls(page)
            password_entry, email, password, otp = controls
            if (password_entry is not None and credentials.get("password")
                    and "password" not in submitted
                    and password_entry_clicks < 3
                    and time.time() - password_entry_at >= PASSWORD_ENTRY_GRACE
                    and (prefer_password or not use_mail
                         or (mail_failed and credentials.get("totp_secret")))):
                password_entry_clicks += 1
                password_entry_at = time.time()
                submitted.add("password_entry")
                step("password", "正在切换到密码登录")
                await password_entry.click(timeout=5000)
                message("已选择使用密码继续。")
                await wait_after_action()
                continue
            if email is not None and "email" not in submitted and credentials.get("email"):
                step("email", "正在输入并提交账号")
                await fill_field(email, credentials["email"])
                # Some forms ask for both fields at once.
                if password is not None and credentials.get("password"):
                    await fill_field(password, credentials["password"])
                    submitted.add("password")
                submitted.add("email")
                challenge_since = time.time()
                await submit(page, email)
                message("已提交账号，等待下一步。")
            elif password is not None and "password" not in submitted and credentials.get("password"):
                step("password", "正在输入并提交密码")
                await fill_field(password, credentials["password"])
                submitted.add("password")
                challenge_since = time.time()
                await submit(page, password)
                message("已提交密码，等待验证。")
            elif otp is not None:
                # Do not put a TOTP into an email/SMS verification field. Cards with 2FA
                # prefer the password entry and only fall back to email codes when the
                # page never offers “使用密码继续”.
                mail_allowed = (use_mail and not mail_failed and "email_otp" not in submitted
                                and (not prefer_password
                                     or time.time() - challenge_since >= PASSWORD_ENTRY_GRACE))
                if email_prompt(text) and mail_allowed:
                    step("mailbox", "正在登录邮箱并提取邮件验证码")
                    message("检测到邮件验证，正在自动登录邮箱取码。")
                    try:
                        remaining = deadline - time.monotonic()
                        # Reserve a share for submission/manual recovery without starving short runs.
                        mail_timeout = max(1, min(180, remaining - min(30, remaining * 0.15)))
                        code = await read_email_code(page, credentials,
                            timeout=mail_timeout, notify=message,
                            received_after=challenge_since)
                        if time.monotonic() >= deadline:
                            raise MailboxError("登录等待时间已到。")
                        # The original challenge may have changed while reading mail.
                        current_text = await page_text(page)
                        if not trusted_auth_url(page.url) or not email_prompt(current_text):
                            continue
                        otp = (await challenge_controls(page))[3]
                        if otp is None:
                            continue
                        step("email_code", "正在提交邮件验证码")
                        otp = await fill_email_code(page, otp, code)
                        message("已确认邮件验证码完整填入，正在提交。")
                        submitted.add("email_otp")
                        await submit(page, otp)
                        message("已提交邮件验证码。")
                    except MailboxError as error:
                        mail_failed = True
                        message(str(error))
                        if credentials.get("password") and credentials.get("totp_secret"):
                            message("邮箱取码未完成，尝试切换密码和 2FA 登录。")
                        else:
                            message("邮箱页会保留至任务结束，请查看邮件并将验证码填入 ChatGPT 页面。")
                            step("manual", "邮箱需要人工处理")
                elif (prefer_password and email_prompt(text) and not mail_failed
                      and "email_otp" not in submitted):
                    step("password", "正在查找「使用密码继续」入口")
                    message("检测到邮件验证页面；本卡含 2FA，正在优先查找「使用密码继续」按钮。")
                elif (is_totp_challenge(text) and credentials.get("totp_secret")
                      and "otp" not in submitted):
                    step("totp", "正在完成 2FA 验证")
                    # Avoid a code expiring while the browser is submitting it.
                    if 30 - time.time() % 30 < ACTION_DELAY_MAX + 10:
                        message("等待新一轮验证码。")
                    else:
                        await fill_field(otp, totp(credentials["totp_secret"]))
                        submitted.add("otp")
                        await submit(page, otp)
                        message("已提交本机生成的验证码。")
                else:
                    step("manual", "请在浏览器中完成额外验证")
                    message("请在浏览器完成邮箱、手机或其他验证；完成后会自动继续。")
            elif "entry" not in submitted:
                entry = await visible(page.get_by_role("button", name=LOGIN_BUTTON))
                if entry is None:
                    entry = await visible(page.get_by_role("link", name=LOGIN_BUTTON))
                if entry is not None:
                    submitted.add("entry")
                    await entry.click(timeout=5000)
                    await wait_after_action()
            else:
                message("等待登录完成；若出现验证或错误，请在浏览器中处理。")
        except Error:
            message("页面正在变化或需要手动操作，请查看浏览器。")
        await asyncio.sleep(0.5)
    raise LoginError("等待登录超时。本次无痕会话将关闭，可重新运行或使用 --manual 手动登录。")


async def open_private_browser(playwright, *, channel="msedge", headless=False):
    browser = await playwright.chromium.launch(
        channel=None if channel == "chromium" else channel, headless=headless,
        chromium_sandbox=True,
    )
    try:
        context = await browser.new_context(viewport={"width": 1280, "height": 900})
        return browser, context
    except BaseException:
        await browser.close()
        raise


async def run_login(paths, credentials, *, channel="msedge", timeout=300,
                    manual=False, keep_open=False, on_session=None, notify=print, on_step=None):
    from playwright.async_api import async_playwright
    from .security import ProfileLock, save_secret
    with ProfileLock(paths["lock"]):
        async with async_playwright() as playwright:
            if on_step:
                on_step("opening", "正在启动无痕浏览器")
            browser, context = await open_private_browser(playwright, channel=channel)
            try:
                notify("已启动新的无痕会话，不恢复历史 Cookie 或浏览器资料。")
                page = await context.new_page()
                await wait_after_action()
                session = await ensure_logged_in(page, credentials, timeout=timeout, manual=manual,
                                                notify=notify, on_step=on_step)
                save_secret(paths["session"], session)
                notify("登录成功：已读取完整 session 内容并加密保存。")
                if on_session:
                    on_session(session)
                if keep_open:
                    notify("无痕浏览器已保留；关闭浏览器或按 Ctrl+C 结束。")
                    while context.pages:
                        await asyncio.sleep(0.5)
                return session
            finally:
                try:
                    await context.close()
                finally:
                    await browser.close()
