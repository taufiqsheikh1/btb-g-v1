import time
import threading

_DEFAULT_RATE = 8.0

class TokenBucket:
    def __init__(self, rate=_DEFAULT_RATE, burst=None):
        self._rate = rate
        self._burst = burst or int(rate)
        self._tokens = float(self._burst)
        self._last = time.monotonic()
        self._lock = threading.Lock()

    def set_rate(self, rate):
        with self._lock:
            self._rate = rate

    def acquire(self, count=1):
        while True:
            wait = self._try_acquire(count)
            if wait <= 0:
                return
            time.sleep(wait)

    def _try_acquire(self, count):
        with self._lock:
            now = time.monotonic()
            elapsed = now - self._last
            self._tokens = min(self._burst, self._tokens + elapsed * self._rate)
            self._last = now
            if self._tokens >= count:
                self._tokens -= count
                return 0.0
            need = count - self._tokens
            return need / self._rate

bucket = TokenBucket()

def acquire(count=1):
    bucket.acquire(count)
