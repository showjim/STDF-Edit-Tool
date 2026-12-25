import os
import unittest
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from stdf_edit_tool.viewer import Viewer


DEMO = Path(__file__).resolve().parents[1] / "sample_stdf" / "demofile.stdf"
FAR = b"\x02\x00\x00\x0a\x02\x04"


class ViewerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "synthetic.std"
        self.viewer = Viewer()
        self.addCleanup(self.viewer.close)
        self.viewer.show()

    def wait_for(self, condition: Callable[[], bool]) -> None:
        deadline = monotonic() + 5
        while not condition():
            if monotonic() >= deadline:
                self.fail(f"Timed out: {self.viewer.status.text()} | {self.viewer.title.text()}")
            QTest.qWait(10)

    def test_type_filter_and_file_context_preserve_record_numbers(self):
        view = self.viewer
        view.open_path(DEMO)
        self.wait_for(lambda: view.model.rowCount() == 59_890)
        ptr = view.types.findItems("PTR", Qt.MatchFlag.MatchExactly)[0]
        self.assertEqual(ptr.text(1), "54,123")
        view.types.setCurrentItem(ptr)
        self.wait_for(lambda: view.model.rowCount() == 54_123 and view.offset.text() == "Byte offset: 279")
        self.assertEqual(view.model.index(0, 0).data(), 12)
        self.assertEqual(view.model.index(0, 2).data(), "1/0")
        self.assertEqual(view.model.index(0, 3).data(), "1000")
        self.wait_for(lambda: view.fields.rowCount() > 3)
        test_number = view.fields.findItems("TEST_NUM", Qt.MatchFlag.MatchExactly)[0]
        view.fields.setCurrentItem(test_number)
        self.assertEqual(view.value.toPlainText(), "1000")
        view.context_button.click()
        self.wait_for(lambda: view.table.currentIndex().row() == 11 and view.model.index(11, 0).data() == 12)
        view.jump.setText("59890")
        QTest.keyClick(view.jump, Qt.Key.Key_Return)
        self.wait_for(lambda: "MRR" in view.title.text())
        view.context_button.click()
        self.wait_for(lambda: view.model.rowCount() == 54_123 and view.model.index(0, 0).data() == 12)

    def test_cancel_leaves_a_browsable_prefix_and_reopening_resets_it(self):
        view = self.viewer
        self.path.write_bytes(FAR + b"\x00\x00\x14\x14" * 1_000_000)
        view.open_path(self.path)
        self.wait_for(lambda: view.model.rowCount() > 0)
        view.cancel.click()
        self.wait_for(lambda: "Cancelled" in view.status.text())
        self.assertIn("Partial", view.status.text())
        self.assertLess(view.model.rowCount(), 1_000_001)
        view.jump.setText("2")
        view.go.click()
        self.wait_for(lambda: "EPS" in view.title.text())
        view.open_path(DEMO)
        self.wait_for(lambda: view.model.rowCount() == 59_890 and "FAR" in view.title.text())
        self.assertNotIn("Partial", view.status.text())

    def test_truncated_record_keeps_unknown_header_and_reports_offset(self):
        self.path.write_bytes(FAR + b"\x01\x00\xc9\x07x\x02\x00\x0f")
        view = self.viewer
        view.open_path(self.path)
        self.wait_for(lambda: "Partial" in view.status.text())
        self.assertIn("byte 11", view.status.text())
        self.assertEqual(view.model.rowCount(), 2)
        view.table.selectRow(1)
        self.wait_for(lambda: "201/7" in view.title.text())
        self.assertEqual(view.offset.text(), "Byte offset: 6")
        self.wait_for(lambda: view.fields.rowCount() == 4)
        self.assertEqual(view.fields.item(3, 2).text(), "78")
