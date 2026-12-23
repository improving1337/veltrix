"""Run blocking file writes without releasing the caller's lock on cancellation."""
import asyncio


async def write_in_thread(write, *args):
    # Cancelling to_thread does not stop the OS write. Keep the enclosing
    # state lock until it finishes so an older file cannot replace a newer one.
    task = asyncio.create_task(asyncio.to_thread(write, *args))
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise
