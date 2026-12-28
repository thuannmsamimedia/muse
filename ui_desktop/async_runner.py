from __future__ import annotations

import asyncio
import concurrent.futures
import threading
from typing import Any, Callable, Coroutine

from PySide6.QtCore import QObject, Signal


class _CallbackDispatcher(QObject):
    completed = Signal(object, object, object)  # (callback, result, error)

    def __init__(self) -> None:
        super().__init__()
        self.completed.connect(self._invoke)

    @staticmethod
    def _invoke(
        callbacks: tuple[Callable[[Any], None] | None, Callable[[BaseException], None] | None],
        result: Any,
        error: BaseException | None,
    ) -> None:
        on_ok, on_err = callbacks
        if error is not None:
            if on_err is not None:
                on_err(error)
        elif on_ok is not None:
            on_ok(result)


class AsyncioEngineRunner:
    """
    Runs a dedicated background asyncio event loop for StudioContext, VpnManager,
    HMA SOCKS5h bridge, and JobScheduler while delivering results safely onto the Qt main thread.
    """

    def __init__(self) -> None:
        self._dispatcher = _CallbackDispatcher()
        self._ready = threading.Event()
        self.loop: asyncio.AbstractEventLoop | None = None
        self._thread = threading.Thread(
            target=self._thread_main,
            name="MuseAsyncioEngine",
            daemon=True,
        )
        self._thread.start()
        self._ready.wait(timeout=10.0)

    def _thread_main(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self.loop = loop
        self._ready.set()
        try:
            loop.run_forever()
        finally:
            pending = asyncio.all_tasks(loop)
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            loop.close()

    def submit(
        self,
        coro: Coroutine[Any, Any, Any],
        *,
        on_success: Callable[[Any], None] | None = None,
        on_error: Callable[[BaseException], None] | None = None,
    ) -> concurrent.futures.Future[Any]:
        if self.loop is None or not self.loop.is_running():
            raise RuntimeError("AsyncioEngineRunner loop is not running")

        fut = asyncio.run_coroutine_threadsafe(coro, self.loop)

        def _done(done_fut: concurrent.futures.Future[Any]) -> None:
            try:
                res = done_fut.result()
                self._dispatcher.completed.emit((on_success, on_error), res, None)
            except BaseException as exc:
                self._dispatcher.completed.emit((on_success, on_error), None, exc)

        fut.add_done_callback(_done)
        return fut

    def run_blocking(self, coro: Coroutine[Any, Any, Any], timeout: float = 15.0) -> Any:
        if self.loop is None or not self.loop.is_running():
            return None
        fut = asyncio.run_coroutine_threadsafe(coro, self.loop)
        return fut.result(timeout=timeout)

    def stop(self) -> None:
        if self.loop is not None and self.loop.is_running():
            self.loop.call_soon_threadsafe(self.loop.stop)
        if self._thread.is_alive():
            self._thread.join(timeout=5.0)
