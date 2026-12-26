"""Read a login code through the provider's web inbox in a separate private tab."""
import asyncio
import re
import time
import unicodedata
from datetime import datetime
from urllib.parse import urlsplit

from .totp import mailbox_provider

MAIL_LOGIN = re.compile(r"^(log\s*in|sign\s*in|登录|登入|anmelden)$", re.I)
MAIL_INBOX = re.compile(r"^(inbox|收件箱|posteingang)(?:\s*\( ?\d+ ?\))?$", re.I)
MAIL_REFRESH = re.compile(r"^(refresh|刷新|aktualisieren)$", re.I)
MAIL_CONSENT = re.compile(r"^(reject all|reject|only necessary|continue without accepting|"
                          r"alle ablehnen|nur notwendige|拒绝全部|仅必要)$", re.I)
CODE_DIGITS = r"(?<![A-Za-z0-9])([0-9](?:\s*[0-9]){5})(?!\s*[0-9]|[A-Za-z])"
CODE_CONTEXT = re.compile(
    r"(?:verification\s+code|temporary\s+(?:chatgpt\s+)?(?:login\s+)?code|login\s+code|"
    r"sign.in\s+code|your\s+(?:chatgpt|openai)\s+code|"
    r"验\s*证\s*码|登\s*录\s*(?:代\s*)?码|安\s*全\s*码)[^\d]{0,400}"
    + CODE_DIGITS + r"|" + CODE_DIGITS +
    r"[^\d]{0,60}(?:is your|验证码|verification code)", re.I)
MAIL_SUBJECT = re.compile(r"(?:openai|chatgpt).*(?:code|verify|验证|登录)|"
                          r"(?:code|verif|验证|登录).*(?:openai|chatgpt)", re.I | re.S)
MAIL_POST_LOGIN_DELAY = 10
OCR_DELAY = 6
OCR_RETRY_INTERVAL = 15


class MailboxError(Exception):
    pass


def trusted_mail_url(url, provider):
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    return (parsed.scheme == "https" and parsed.port in (None, 443)
            and (host == provider or host.endswith("." + provider)))


def contextual_codes(text):
    normalized = unicodedata.normalize("NFKC", text)
    normalized = re.sub(r"[\u200b-\u200f\u2060\ufeff]", "", normalized)
    normalized = re.sub(r"(?<=[0-9])\s+(?=[0-9])", "", normalized)
    return {re.sub(r"\s", "", value) for match in CODE_CONTEXT.finditer(normalized)
            for value in match.groups() if value}


def extract_email_code(text):
    codes = contextual_codes(text)
    return next(iter(codes)) if len(codes) == 1 else None


def extract_ocr_code(result):
    # Some Windows OCR language packs recognize the numeric card and ChatGPT logo,
    # but omit the Chinese prompt. An isolated numeric line is then the fallback.
    lines = result["lines"]
    text = "\n".join(lines)
    candidates = contextual_codes(text)
    for line in lines:
        candidates.update(contextual_codes(line))
    if len(candidates) > 1:
        return None
    contextual = next(iter(candidates)) if candidates else None
    numeric_lines = set()
    for line in lines:
        value = re.sub(r"\s|[\u200b-\u200f\u2060\ufeff]", "",
                       unicodedata.normalize("NFKC", line))
        if re.fullmatch(r"[0-9]{6}", value):
            numeric_lines.add(value)
    if len(numeric_lines) > 1:
        return None
    if contextual:
        return contextual if not numeric_lines or contextual in numeric_lines else None
    if len(numeric_lines) == 1 and re.search(r"chatgpt|openai", text, re.I):
        return next(iter(numeric_lines))
    return None


async def screenshot_email_code(page):
    """OCR only the currently opened inbox; never send screenshots to an external API."""
    from .local_ocr import recognize_image
    result = await recognize_image(await page.screenshot(type="png", full_page=False, timeout=5000))
    return extract_ocr_code(result)


