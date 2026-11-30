from __future__ import annotations

import ctypes
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace


SRC = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SRC))

import annotator  # noqa: E402


def _handle_value(value) -> int:
    return int(getattr(value, "value", value) or 0)


class FakeImm32:
    def __init__(self, composition_ok: bool = True, candidate_ok: bool = True):
        self.composition_ok = composition_ok
        self.candidate_ok = candidate_ok
        self.himc = 0x1234_5678_9ABC_DEF0
        self.get_hwnd = None
        self.composition = None
        self.candidate = None
        self.released = None

    def ImmGetContext(self, hwnd):
        self.get_hwnd = _handle_value(hwnd)
        return self.himc

    def ImmSetCompositionWindow(self, himc, ptr):
        form = ctypes.cast(
            ptr, ctypes.POINTER(annotator._COMPOSITIONFORM)
        ).contents
        self.composition = (
            _handle_value(himc),
            int(form.dwStyle),
            int(form.ptCurrentPos.x),
            int(form.ptCurrentPos.y),
        )
        return int(self.composition_ok)

    def ImmSetCandidateWindow(self, himc, ptr):
        form = ctypes.cast(
            ptr, ctypes.POINTER(annotator._CANDIDATEFORM)
        ).contents
        self.candidate = (
            _handle_value(himc),
            int(form.dwStyle),
            int(form.ptCurrentPos.x),
            int(form.ptCurrentPos.y),
        )
        return int(self.candidate_ok)

    def ImmReleaseContext(self, hwnd, himc):
        self.released = (_handle_value(hwnd), _handle_value(himc))
        return 1


class FakeWidget:
    def __init__(self, hwnd: int):
        self.hwnd = hwnd
        self.updated = 0

    def update_idletasks(self):
        self.updated += 1

    def winfo_id(self):
        return self.hwnd


class FakeImeWindow(FakeWidget):
    def __init__(self, hwnd: int):
        super().__init__(hwnd)
        self.cancelled = []
        self.destroyed = False

    def after_cancel(self, job):
        self.cancelled.append(job)

    def destroy(self):
        self.destroyed = True


class FakeAfterMaster:
    def __init__(self):
        self.serial = 0
        self.callbacks = {}
        self.cancelled = []

    def after(self, _delay, callback):
        self.serial += 1
        job = f"job-{self.serial}"
        self.callbacks[job] = callback
        return job

    def after_cancel(self, job):
        self.cancelled.append(job)
        self.callbacks.pop(job, None)


