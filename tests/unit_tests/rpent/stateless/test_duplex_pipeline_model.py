# Copyright 2026 The RPent Authors.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Explore the orders in which an episode and a speculative launch can interleave.

``tests/formal/speculation.tla`` proves two rules for a model of
``InterTurnSpeculator``. This file checks the same rules on the real class:

- ``CommitsFreshPlan``: a turn runs only the plan made during the turn before it.
- ``NoOrphanStream``: every open speculative stream can still be cancelled.

A launch renders its prompt on another thread. The test holds that thread inside
``build_prompt`` and releases it as a separate step, so each run has one fixed
order and a failure replays exactly.
"""

import http.client
import threading
from collections.abc import Callable
from typing import Any

from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import (
    RuleBasedStateMachine,
    initialize,
    invariant,
    precondition,
    rule,
)

from rpent.stateless.duplex_pipeline import InterTurnSpeculator, SpeculativeTurnHandle
from rpent.stateless.duplex_stream import StreamingApiStatelessBackend
from rpent.utils.telemetry import SessionClock

_ACT = {"result": {"state": {"observation_id": "obs"}}}
_FAILED_ACT = {"error": "boom"}


class _OpenEndedBackend(StreamingApiStatelessBackend):
    """The real backend with a model that streams until it is cancelled."""

    def __init__(self) -> None:
        super().__init__(base_url="http://127.0.0.1:1", model_name="m", no_images=True)
        self.handles: list[SpeculativeTurnHandle] = []

    def start_speculative_turn(self, **kwargs: Any) -> SpeculativeTurnHandle:
        handle = super().start_speculative_turn(**kwargs)
        self.handles.append(handle)
        return handle

    def _open_response(
        self,
        body_bytes: bytes,
        headers: dict[str, str],
        timeout_s: float,
        abort_ev: threading.Event,
        on_conn: Callable[[http.client.HTTPConnection], None] | None,
    ) -> tuple[http.client.HTTPConnection, None]:
        del body_bytes, headers, timeout_s, on_conn
        abort_ev.wait()
        return http.client.HTTPConnection("127.0.0.1", 1), None


class _Launch:
    """A launch thread that stops while it renders the prompt."""

    def __init__(self, target: Callable[["_Launch"], None]) -> None:
        self._settled = threading.Event()
        self._resume = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(target,), daemon=True)
        self.rendering = False
        self._thread.start()
        assert self._settled.wait(5.0), "the launch neither rendered nor returned"

    def _run(self, target: Callable[["_Launch"], None]) -> None:
        target(self)
        self._settled.set()

    def hold(self) -> None:
        self.rendering = True
        self._settled.set()
        assert self._resume.wait(5.0), "the test never released the launch"

    def release(self) -> None:
        self._resume.set()
        self._thread.join(5.0)
        assert not self._thread.is_alive()


class SpeculationMachine(RuleBasedStateMachine):
    """Run turns against one speculator while launches pause and resume."""

    def __init__(self) -> None:
        super().__init__()
        self.backend = _OpenEndedBackend()
        self.speculator = InterTurnSpeculator(self.backend)
        self.clock = SessionClock()
        self.turn = 0
        self.attempt = 0
        self.running = self.stream_done = False
        self.held: list[_Launch] = []
        self.committed: list[SpeculativeTurnHandle] = []

    @initialize()
    def first_turn(self) -> None:
        self._begin(next_turn=True)

    def _begin(self, *, next_turn: bool) -> None:
        self.turn += next_turn
        self.attempt += 1
        self.running, self.stream_done = True, False
        attempt = self.attempt

        def build_prompt(*_: Any) -> str:
            self.launching.hold()
            return f"attempt {attempt}"

        self.speculator.begin_turn(
            turn=self.turn,
            cell_index=self.turn,
            base_state={"observation_id": f"obs_{attempt}"},
            base_images=[],
            system_prompt="",
            active_alerts_count=0,
            build_prompt=build_prompt,
            clock=self.clock,
            can_speculate=True,
            attempt_timeout_s=None,
        )

    @precondition(lambda self: self.running and not self.stream_done)
    @rule()
    def stream_done_starts_a_launch(self) -> None:
        self.stream_done = True

        def launch(thread: _Launch) -> None:
            self.launching = thread
            self.speculator.on_stream_done("robo.observe()", "completed", False, 0.0)

        thread = _Launch(launch)
        if thread.rendering:
            self.held.append(thread)

    @precondition(lambda self: self.held)
    @rule(data=st.data())
    def launch_publishes(self, data: st.DataObject) -> None:
        index = data.draw(st.integers(0, len(self.held) - 1))
        self.held.pop(index).release()

    @precondition(lambda self: self.running)
    @rule(failed=st.booleans())
    def act_completes(self, failed: bool) -> None:
        self.speculator.on_act_completed(
            _FAILED_ACT if failed else _ACT, lambda: ([], [])
        )

    @precondition(lambda self: self.running and self.stream_done)
    @rule(aborted=st.booleans())
    def turn_ends(self, aborted: bool) -> None:
        self.running = False
        self.speculator.finish_turn_exec(
            plan_elapsed_s=0.0, exec_elapsed_s=0.0, aborted=aborted, verdict=None
        )
        if aborted:
            self._begin(next_turn=False)

    @precondition(lambda self: not self.running)
    @rule(new_alert=st.booleans())
    def next_turn_begins(self, new_alert: bool) -> None:
        handle, _, _ = self.speculator.pop_and_validate(
            current_alerts_count=int(new_alert),
            turn_k_cell_meta={},
            turn_k_cell_calls=[],
            turn_k_verdict=None,
            turn_k_execution_certain=True,
            turn_k_exec_done_t=0.0,
        )
        if handle is not None:
            self.committed.append(handle)
            assert handle.user_text == f"attempt {self.attempt}", "CommitsFreshPlan"
            assert handle.turn == self.turn + 1, "CommitsFreshPlan"
        self._begin(next_turn=True)

    @invariant()
    def no_orphan_stream(self) -> None:
        still_open = [
            handle
            for handle in self.backend.handles
            if not handle.abort_event.is_set() and handle not in self.committed
        ]
        assert len(still_open) <= 1, "NoOrphanStream"

    def teardown(self) -> None:
        # A launch that is still building its prompt must notice the close.
        self.speculator.close()
        for thread in self.held:
            thread.release()
        left = [h for h in self.backend.handles if not h.abort_event.is_set()]
        for handle in left:
            handle.cancel()
        assert set(left) <= set(self.committed), "NoOrphanStream after close"


TestSpeculation = SpeculationMachine.TestCase
TestSpeculation.settings = settings(stateful_step_count=20)
