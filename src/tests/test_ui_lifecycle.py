from __future__ import annotations

import sys
import threading
from pathlib import Path
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from main import FloatingRecorder, UiEventMailbox  # noqa: E402


def test_mailbox_rejects_late_events_after_close():
    mailbox = UiEventMailbox()
    assert mailbox.post("status", "first") is True
    assert mailbox.drain() == [("status", "first")]

    mailbox.close()

    assert mailbox.post("status", "late") is False
    assert mailbox.drain() == []


def test_recorder_status_callback_from_worker_only_enqueues():
    app = FloatingRecorder.__new__(FloatingRecorder)
    app._mailbox = UiEventMailbox()
    app._closing = False
    app.after = lambda *_args, **_kwargs: (_ for _ in ()).throw(
        AssertionError("worker callback touched Tk.after")
    )
    status = SimpleNamespace(recording=True, paused=False, finalizing=False)

    worker = threading.Thread(target=app._on_status, args=(status,))
    worker.start()
    worker.join(timeout=2)

    assert worker.is_alive() is False
    assert app._mailbox.drain() == [("status", status)]