class AnnotatorImeTests(unittest.TestCase):
    def setUp(self):
        self.real_imm32 = annotator._IMM32

    def tearDown(self):
        annotator._IMM32 = self.real_imm32

    def test_imm32_prototypes_preserve_pointer_sized_himc(self):
        self.assertEqual(
            annotator.ANNOTATOR_BUILD_REVISION,
            "20260717-ime-toplevel-repin-v1",
        )
        self.assertIs(annotator._IMM32.ImmGetContext.restype, annotator._HIMC)
        self.assertEqual(
            annotator._IMM32.ImmSetCompositionWindow.argtypes[0],
            annotator._HIMC,
        )
        self.assertEqual(
            annotator._IMM32.ImmSetCandidateWindow.argtypes[0],
            annotator._HIMC,
        )
        self.assertEqual(
            annotator._IMM32.ImmGetCompositionStringW.argtypes[0],
            annotator._HIMC,
        )

    def test_set_ime_position_uses_valid_styles_and_releases_context(self):
        fake = FakeImm32()
        annotator._IMM32 = fake

        ok = annotator._set_ime_position(0xAAAA, 2, 2, 30)

        self.assertTrue(ok)
        self.assertEqual(fake.get_hwnd, 0xAAAA)
        self.assertEqual(
            fake.composition,
            (fake.himc, annotator.CFS_FORCE_POSITION, 2, 2),
        )
        self.assertEqual(
            fake.candidate,
            (fake.himc, annotator.CFS_CANDIDATEPOS, 2, 32),
        )
        self.assertEqual(fake.released, (0xAAAA, fake.himc))

    def test_set_ime_position_reports_native_failure(self):
        fake = FakeImm32(candidate_ok=False)
        annotator._IMM32 = fake

        self.assertFalse(annotator._set_ime_position(0xAAAA, 2, 2, 30))
        self.assertEqual(fake.released, (0xAAAA, fake.himc))

    def test_ime_hwnd_is_toplevel_not_entry(self):
        overlay = annotator.AnnotatorOverlay.__new__(annotator.AnnotatorOverlay)
        overlay._ime_win = FakeWidget(0xAAAA)
        overlay._ime_entry = FakeWidget(0xBBBB)

        self.assertEqual(overlay._ime_hwnd(), 0xAAAA)
        self.assertEqual(overlay._ime_win.updated, 1)
        self.assertEqual(overlay._ime_entry.updated, 0)

    def test_delayed_repin_is_coalesced(self):
        overlay = annotator.AnnotatorOverlay.__new__(annotator.AnnotatorOverlay)
        overlay._ime_win = object()
        overlay._ime_pos_job = None
        overlay.master = FakeAfterMaster()
        pins = []
        overlay._pin_ime_fixed = lambda: pins.append(True) or True

        overlay._schedule_ime_pin(30)
        first = overlay._ime_pos_job
        overlay._schedule_ime_pin(30)
        second = overlay._ime_pos_job

        self.assertNotEqual(first, second)
        self.assertEqual(overlay.master.cancelled, [first])
        overlay.master.callbacks[second]()
        self.assertEqual(pins, [True])
        self.assertIsNone(overlay._ime_pos_job)

    def test_close_cancels_start_and_delayed_repin_jobs(self):
        overlay = annotator.AnnotatorOverlay.__new__(annotator.AnnotatorOverlay)
        overlay.master = FakeAfterMaster()
        overlay._ime_pos_job = "repin-job"
        overlay._ime_win = FakeImeWindow(0xAAAA)
        overlay._ime_start_jobs = ["start-15", "start-120"]
        overlay._ime_entry = object()
        overlay._ime_var = object()
        overlay._ime_origin = (10, 20)
        win = overlay._ime_win

        overlay._close_ime_entry()

        self.assertEqual(overlay.master.cancelled, ["repin-job"])
        self.assertEqual(win.cancelled, ["start-15", "start-120"])
        self.assertTrue(win.destroyed)
        self.assertEqual(overlay._ime_start_jobs, [])
        self.assertIsNone(overlay._ime_win)


class AnnotatorEditingTests(unittest.TestCase):
    def test_delete_removes_selected_text_object(self):
        overlay = annotator.AnnotatorOverlay.__new__(annotator.AnnotatorOverlay)
        overlay._active_oid = None
        overlay._selected_oid = 7
        calls = []
        overlay._delete_text_object = lambda oid: calls.append(("delete", oid))
        overlay._clear_selection = lambda: calls.append(("clear", None))

        result = overlay._on_delete_key(SimpleNamespace(keysym="Delete"))

        self.assertEqual(result, "break")
        self.assertEqual(calls, [("delete", 7), ("clear", None)])

    def test_double_click_reopens_existing_text(self):
        overlay = annotator.AnnotatorOverlay.__new__(annotator.AnnotatorOverlay)
        overlay._drag_kind = "move"
        overlay._drag_origin = (1, 2)
        overlay._drag_meta = {"x": 1}
        overlay._in_avoid = lambda _x, _y: False
        overlay._hit_text_ui = lambda _x, _y: (9, "move")
        edited = []
        overlay._begin_edit_text = lambda oid: edited.append(oid)

        result = overlay._on_double(SimpleNamespace(x_root=100, y_root=200))

        self.assertEqual(result, "break")
        self.assertEqual(edited, [9])
        self.assertIsNone(overlay._drag_kind)
        self.assertIsNone(overlay._drag_origin)
        self.assertIsNone(overlay._drag_meta)


if __name__ == "__main__":
    unittest.main()
