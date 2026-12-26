"""Background login with queue-only UI communication and cooperative cancellation."""
import asyncio
import hashlib
from pathlib import Path
import queue
import re
import threading

from .browser import LoginError, run_login
from .security import SecretError, atomic_write


class LoginWorker:
    def __init__(self, credentials: dict, output_dir: Path, data_dir: Path,
                 channel: str, events: queue.Queue):
        self.credentials = dict(credentials)
        self.output_dir = Path(output_dir)
        self.data_dir = Path(data_dir)
        self.channel = channel
        self.events = events
        self.cancel_requested = threading.Event()
        self.loop = None
        self.task = None
        self.thread = threading.Thread(target=self._run, name="token-login", daemon=True)

    def start(self):
        self.thread.start()

    def cancel(self):
        self.cancel_requested.set()
        loop, task = self.loop, self.task
        if loop and task and not task.done():
            try:
                loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass

    def _run(self):
        asyncio.run(self._execute())

    async def _execute(self):
        self.loop = asyncio.get_running_loop()
        self.task = asyncio.current_task()
        try:
            if self.cancel_requested.is_set():
                raise asyncio.CancelledError
            account = hashlib.sha256(self.credentials["email"].casefold().encode()).hexdigest()[:24]
            account_dir = self.data_dir / account
            paths = {"session": account_dir / "session.dpapi", "lock": account_dir / "browser.lock"}
            session = await run_login(
                paths, self.credentials, channel=self.channel, timeout=600,
                notify=lambda text: self.events.put(("log", text)),
                on_step=lambda code, text: self.events.put(("step", (code, text))),
            )
            if self.cancel_requested.is_set():
                raise asyncio.CancelledError
            raw = session.get("rawText")
            if not isinstance(raw, str) or not raw:
                raise LoginError("未获取完整 Token 内容，请重新提取。")
            # Keep the card email recognizable while preventing Windows path characters.
            email = self.credentials["email"]
            stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", email).rstrip(" .")[:180]
            stem = stem or "account"
            number = 1
            while True:
                suffix = "" if number == 1 else f" ({number})"
                output = self.output_dir / f"{stem}{suffix}.txt"
                try:
                    atomic_write(output, raw.encode("utf-8"), overwrite=False)
                    break
                except FileExistsError:
                    number += 1
            self.events.put(("result", {"raw": raw, "path": str(output)}))
        except asyncio.CancelledError:
            self.events.put(("cancelled", "已停止提取，本次无痕浏览器已关闭。"))
        except (LoginError, SecretError) as error:
            self.events.put(("error", str(error)))
        except OSError:
            self.events.put(("error", "无法访问或保存文件，请检查保存目录是否可写、磁盘空间是否充足。"))
        except Exception:
            # Playwright errors can embed form content: keep raw exceptions out of UI/logs.
            self.events.put(("error", "登录未完成，请检查网络和浏览器；也可切换 Edge / Chrome 后重试。"))
        finally:
            self.credentials.clear()
            self.events.put(("finished", None))


def default_data_dir() -> Path:
    import os
    return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "ChatGPTTokenStudio"


def default_output_dir() -> Path:
    return Path.home() / "Documents" / "ChatGPTTokenStudio"