def readable_mail_frame(frame, provider):
    """Mail bodies often use srcdoc/about:blank frames inheriting the inbox origin.

    This permission is for reading only; credentials still require an explicit HTTPS URL.
    """
    while frame is not None:
        if trusted_mail_url(frame.url, provider):
            return True
        if frame.url.startswith("blob:") and trusted_mail_url(frame.url[5:], provider):
            return True
        if frame.url not in ("", "about:blank", "about:srcdoc"):
            return False
        frame = frame.parent_frame
    return False


def recent_message(timestamp, received_after):
    """Reject known old messages; providers without date metadata use newest-first order."""
    if not timestamp:
        return True
    try:
        if re.fullmatch(r"\d+(?:\.\d+)?", timestamp):
            received = float(timestamp)
            if received > 1e11:
                received /= 1000
        else:
            received = datetime.fromisoformat(timestamp.replace("Z", "+00:00")).timestamp()
        return received >= received_after - 5
    except (ValueError, OverflowError, OSError):
        return True


async def read_email_code(auth_page, credentials, *, timeout=120, notify=print, received_after=None):
    from playwright.async_api import Error
    from .browser import visible, fill_field, submit, wait_after_action
    from .local_ocr import OcrUnavailable

    provider = mailbox_provider(credentials.get("email", ""))
    if not provider or not credentials.get("mail_password"):
        raise MailboxError("未配置受支持的邮箱密码。")
    received_after = time.time() - 60 if received_after is None else received_after
    page = await auth_page.context.new_page()
    stage = "打开邮箱首页"
    try:
        async with asyncio.timeout(timeout):
            await wait_after_action()
            await page.goto("https://www." + provider + "/", wait_until="domcontentloaded", timeout=45000)
            await wait_after_action()
            opened = False
            submitted = False
            ready_at = None
            opened_messages = set()
            opened_at = None
            last_ocr = 0
            ocr_attempts = 0
            ocr_available = True
            inbox_opened = False
            dismissed_consent = set()
            last_notice = None

            def notice(text):
                nonlocal last_notice
                if text != last_notice:
                    notify(text)
                    last_notice = text

            async def process_frame(frame):
                nonlocal opened, submitted, ready_at, inbox_opened, stage, opened_at
                if frame.url not in dismissed_consent:
                    consent = await visible(frame.get_by_role("button", name=MAIL_CONSENT))
                    if consent is not None:
                        dismissed_consent.add(frame.url)
                        await consent.click(timeout=5000)
                        await wait_after_action()
                        return True
                password = await visible(frame.locator('input[type="password"]'))
                username = await visible(frame.locator(
                    'input[type="email"], input[name="username"], input[name="email"], '
                    'input[autocomplete="username"], #login-email'))
                if not submitted and password is not None and username is not None:
                    stage = "填写邮箱登录信息"
                    await fill_field(username, credentials["email"])
                    if not trusted_mail_url(frame.url, provider):
                        raise MailboxError("邮箱登录地址发生变化，已停止自动输入。")
                    await fill_field(password, credentials["mail_password"])
                    if not trusted_mail_url(frame.url, provider):
                        raise MailboxError("邮箱登录页面发生变化。")
                    submitted = True
                    await submit(frame, password)
                    ready_at = time.monotonic() + MAIL_POST_LOGIN_DELAY
                    stage = "等待收件箱加载"
                    notice("已提交邮箱登录，等待至少 10 秒后读取邮件。")
                    return True
                if not opened and not submitted:
                    entry = await visible(frame.get_by_role("button", name=MAIL_LOGIN))
                    if entry is None:
                        entry = await visible(frame.get_by_role("link", name=MAIL_LOGIN))
                    if entry is not None:
                        opened = True
                        stage = "打开邮箱登录表单"
                        await entry.click(timeout=5000)
                        await wait_after_action()
                        return True
                if ready_at is None or time.monotonic() < ready_at:
                    return False
                stage = "查找验证邮件" if not opened_messages else "读取邮件正文"
                notice("正在" + stage + "；邮箱标签页会保留至本次任务结束。")
                if opened_messages:
                    # Let the next frame supply the message body; don't click its Inbox/back link.
                    return False
                if not inbox_opened:
                    inbox = await visible(frame.get_by_role("link", name=MAIL_INBOX))
                    if inbox is None:
                        inbox = await visible(frame.get_by_role("button", name=MAIL_INBOX))
                    if inbox is not None:
                        inbox_opened = True
                        await inbox.click(timeout=5000)
                        await wait_after_action()
                        return True
                rows = frame.locator('[role="row"], tr, .mail-list-item, .table_row, '
                    '[data-testid="mail-list-item"], [data-item-id]').filter(has_text=MAIL_SUBJECT)
                row = await visible(rows)
                if row is None:
                    row = await visible(frame.get_by_text(MAIL_SUBJECT))
                if row is not None:
                    timestamp = (await row.get_attribute("data-timestamp")
                                 or await row.get_attribute("data-received"))
                    date = row.locator("time[datetime]").first
                    if not timestamp and await date.count():
                        timestamp = await date.get_attribute("datetime")
                    if recent_message(timestamp, received_after):
                        identity = await row.inner_text(timeout=3000)
                        if identity not in opened_messages:
                            await row.click(timeout=5000)
                            opened_messages.add(identity)
                            opened_at = time.monotonic()
                            stage = "读取邮件正文"
                            notice("已打开匹配的 OpenAI/ChatGPT 验证邮件，正在读取正文。")
                            await wait_after_action()
                            return True
                refresh = await visible(frame.get_by_role("button", name=MAIL_REFRESH))
                if refresh is not None and not opened_messages:
                    await refresh.click(timeout=5000)
                    await wait_after_action()
                    return True
                return False

            while True:
                if page.is_closed():
                    raise MailboxError("邮箱标签页已关闭。")
                for frame in list(page.frames):
                    # Reading an inherited message frame must not authorize filling credentials there.
                    if opened_messages and readable_mail_frame(frame, provider):
                        try:
                            text = await frame.locator("body").inner_text(timeout=3000)
                            code = extract_email_code(text)
                            if code:
                                notify("已从邮件正文识别到验证码，邮箱页保留至本次任务结束，正在返回 ChatGPT。")
                                await auth_page.bring_to_front()
                                await wait_after_action()
                                return code
                        except Error:
                            continue
                    if not trusted_mail_url(frame.url, provider):
                        continue
                    try:
                        result = await process_frame(frame)
                        if result:
                            break
                    except Error:
                        # Inbox scripts replace frames while loading. Retry rather than closing the tab.
                        notice("邮箱页面正在加载或切换，正在重新识别；邮箱标签页会保留。")
                if (opened_at is not None and ocr_available and ocr_attempts < 3
                        and time.monotonic() - opened_at >= OCR_DELAY
                        and time.monotonic() - last_ocr >= OCR_RETRY_INTERVAL
                        and trusted_mail_url(page.url, provider)):
                    last_ocr = time.monotonic()
                    ocr_attempts += 1
                    notice("正文文字尚未读到验证码，正在使用本机 OCR 识别当前邮件截图。")
                    try:
                        code = await screenshot_email_code(page)
                        if code:
                            notify("本机 OCR 已识别到唯一六位邮件验证码，正在返回 ChatGPT。")
                            await auth_page.bring_to_front()
                            await wait_after_action()
                            return code
                        notice("本机 OCR 未确认唯一验证码，继续等待邮件正文；可在邮箱页手动查看。")
                    except OcrUnavailable:
                        ocr_available = False
                        notice("本机 OCR 不可用，继续通过正文读取；邮箱页保留以便手动取码。")
                    except (Error, TimeoutError):
                        notice("当前邮件截图识别暂未完成，继续等待正文加载。")
                await asyncio.sleep(0.5)

    except TimeoutError:
        raise MailboxError("邮箱自动取码超时（阶段：" + stage + "），邮箱标签页已保留。") from None
    except Error:
        raise MailboxError("邮箱页面暂时无法操作（阶段：" + stage + "），邮箱标签页已保留。") from None

