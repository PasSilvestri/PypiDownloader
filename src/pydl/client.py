import io
import sys
import time
import asyncio
import logging
from typing import Optional
from contextlib import asynccontextmanager
import httpx

from .exceptions import NetworkError

logger = logging.getLogger("pydl")

class HttpClient:
    """Manages async and sync HTTP sessions with connection pooling, timeouts, and backoff retries.
    
    Issue #20: Concurrency semaphore removed from HttpClient. Concurrency control
    is centralized in the downloader/resolver to avoid unpredictable dual-semaphore behavior.
    """
    def __init__(self, max_connections: int = 100, enable_http2: bool = True,
                 verify: bool = True, proxy: Optional[str] = None,
                 auth: Optional[httpx.Auth] = None):
        # HTTP/2 can be unstable on Windows httpcore implementation, so enable only if not win32
        self.enable_http2 = enable_http2 and sys.platform != "win32"
        self.limits = httpx.Limits(
            max_connections=max_connections,
            max_keepalive_connections=min(20, max_connections),
            keepalive_expiry=5.0
        )

        # Build transport/client kwargs
        transport_kwargs = {"retries": 5, "http2": self.enable_http2, "verify": verify}
        client_kwargs = {
            "timeout": 30.0,
            "limits": self.limits,
            "follow_redirects": True,
        }
        if proxy:
            client_kwargs["proxy"] = proxy
        if auth:
            client_kwargs["auth"] = auth

        self.transport_async = httpx.AsyncHTTPTransport(**transport_kwargs)
        self.async_client = httpx.AsyncClient(
            transport=self.transport_async,
            **client_kwargs
        )
        self.transport_sync = httpx.HTTPTransport(**transport_kwargs)
        self.sync_client = httpx.Client(
            transport=self.transport_sync,
            **client_kwargs
        )

    async def request_async(self, method: str, url: str, max_retries: int = 5, initial_backoff: float = 0.5, **kwargs) -> httpx.Response:
        """Issue #6 fix: Semaphore removed, backoff sleep no longer blocks concurrency slots."""
        backoff = initial_backoff
        for attempt in range(max_retries):
            try:
                res = await self.async_client.request(method, url, **kwargs)
                if res.status_code == 429 or 500 <= res.status_code < 600:
                    if attempt == max_retries - 1:
                        return res
                    await asyncio.sleep(backoff)
                    backoff *= 2
                    continue
                return res
            except (httpx.HTTPError, httpx.NetworkError, httpx.TimeoutException) as e:
                if attempt == max_retries - 1:
                    raise NetworkError(url, cause=e) from e
                await asyncio.sleep(backoff)
                backoff *= 2
        raise NetworkError(url)

    @asynccontextmanager
    async def stream_async(self, method: str, url: str, max_retries: int = 5, initial_backoff: float = 0.5, **kwargs):
        """Issue #6: Semaphore removed.
        Issue #7: Streaming errors from the caller's async-with body are now caught and retried.
        """
        backoff = initial_backoff
        last_exc = None
        for attempt in range(max_retries):
            try:
                async with self.async_client.stream(method, url, **kwargs) as res:
                    if res.status_code == 429 or 500 <= res.status_code < 600:
                        if attempt == max_retries - 1:
                            yield res
                            return
                        await asyncio.sleep(backoff)
                        backoff *= 2
                        continue
                    yield res
                    return  # Successful — caller consumed the stream without error
            except (httpx.HTTPError, httpx.NetworkError, httpx.TimeoutException) as e:
                last_exc = e
                if attempt == max_retries - 1:
                    raise NetworkError(url, cause=e) from e
                await asyncio.sleep(backoff)
                backoff *= 2
            except Exception as e:
                # Issue #7: Catch streaming errors raised within the caller's `async with` body
                # (e.g. chunk read failures) and feed them into the retry loop
                last_exc = e
                if attempt == max_retries - 1:
                    raise
                logger.debug(f"Streaming error on attempt {attempt + 1}/{max_retries} for {url}: {e}")
                await asyncio.sleep(backoff)
                backoff *= 2

        if last_exc:
            raise NetworkError(url, cause=last_exc) from last_exc

    def request_sync(self, method: str, url: str, max_retries: int = 5, initial_backoff: float = 0.5, **kwargs) -> httpx.Response:
        backoff = initial_backoff
        for attempt in range(max_retries):
            try:
                res = self.sync_client.request(method, url, **kwargs)
                if res.status_code == 429 or 500 <= res.status_code < 600:
                    if attempt == max_retries - 1:
                        return res
                    time.sleep(backoff)
                    backoff *= 2
                    continue
                return res
            except (httpx.HTTPError, httpx.NetworkError, httpx.TimeoutException) as e:
                if attempt == max_retries - 1:
                    raise NetworkError(url, cause=e) from e
                time.sleep(backoff)
                backoff *= 2
        raise NetworkError(url)

    async def close(self):
        await self.async_client.aclose()
        self.sync_client.close()


class RemoteFileWrapper(io.RawIOBase):
    """
    Simulates a local seekable file wrapper via httpx.Client.
    Allows zipfile to arbitrarily seek and parse headers via Byte-Range requests.
    """
    def __init__(self, http_client: HttpClient, url: str, content_length: int):
        self.http_client = http_client
        self.url = url
        self.length = content_length
        self.pos = 0

    def readable(self): return True
    def seekable(self): return True

    def seek(self, offset, whence=io.SEEK_SET):
        if whence == io.SEEK_SET:
            self.pos = offset
        elif whence == io.SEEK_CUR:
            self.pos += offset
        elif whence == io.SEEK_END:
            self.pos = self.length + offset
        return self.pos

    def tell(self):
        return self.pos

    def readinto(self, b):
        if self.pos >= self.length:
            return 0
        size = len(b)
        if self.pos + size > self.length:
            size = self.length - self.pos

        headers = {"Range": f"bytes={self.pos}-{self.pos + size - 1}"}
        try:
            res = self.http_client.request_sync("GET", self.url, headers=headers, timeout=10.0)
            if res.status_code == 206:
                data = res.content
                b[:len(data)] = data
                self.pos += len(data)
                return len(data)
            elif res.status_code == 416:
                logger.debug(f"416 Range Not Satisfiable for {self.url} at pos {self.pos}")
                return 0
            elif res.status_code == 200:
                logger.debug(f"Server returned 200 OK instead of 206 Partial Content for {self.url}")
                data = res.content[self.pos : self.pos + size]
                b[:len(data)] = data
                self.pos += len(data)
                return len(data)
        except Exception as e:
            logger.debug(f"Byte-Range read failed at pos {self.pos}: {e}")
        return 0
