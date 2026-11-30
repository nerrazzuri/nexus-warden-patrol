"""1.1-4 远程喊话(按住说话)+ 听回话:跟站点之间搬录音(设计 ``docs/1.1-4-远程喊话-设计.md``)。

- **按住说话**:保安在 App / 网页上按住说话、松开,录音存在站点;站点发喇叭命令 ``clip =
  talk:<编号>``。这里从狗专用口(mTLS,跟拉地图同一套证书)``GET /talk/<编号>`` 拉下来,用 ffmpeg 转成
  48 kHz 双声道 s16 的 wav(跟英文合成同一个格式,竞品 dmix、自己的声卡都放得了),交给 HAL 放。
- **听回话**:站点发 ``mic`` 命令(带编号、最多 20 秒);HAL 录一段 wav,这里 ``POST /talk/<编号>`` 传回
  站点。

录音只在这台机器人上留到放完(``work`` 目录里最多留 :data:`KEEP` 个,老的删掉)。
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import http.client
import logging
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

TALK_ID = re.compile(r"^talk:([0-9a-f]{16})$")
#: 站点给的录音最多多大(字节)。
MAX_BYTES = 2 * 1024 * 1024
KEEP = 20
#: 外审 1.1 第 2 轮后第 3 轮 #7:转出来的最多放多久(按住说话最多 30 秒,前后各垫 0.3 秒)、
#: 一段最大多少字节(48 kHz 双声道 s16),缓存一共最多多少字节。压得很小的长录音不许撑满磁盘
MAX_PLAY_S = 31.0
MAX_OUT_BYTES = int(MAX_PLAY_S * 48000 * 2 * 2) + 4096
KEEP_BYTES = 64 * 1024 * 1024
TIMEOUT_S = 20.0
CONVERT_TIMEOUT_S = 20.0
#: 外审 1.1 第 18 轮 #1:拉一段录音整个最多多久(秒);站点一点一点慢慢给也拦得住。
FETCH_S = 60.0
#: 拉录音的线程掐不断(喇叭准备到点不等了,线程还在):同时最多几个,满了的直接算拉不了。
MAX_FETCH_HUNG = 2


class TalkError(RuntimeError):
    pass


class TalkLink:
    def __init__(self, base_url: str, ssl_context: Any, work: Path, *,
                 ffmpeg: str = "ffmpeg") -> None:
        self.base = base_url.rstrip("/")
        self.ctx = ssl_context
        self.work = Path(work)
        self.ffmpeg = ffmpeg
        self._slots = threading.BoundedSemaphore(MAX_FETCH_HUNG)
        # 外审 1.1 第 19 轮 #1:拉录音用自己的线程池(跟名额一样多,不排队);名额等线程真完了
        # (或者排队的被取消掉了)才还,还且只还一次
        self._pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=MAX_FETCH_HUNG, thread_name_prefix="talk-fetch")

    def _get(self, tid: str) -> bytes:
        req = urllib.request.Request(f"{self.base}/talk/{tid}")
        dl = time.monotonic() + FETCH_S
        try:
            with urllib.request.urlopen(req, context=self.ctx, timeout=TIMEOUT_S) as r:
                # 外审 1.1 第 19 轮 #2:站点一定给长度;没给、太大的不拉,拉短了不收
                try:
                    want = int(r.headers.get("Content-Length", ""))
                except ValueError:
                    raise TalkError("站点没说这段录音多长") from None
                if want < 0 or want > MAX_BYTES:
                    raise TalkError("录音太大")
                buf = bytearray()
                while len(buf) <= MAX_BYTES:
                    if time.monotonic() > dl:
                        raise TalkError(f"拉录音超过 {FETCH_S:g} 秒还没拉完")
                    chunk = r.read1(64 * 1024)
                    if not chunk:
                        break
                    buf += chunk
                data = bytes(buf)
        except urllib.error.HTTPError as exc:
            raise TalkError(f"站点不给这段录音(HTTP {exc.code})") from exc
        except (urllib.error.URLError, OSError, TimeoutError, http.client.HTTPException) as exc:
            raise TalkError(f"连不上站点拉录音:{exc}") from exc
        if len(data) > MAX_BYTES:
            raise TalkError("录音太大")
        if len(data) != want:                   # 半截的喊话不放:后半句可能是关键的
            raise TalkError(f"录音没拉完(连接中途断了,{len(data)}/{want} 字节)")
        return data

    def _post(self, tid: str, data: bytes) -> None:
        req = urllib.request.Request(f"{self.base}/talk/{tid}", data=data, method="POST",
                                     headers={"Content-Type": "audio/wav"})
        try:
            with urllib.request.urlopen(req, context=self.ctx, timeout=TIMEOUT_S) as r:
                r.read(1024)
        except urllib.error.HTTPError as exc:
            raise TalkError(f"站点不收回话(HTTP {exc.code})") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise TalkError(f"连不上站点传回话:{exc}") from exc

    async def fetch(self, clip: str) -> Path:
        """``talk:<编号>`` → 转好的 wav 路径。"""
        m = TALK_ID.match(clip)
        if m is None:
            raise TalkError(f"不是站点的录音:{clip!r}")
        tid = m.group(1)
        self.work.mkdir(parents=True, exist_ok=True)
        out = self.work / f"talk-{tid}.wav"
        if out.is_file():
            return out
        if not self._slots.acquire(blocking=False):
            raise TalkError("前面拉的录音还卡着,这段先不拉")

        try:
            cf = self._pool.submit(self._get, tid)
        except BaseException:
            self._slots.release()
            raise
        cf.add_done_callback(lambda _f: self._slots.release())
        raw = await asyncio.wrap_future(cf)     # 这边被取消:排队的跟着取消,在跑的跑完再还名额
        src = self.work / f"talk-{tid}.src"
        part = self.work / f"talk-{tid}.part.wav"      # 转成了才改名:半截的不当成放得了的
        ok = False
        try:
            src.write_bytes(raw)                # 扫一遍 1.1:写到一半盘满了,.src 也在 finally 里删
            try:
                proc = await asyncio.create_subprocess_exec(
                    self.ffmpeg, "-nostdin", "-y", "-loglevel", "error", "-i", str(src),
                    "-af", "adelay=300|300,apad=pad_dur=0.3", "-ar", "48000", "-ac", "2",
                    "-sample_fmt", "s16", "-t", f"{MAX_PLAY_S:g}", "-fs", str(MAX_OUT_BYTES),
                    str(part),
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
            except OSError as exc:
                raise TalkError(f"ffmpeg 起不来:{exc}") from exc
            try:
                _, err = await asyncio.wait_for(proc.communicate(), CONVERT_TIMEOUT_S)
            except asyncio.TimeoutError as exc:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                with contextlib.suppress(Exception):
                    await proc.wait()
                raise TalkError("录音转码超时") from exc
            except asyncio.CancelledError:
                # 外审 1.1 第 18 轮 #1:喇叭准备到点取消了:ffmpeg 一起停
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                raise
            if proc.returncode != 0 or not part.is_file():
                raise TalkError("录音转码失败:" + (err or b"").decode("utf-8", "replace")[:150])
            if part.stat().st_size > MAX_OUT_BYTES:
                raise TalkError("录音转出来太大")
            part.replace(out)
            ok = True
        finally:
            with contextlib.suppress(OSError):
                src.unlink()
            if not ok:
                with contextlib.suppress(OSError):
                    part.unlink()
        self._prune()
        return out

    async def upload(self, clip: str, data: bytes) -> None:
        m = TALK_ID.match(clip)
        if m is None:
            raise TalkError(f"不是站点的录音编号:{clip!r}")
        if not data:
            raise TalkError("没录到声音")
        await asyncio.to_thread(self._post, m.group(1), data[:MAX_BYTES])

    def _prune(self) -> None:
        files = sorted(self.work.glob("talk-*.wav"), key=lambda f: f.stat().st_mtime,
                       reverse=True)
        total = 0
        for i, f in enumerate(files):
            with contextlib.suppress(OSError):
                total += f.stat().st_size
                if i >= KEEP or (i > 0 and total > KEEP_BYTES):
                    f.unlink()
