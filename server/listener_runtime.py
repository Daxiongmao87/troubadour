"""Supervise approved receiver processes in their account sandbox only."""
import asyncio
import json
import time

from . import config


async def launch(manager, uid):
    await asyncio.to_thread(manager.ensure, uid)
    return await asyncio.create_subprocess_exec(
        "docker", "exec", "-i", "--user", "root", manager._container(uid),
        "/usr/local/bin/troubadour-listener", stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)


class Listeners:
    def __init__(self, runtime):
        self.runtime = runtime
        self.store = runtime.store
        self.live = {}

    async def sync(self):
        wanted = await asyncio.to_thread(self.store.listener_sources)
        for tid in self.live.keys() - wanted.keys():
            task = self.live.pop(tid)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        for tid, source in wanted.items():
            if tid in self.live and not self.live[tid].done():
                continue
            if source['retry_at'] <= time.time():
                self.live[tid] = asyncio.create_task(self.run(source))

    async def run(self, source):
        tid, uid = source['id'], source['user_id']
        proc = None
        try:
            proc = await launch(self.runtime.engine.manager, uid)
            await self.runtime.bind(uid)
            # Re-check after a possibly slow container start.
            if tid not in await asyncio.to_thread(self.store.listener_sources):
                return
            spec = {k: source[k] for k in ('mode', 'url', 'id', 'interval')}
            spec['budget'] = self.runtime.policy.payload_bytes
            spec['timeout'] = config.EVENT_HTTP_TIMEOUT_S
            proc.stdin.write((json.dumps(spec) + '\n').encode())
            await proc.stdin.drain()
            await asyncio.to_thread(self.store.listener_log, tid, 'started')
            returncode = await proc.wait()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - log only lifecycle, never input
            returncode = None
        finally:
            if proc:
                proc.stdin.close()
                await proc.wait()
        if returncode == 2:
            state = 'rejected'
        elif returncode == 0:
            state = 'closed'
        else:
            state = 'disconnected'
        await asyncio.to_thread(self.store.listener_log, tid, state, config.CRON_TICK_S)

    async def close(self):
        for task in self.live.values():
            task.cancel()
        await asyncio.gather(*self.live.values(), return_exceptions=True)
        self.live.clear()
