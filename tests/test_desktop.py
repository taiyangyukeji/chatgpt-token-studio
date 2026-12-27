import asyncio
from pathlib import Path
import queue
import tempfile
import threading
import tkinter as tk
import unittest
from unittest.mock import patch

from gettoken.desktop import TokenApp
from gettoken.desktop_worker import LoginWorker
from gettoken.totp import CARD_FORMATS

CARD = "demo@example.com----fake-password----GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
RAW = '{\n  "accessToken": "FAKE-UI-TOKEN", "extra": ["完整内容", 42, null]\n}\n'


class FakeWorker:
    def __init__(self, **kwargs):
        self.options = kwargs
        self.started = False
        self.cancelled = False

    def start(self):
        self.started = True

    def cancel(self):
        self.cancelled = True


class DesktopTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.temporary = tempfile.TemporaryDirectory()
        self.app = TokenApp(self.root, worker_factory=FakeWorker,
                            data_dir=Path(self.temporary.name), output_dir=Path(self.temporary.name))

    def tearDown(self):
        for callback in self.root.tk.call("after", "info"):
            self.root.after_cancel(callback)
        self.root.update_idletasks()
        self.root.destroy()
        self.temporary.cleanup()

    def test_only_start_button_begins_login_and_reentry_is_blocked(self):
        self.app.card.set(CARD)
        self.root.update_idletasks()
        self.assertIsNone(self.app.worker)
        self.assertIn("demo@example.com", self.app.account.get())
        self.app.start_button.invoke()
        worker = self.app.worker
        self.assertTrue(worker.started)
        self.assertTrue(self.app.busy)
        self.assertEqual(self.app.card.get(), CARD)
        self.app.start()
        self.assertIs(self.app.worker, worker)
        self.app.stop_button.invoke()
        self.assertTrue(worker.cancelled)

    def test_invalid_card_does_not_start_worker(self):
        self.app.card.set("invalid")
        self.app.start()
        self.assertIsNone(self.app.worker)
        self.assertEqual(str(self.app.start_button["state"]), "disabled")

    def test_github_link_opens_repository(self):
        from gettoken import desktop
        self.assertEqual(self.app.github_link.cget("text"),
                         desktop.GITHUB_URL.replace("https://", ""))
        self.assertEqual(str(self.app.github_link.cget("cursor")), "hand2")
        self.assertTrue(self.app.github_link.bind("<Button-1>"))
        with patch("gettoken.desktop.webbrowser.open") as opener:
            self.app.open_url(desktop.GITHUB_URL)
        opener.assert_called_once_with(desktop.GITHUB_URL, new=2)

    def test_multiline_input_updates_preview_without_starting(self):
        self.app.card_entry.insert("1.0", CARD + "\n" + CARD.replace("demo@", "second@"))
        self.root.update()
        self.assertEqual(len(self.app._validated_cards()), 2)
        self.assertIsNone(self.app.worker)

    def test_batch_runs_in_order_and_removes_only_saved_cards(self):
        second = CARD.replace("demo@", "second@")
        self.app.card.set("\n" + CARD + "\n\n" + second + "\n" + CARD)
        self.app.start()
        first_worker = self.app.worker
        self.assertEqual(first_worker.options["credentials"]["email"], "demo@example.com")
        output = Path(self.temporary.name) / "demo@example.com.txt"
        self.app.handle_event("result", {"raw": RAW, "path": str(output)})
        self.assertEqual(self.app._card_lines(), [second, CARD])
        self.assertIs(self.app.worker, first_worker)
        self.assertEqual(self.app.completed_list.get(0), "demo@example.com")
        self.app.handle_event("finished", None)
        self.assertTrue(self.app.busy)
        self.assertEqual(self.app.worker.options["credentials"]["email"], "second@example.com")
        self.app.handle_event("result", {"raw": RAW, "path": str(output.with_name("second@example.com.txt"))})
        self.app.handle_event("finished", None)
        self.assertEqual(self.app.worker.options["credentials"]["email"], "demo@example.com")
        self.app.handle_event("result", {"raw": RAW, "path": str(output.with_name("demo@example.com (2).txt"))})
        self.app.handle_event("finished", None)
        self.assertFalse(self.app.busy)
        self.assertEqual(self.app.card.get(), "")
        self.assertEqual(self.app.completed_list.size(), 3)
        self.assertEqual(self.app.status.get(), "全部完成")
        self.app.completed_list.selection_set(1)
        with patch("gettoken.desktop.os.startfile") as open_file:
            self.app.open_completed()
        open_file.assert_called_once_with(str(output.with_name("second@example.com.txt")))
        self.root.deiconify()
        self.root.update_idletasks()
        bounds = self.app.completed_list.bbox(0)
        with patch("gettoken.desktop.os.startfile") as open_file:
            self.app.completed_list.event_generate("<ButtonRelease-1>", x=10, y=bounds[1] + 2)
        open_file.assert_called_once_with(str(output))

    def test_failure_keeps_current_and_remaining_cards_for_retry(self):
        batch = CARD + "\n" + CARD.replace("demo@", "second@")
        self.app.card.set(batch)
        self.app.start()
        worker = self.app.worker
        self.app.handle_event("error", "保存失败")
        self.app.handle_event("finished", None)
        self.assertEqual(self.app.card.get(), batch)
        self.assertEqual(self.app.completed, [])
        self.assertFalse(self.app.busy)
        self.assertIs(self.app.worker, worker)
        self.app.start()
        self.assertEqual(self.app.worker.options["credentials"]["email"], "demo@example.com")

    def test_stop_after_result_does_not_start_next_card(self):
        second = CARD.replace("demo@", "second@")
        self.app.card.set(CARD + "\n" + second)
        self.app.start()
        worker = self.app.worker
        self.app.handle_event("result", {"raw": RAW, "path": str(Path(self.temporary.name) / "demo.txt")})
        self.app.stop()
        self.app.handle_event("finished", None)
        self.assertIs(self.app.worker, worker)
        self.assertFalse(self.app.busy)
        self.assertEqual(self.app.card.get(), second)
        self.assertEqual(len(self.app.completed), 1)

    def test_invalid_later_card_prevents_partial_batch_start(self):
        self.app.card.set(CARD + "\ninvalid")
        self.app.start()
        self.assertIsNone(self.app.worker)
        self.assertIn("第 2 项", self.app.hint.get())

    def test_missing_completed_file_shows_error(self):
        self.app.completed.append(("demo@example.com", Path(self.temporary.name) / "missing.txt"))
        self.app.completed_list.insert("end", "demo@example.com")
        self.app.completed_list.selection_set(0)
        with patch("gettoken.desktop.os.startfile", side_effect=FileNotFoundError):
            with patch("gettoken.desktop.messagebox.showerror") as error:
                self.app.open_completed()
        error.assert_called_once()

    def test_mail_format_override_is_passed_to_worker(self):
        seed_shaped_password = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
        self.app.card.set("demo@mail.com----mail-password----" + seed_shaped_password)
        self.assertEqual(self.app.card_format.get(), CARD_FORMATS["auto"])
        self.app.card_format.set(CARD_FORMATS["mail"])
        self.app.start_button.invoke()
        credentials = self.app.worker.options["credentials"]
        self.assertEqual(credentials["mail_password"], "mail-password")
        self.assertEqual(credentials["password"], seed_shaped_password)
        self.assertEqual(credentials["totp_secret"], "")
        self.assertEqual(str(self.app.format_select["state"]), "disabled")
        self.app.handle_event("finished", None)
        self.assertEqual(str(self.app.format_select["state"]), "readonly")

    def test_mail_first_format_with_totp_is_passed_to_worker(self):
        seed = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
        self.app.card.set("demo@mail.com----mail-password----chat-password----" + seed)
        self.app.card_format.set(CARD_FORMATS["mailtotp"])
        self.app.start_button.invoke()
        credentials = self.app.worker.options["credentials"]
        self.assertEqual(credentials["mail_password"], "mail-password")
        self.assertEqual(credentials["password"], "chat-password")
        self.assertEqual(credentials["totp_secret"], seed)
        self.app.handle_event("finished", None)

    def test_complete_response_display_copy_and_save_preserve_all_text(self):
        output = Path(self.temporary.name) / "saved.txt"
        self.app.handle_event("step", ("password", "正在输入密码"))
        self.assertEqual(self.app.step_index, 3)
        self.app.handle_event("result", {"raw": RAW, "path": str(output)})
        self.assertEqual(self.app.result_text.get("1.0", "end-1c"), RAW)
        with patch.object(self.root, "clipboard_clear") as clear:
            with patch.object(self.root, "clipboard_append") as append:
                self.app.copy_button.invoke()
                clear.assert_called_once()
                append.assert_called_once_with(RAW)
        with patch("gettoken.desktop.filedialog.asksaveasfilename", return_value=str(output)):
            self.app.save_button.invoke()
        self.assertEqual(output.read_bytes(), RAW.encode())
        self.assertEqual(self.app.status.get(), "已完成")

    def test_worker_events_are_drained_on_ui_thread(self):
        self.app.card.set(CARD)
        self.app.start()
        self.app.events.put(("step", ("manual", "请完成验证")))
        self.app.poll()
        self.assertEqual(self.app.status.get(), "需人工处理")
        self.app.events.put(("error", "测试失败信息"))
        self.app.events.put(("finished", None))
        self.app.poll()
        self.assertFalse(self.app.busy)
        self.assertEqual(self.app.status.get(), "提取失败")
        self.assertEqual(str(self.app.copy_button["state"]), "disabled")


