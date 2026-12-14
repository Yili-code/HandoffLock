"""Effect barrier: closes the in-process window between the last check and the effect.

Gateways hold the *shared* side from their final policy check until the effect
has run (recheck, nonce consumption, handler call). Every change that can turn
an allow into a deny (activating or revoking a policy, enabling or disabling a
registry entry) holds the *exclusive* side. So a change either completes before
an effect's final check, and that check sees it, or it waits until the effects
already past their check have finished. A change that has returned is never
followed by an effect decided under the old state.

Writers are preferred: once a change is waiting, new effects wait behind it,
so a stream of effects cannot starve a revocation.

Code holding the shared side (a tool handler) cannot revoke a policy or change
the registry: that would wait for itself, so it raises RuntimeError instead.
Taking the shared side again on the same thread does not wait.
"""

from contextlib import contextmanager
from threading import Condition, Lock, get_ident, local


class EffectBarrier:
    def __init__(self):
        self._cond = Condition(Lock())
        self._readers = 0
        self._writer = None
        self._writer_depth = 0
        self._writers_waiting = 0
        self._mine = local()

    def _held(self):
        return getattr(self._mine, "shared", 0)

    @contextmanager
    def shared(self):
        with self._cond:
            if self._writer == get_ident():
                # The writer itself evaluates (e.g. activation helpers); already exclusive.
                reentrant = True
            else:
                reentrant = False
                # A thread already inside an effect must not queue behind a writer
                # that is itself waiting for that effect to finish.
                while (self._writer is not None or self._writers_waiting) and not self._held():
                    self._cond.wait()
                self._readers += 1
        self._mine.shared = self._held() + 1
        try:
            yield
        finally:
            self._mine.shared -= 1
            if not reentrant:
                with self._cond:
                    self._readers -= 1
                    if self._readers == 0:
                        self._cond.notify_all()

    @contextmanager
    def exclusive(self):
        me = get_ident()
        if self._held():
            raise RuntimeError("a policy or registry change from inside an effect would wait for itself")
        with self._cond:
            if self._writer == me:
                self._writer_depth += 1
            else:
                self._writers_waiting += 1
                while self._writer is not None or self._readers:
                    self._cond.wait()
                self._writers_waiting -= 1
                self._writer, self._writer_depth = me, 1
        try:
            yield
        finally:
            with self._cond:
                self._writer_depth -= 1
                if self._writer_depth == 0:
                    self._writer = None
                    self._cond.notify_all()

    @property
    def busy(self) -> bool:
        """True while any effect or change holds the barrier (for tests and the UI)."""
        with self._cond:
            return bool(self._readers or self._writer)
