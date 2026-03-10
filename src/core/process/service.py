from __future__ import annotations

import logging
import multiprocessing as mp
from typing import Callable, Iterable

logger = logging.getLogger(__name__)


class SubprocessService:
    """Small helper that standardizes spawning and stopping background processes."""

    def __init__(
        self,
        name: str,
        target: Callable[..., None],
        args: Iterable[object] = (),
        *,
        daemon: bool = True,
    ) -> None:
        self._name = name
        self._target = target
        self._args = tuple(args)
        self._daemon = daemon
        self._process: mp.Process | None = None

    @property
    def process(self) -> mp.Process | None:
        return self._process

    def start(self) -> None:
        if self._process and self._process.is_alive():
            logger.debug("Subprocess %s already running", self._name)
            return
        proc = mp.Process(
            name=self._name, target=self._target, args=self._args, daemon=self._daemon
        )
        proc.start()
        self._process = proc
        logger.debug("Subprocess %s started (pid=%s)", self._name, proc.pid)

    def stop(self, timeout: float = 5.0) -> None:
        proc = self._process
        if not proc:
            return
        proc.join(timeout=timeout)
        if proc.is_alive():
            logger.warning("Subprocess %s did not exit in %.1fs; terminating", self._name, timeout)
            proc.terminate()
            proc.join(timeout=timeout)
        logger.debug("Subprocess %s stopped", self._name)
        self._process = None
