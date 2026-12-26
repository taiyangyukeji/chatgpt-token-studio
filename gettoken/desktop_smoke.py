"""Packaged-runtime verification with fake data and no external browser requests."""
import asyncio
import json
from pathlib import Path
import tempfile
import tkinter as tk


async def check_runtime():
    from playwright.async_api import async_playwright
    from .browser import open_private_browser, read_session
    from .security import crypt
    from .desktop import TokenApp
    from .totp import CARD_FORMATS, parse_card
    from .mailbox import extract_email_code, extract_ocr_code
    from .local_ocr import recognize_image
    payload = {"accessToken": "FAKE-PACKAGE-SMOKE-TOKEN", "user": {"email": "demo@example.com"},
               "expires": "2099-01-01T00:00:00Z", "extra": {"完整字段": [1, None, True]}}
    raw = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    async with async_playwright() as p:
        browser, context = await open_private_browser(p, headless=True)
        try:
            async def route_request(route):
                if route.request.url == "https://chatgpt.com/api/auth/session":
                    await route.fulfill(content_type="application/json", body=raw)
                elif route.request.url == "https://chatgpt.com/":
                    await route.fulfill(content_type="text/html", body="<h1>Offline fixture</h1>")
                else:
                    await route.abort()
            await context.route("**/*", route_request)
            page = await context.new_page()
            await page.goto("https://chatgpt.com/")
            session = await read_session(page, "demo@example.com")
            assert session["rawText"] == raw
            assert len(context.pages) == 1
            await page.set_content('<h1>ChatGPT</h1><p>Your temporary ChatGPT login code</p>'
                                   '<div style="font-size:36px">654321</div>')
            ocr = await recognize_image(await page.screenshot(type="png"))
            assert extract_ocr_code(ocr) == "654321"
        finally:
            await context.close()
            await browser.close()
    assert crypt(crypt(raw.encode()), decrypt=True) == raw.encode()
    assert parse_card("demo@email.com----mail-pass----chat-pass")["mail_password"] == "mail-pass"
    assert parse_card("demo@gmx.com----chat-pass----mail-pass---GEZDGNBVGY3TQOJQ")["totp_secret"]
    mail_first = parse_card("demo@mail.com----mail-pass----chat-pass----GEZDGNBVGY3TQOJQ", "mailtotp")
    assert mail_first["mail_password"] == "mail-pass" and mail_first["password"] == "chat-pass"
    assert mail_first["totp_secret"] == "GEZDGNBVGY3TQOJQ"
    assert extract_email_code("Your verification code is: 123456") == "123456"
    with tempfile.TemporaryDirectory() as temporary:
        root = tk.Tk()
        root.withdraw()
        try:
            order = []
            class FixtureWorker:
                def __init__(self, **options):
                    self.options = options

                def start(self):
                    from .security import atomic_write
                    email = self.options["credentials"]["email"]
                    order.append(email)
                    output = self.options["output_dir"] / f"{email}.txt"
                    atomic_write(output, raw.encode())
                    self.options["events"].put(("result", {"raw": raw, "path": str(output)}))
                    self.options["events"].put(("finished", None))

            app = TokenApp(root, worker_factory=FixtureWorker, data_dir=Path(temporary), output_dir=Path(temporary))
            app.card.set("demo@example.com----fake-password----GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ")
            assert parse_card(app.card.get())["email"] == "demo@example.com"
            assert app.worker is None  # Pasting must not start a login.
            assert app.card_format.get() == CARD_FORMATS["auto"]
            app.handle_event("result", {"raw": raw, "path": str(Path(temporary) / "token.txt")})
            assert app.result_text.get("1.0", "end-1c") == raw
            assert str(app.copy_button["state"]) == "normal"
            app.card.set(app.card.get() + "\n" + app.card.get().replace("demo@", "second@"))
            app.start()
            assert len(app._card_lines()) == 2  # Do not remove before saved-result handling.
            app.poll()
            assert order == ["demo@example.com", "second@example.com"]
            assert not app.busy and app.card.get() == ""
            assert app.completed_list.size() == 2
            assert all(path.read_bytes() == raw.encode() for _, path in app.completed)
            root.update_idletasks()
        finally:
            for callback in root.tk.call("after", "info"):
                root.after_cancel(callback)
            root.destroy()
    return {"ok": True, "tk": True, "playwrightDriver": True, "edge": True,
            "dpapi": True, "fullResponse": True, "pasteDoesNotStart": True,
            "fourCardFormats": True, "mailCodeParser": True, "localOcr": True,
            "batchQueue": True, "completedFiles": True, "emailFilenames": True}


def main(output):
    try:
        result = asyncio.run(check_runtime())
    except Exception as error:
        result = {"ok": False, "errorType": type(error).__name__}
    path = Path(output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, indent=2), encoding="utf-8")
    return 0 if result["ok"] else 1
