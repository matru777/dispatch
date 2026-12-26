import asyncio
import signal
from contextlib import contextmanager


async def wait_for_stop(stop: asyncio.Event, seconds: float) -> None:
    try:
        await asyncio.wait_for(stop.wait(), seconds)
    except TimeoutError:
        pass


@contextmanager
def stop_on_signals():
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()

    def request_stop(_number, _frame):
        loop.call_soon_threadsafe(stop.set)

    previous = {number: signal.signal(number, request_stop) for number in (signal.SIGINT, signal.SIGTERM)}
    try:
        yield stop
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
