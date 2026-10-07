"""对话请求的协作停止信号。

同步 Provider 的在途调用无法强行撤回；停止信号在下一次调用、工具执行和产物
落库前检查。登记保留一小时，既覆盖取消先于请求到达，也避免重复请求重放。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field


@dataclass
class ChatTurn:
    session_id: str
    cancel: threading.Event = field(default_factory=threading.Event)
    started: bool = False
    finished: bool = False
    touched_at: float = field(default_factory=time.monotonic)


class ChatTurnControl:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._turns: dict[str, ChatTurn] = {}

    def begin(self, session_id: str, turn_id: str) -> ChatTurn:
        with self._lock:
            self._prune()
            turn = self._turns.setdefault(turn_id, ChatTurn(session_id))
            if turn.session_id != session_id or turn.started:
                raise ValueError("这次对话请求已经提交，请等待原请求结束后再发送。")
            turn.started = True
            turn.touched_at = time.monotonic()
            return turn

    def request_cancel(self, session_id: str, turn_id: str) -> str:
        with self._lock:
            self._prune()
            turn = self._turns.setdefault(turn_id, ChatTurn(session_id))
            if turn.session_id != session_id:
                raise ValueError("这次请求不属于当前会话，无法停止。")
            if turn.finished:
                return "completed"
            turn.cancel.set()
            turn.touched_at = time.monotonic()
            return "cancelling"

    def finish(self, turn_id: str) -> None:
        with self._lock:
            turn = self._turns.get(turn_id)
            if turn is not None:
                turn.finished = True
                turn.touched_at = time.monotonic()

    def is_running(self, turn_id: str) -> bool:
        with self._lock:
            turn = self._turns.get(turn_id)
            return bool(turn and turn.started and not turn.finished)

    def _prune(self) -> None:
        cutoff = time.monotonic() - 3600
        self._turns = {
            key: turn for key, turn in self._turns.items()
            if turn.touched_at >= cutoff or (turn.started and not turn.finished)
        }
