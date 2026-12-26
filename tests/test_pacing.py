import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from gettoken.browser import fill_field, submit, wait_after_action


class PacingTests(unittest.IsolatedAsyncioTestCase):
    async def test_each_wait_samples_an_independent_duration(self):
        with patch("gettoken.browser.random.uniform", side_effect=[2.0, 6.0, 4.6]) as sample:
            with patch("gettoken.browser.asyncio.sleep", new_callable=AsyncMock) as sleep:
                for _ in range(3):
                    await wait_after_action()
        self.assertEqual([call.args for call in sample.call_args_list], [(2, 6)] * 3)
        self.assertEqual([call.args[0] for call in sleep.await_args_list], [2.0, 6.0, 4.6])

    async def test_form_cannot_submit_before_input_wait_finishes(self):
        import asyncio
        events = []
        waiting = asyncio.Event()
        release = asyncio.Event()
        field = AsyncMock()
        field.fill.side_effect = lambda *args, **kwargs: events.append("filled")
        field.press.side_effect = lambda *args, **kwargs: events.append("submitted")

        async def pause():
            events.append("waiting")
            waiting.set()
            await release.wait()

        async def workflow():
            await fill_field(field, "fake-input")
            # No submit button: submit must pace the Enter fallback as well.
            field.locator = lambda _: AsyncMock(count=AsyncMock(return_value=0))
            page = MagicMock()
            with patch("gettoken.browser.visible", return_value=None):
                await submit(page, field)

        with patch("gettoken.browser.wait_after_action", side_effect=pause):
            task = asyncio.create_task(workflow())
            try:
                await asyncio.wait_for(waiting.wait(), timeout=2)
                self.assertEqual(events, ["filled", "waiting"])
                self.assertFalse(task.done())
                release.set()
                await asyncio.wait_for(task, timeout=2)
                self.assertEqual(events, ["filled", "waiting", "submitted", "waiting"])
            finally:
                if not task.done():
                    task.cancel()
                    try:
                        await task
                    except asyncio.CancelledError:
                        pass


if __name__ == "__main__":
    unittest.main()