class WorkerTests(unittest.TestCase):
    def test_success_saves_full_txt_and_reports_result(self):
        async def fake_login(*args, **kwargs):
            kwargs["on_step"]("extract", "正在提取")
            return {"rawText": RAW}
        with tempfile.TemporaryDirectory() as temporary:
            events = queue.Queue()
            worker = LoginWorker({"email": "demo@example.com"}, Path(temporary),
                                 Path(temporary) / "data", "msedge", events)
            with patch("gettoken.desktop_worker.run_login", side_effect=fake_login):
                worker.start()
                worker.thread.join(timeout=5)
            self.assertFalse(worker.thread.is_alive())
            items = list(events.queue)
            result = next(value for event, value in items if event == "result")
            self.assertEqual(Path(result["path"]).read_bytes(), RAW.encode())
            self.assertEqual(Path(result["path"]).name, "demo@example.com.txt")
            self.assertEqual(items[-1], ("finished", None))
            self.assertEqual(worker.credentials, {})

    def test_duplicate_email_does_not_overwrite_existing_txt(self):
        async def fake_login(*args, **kwargs):
            return {"rawText": RAW}
        with tempfile.TemporaryDirectory() as temporary:
            original = Path(temporary) / "demo@example.com.txt"
            original.write_text("old token", encoding="utf-8")
            events = queue.Queue()
            worker = LoginWorker({"email": "demo@example.com"}, Path(temporary),
                                 Path(temporary) / "data", "msedge", events)
            with patch("gettoken.desktop_worker.run_login", side_effect=fake_login):
                worker.start()
                worker.thread.join(timeout=5)
            result = next(value for event, value in list(events.queue) if event == "result")
            self.assertEqual(Path(result["path"]).name, "demo@example.com (2).txt")
            self.assertEqual(Path(result["path"]).read_bytes(), RAW.encode())
            self.assertEqual(original.read_text(), "old token")

    def test_save_failure_emits_no_result(self):
        async def fake_login(*args, **kwargs):
            return {"rawText": RAW}
        with tempfile.TemporaryDirectory() as temporary:
            events = queue.Queue()
            worker = LoginWorker({"email": "demo@example.com"}, Path(temporary),
                                 Path(temporary) / "data", "msedge", events)
            with patch("gettoken.desktop_worker.run_login", side_effect=fake_login):
                with patch("gettoken.desktop_worker.atomic_write", side_effect=PermissionError):
                    worker.start()
                    worker.thread.join(timeout=5)
            self.assertEqual([event for event, _ in list(events.queue)], ["error", "finished"])

    def test_cancel_interrupts_running_task_without_output(self):
        started = threading.Event()
        async def fake_login(*args, **kwargs):
            started.set()
            await asyncio.sleep(60)
        with tempfile.TemporaryDirectory() as temporary:
            events = queue.Queue()
            worker = LoginWorker({"email": "demo@example.com"}, Path(temporary),
                                 Path(temporary) / "data", "msedge", events)
            with patch("gettoken.desktop_worker.run_login", side_effect=fake_login):
                worker.start()
                self.assertTrue(started.wait(timeout=3))
                worker.cancel()
                worker.thread.join(timeout=5)
            self.assertFalse(worker.thread.is_alive())
            self.assertIn("cancelled", [event for event, _ in list(events.queue)])
            self.assertEqual(list(Path(temporary).glob("*.txt")), [])


if __name__ == "__main__":
    unittest.main()
