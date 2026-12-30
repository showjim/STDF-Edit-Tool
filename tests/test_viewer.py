import csv
import gzip
import os
import unittest
from collections.abc import Callable
from pathlib import Path
from struct import pack
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from unittest.mock import patch
from xml.etree import ElementTree

from PySide6.QtCore import QEvent, QItemSelectionModel, Qt
from PySide6.QtGui import QHelpEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QInputDialog, QMessageBox, QToolTip

from stdf_edit_tool import __version__
from stdf_edit_tool.attempts import Evidence, collect_attempts
from stdf_edit_tool.fields import RecordRow, Verdict, read_fields
from stdf_edit_tool.index import RecordHeader, RecordIndex, open_index
from stdf_edit_tool.search import Search
from stdf_edit_tool.stdf_type_V4_2007_1 import TYPE
from stdf_edit_tool.viewer import Viewer, _type_tooltip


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
            QApplication.processEvents()
            # QTest.qWait can hold the GIL and starve the Python file worker.
            sleep(0.01)

    def test_window_title_keeps_the_version_after_opening_a_file(self):
        title = f"STDF Viewer v{__version__}"
        self.assertEqual(self.viewer.windowTitle(), title)
        self.viewer.open_path(DEMO)
        self.wait_for(lambda: self.viewer.model.rowCount() > 0)
        self.assertEqual(self.viewer.windowTitle(), f"{DEMO.name} - {title}")

    def test_inherited_units_are_from_the_first_test_not_the_last_visible_row(self):
        def point(kind, site, units=None):
            body = pack("<IBBBB", 42, 1, site, 0, 0)
            if kind == 10:
                body += pack("<f", 1.25)
            else:
                body += pack("<HHff", 0, 2, 1.25, 2.5)
            if units is not None:
                body += bytes(14 if kind == 10 else 22) + bytes([len(units)]) + units
            return pack("<HBB", len(body), 15, kind) + body

        self.path.write_bytes(
            FAR + point(10, 1, b"V") + point(15, 1, b"A")
            + b"\0\0\x14\x14" * 100
            + point(10, 2, b"mV") + point(10, 2) + point(15, 2)
            + point(10, 2, b"\0") + point(10, 2, b"")
        )
        view = self.viewer
        view.open_path(self.path)
        self.wait_for(lambda: view.model.rowCount() == 108)
        view.jump.setText("105")
        view.go.click()
        self.wait_for(lambda: view.model.index(104, 5).data() is not None and view.fields.rowCount() > 3)
        self.assertEqual(view.model.index(103, 5).data(), "1.25 mV")
        self.assertEqual(view.model.index(104, 5).data(), "1.25 V")
        self.assertEqual(view.model.index(105, 5).data(), "1.25, 2.5 A")
        self.assertEqual(view.model.index(106, 5).data(), "1.25")
        self.assertEqual(view.model.index(107, 5).data(), "1.25 V")
        self.assertIn("PTR #2", view.unit_note.text())
        units = view.fields.findItems("UNITS", Qt.MatchFlag.MatchExactly)[0]
        self.assertEqual(view.fields.item(units.row(), 2).text(), "Not stored")

    def test_every_known_type_has_a_full_name_and_purpose(self):
        for name in TYPE:
            with self.subTest(name=name):
                title, purpose = _type_tooltip(name).splitlines()
                self.assertTrue(title.startswith(name + " \u2014 "))
                self.assertTrue(title.endswith(" Record"))
                self.assertTrue(purpose.strip())

    def test_sidebar_tooltips_explain_types_without_changing_the_filter(self):
        point = pack("<HBBIBBBBf", 12, 15, 10, 123, 1, 0, 0, 0, 1.5)
        self.path.write_bytes(FAR + point + b"\x01\x00\xc9\x07x")
        view = self.viewer
        view.open_path(self.path)
        self.wait_for(lambda: view.model.rowCount() == 3)
        tree = view.types
        all_types = tree.currentItem()
        far = tree.findItems("FAR", Qt.MatchFlag.MatchExactly)[0]
        tree.setCurrentItem(far)
        self.wait_for(lambda: view.model.rowCount() == 1)
        viewport = tree.viewport()
        self.addCleanup(QToolTip.hideText)
        for column in (0, 1):
            self.assertEqual(all_types.toolTip(column), "")
            for name, expected in (
                ("PTR", "PTR \u2014 Parametric Test Record\nStores one measurement from a parametric test on a part."),
                ("201/7", "Unrecognized record type\nREC_TYP: 201, REC_SUB: 7"),
            ):
                item = tree.findItems(name, Qt.MatchFlag.MatchExactly)[0]
                pos = tree.visualRect(tree.indexFromItem(item, column)).center()
                event = QHelpEvent(QEvent.Type.ToolTip, pos, viewport.mapToGlobal(pos))
                QApplication.sendEvent(viewport, event)
                self.assertEqual(QToolTip.text(), expected)
                self.assertEqual(tree.currentItem(), far)
                self.assertEqual(view.model.query.kind, "FAR")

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

    def test_values_only_search_keeps_cached_results_and_selection(self):
        self.path.write_bytes(
            FAR + b"\x02\x00\x05\x0a\x01\x02"
            + b"\x06\x00\x32\x1e\x05SiteA" + b"\x06\x00\x32\x1e\x05SiteB"
        )
        view = self.viewer
        view.open_path(self.path)
        self.wait_for(lambda: view.model.rowCount() == 4)
        view.search.text.setText("site")
        view.search.apply.emit()
        self.wait_for(lambda: view.model.index(0, 0).data() is not None)
        self.assertEqual(view.model.rowCount(), 2)
        view.table.selectRow(1)
        self.wait_for(lambda: "DTR" in view.title.text() and "#4" in view.title.text())
        with patch("stdf_edit_tool.search.read_fields", wraps=read_fields) as reads:
            view.context_button.click()
            self.wait_for(lambda: view.table.currentIndex().row() == 3)
            view.context_button.click()
            self.wait_for(lambda: view.table.currentIndex().row() == 1 and view.model.index(1, 0).data() == 4)
            reads.assert_not_called()

        view.search.include_names.setChecked(True)
        view.search.apply.emit()
        self.wait_for(lambda: view.model.rowCount() == 3 and view.model.index(0, 0).data() == 2)
        view.search.clear.emit()
        self.wait_for(lambda: view.model.rowCount() == 4)
        self.assertFalse(view.search.include_names.isChecked())

    def test_csv_reviews_applied_filter_and_exports_all_matches_without_repeating_search(self):
        view, dialog = self.viewer, self.viewer.export_dialog
        target = self.path.with_suffix(".csv")
        view.open_path(DEMO)
        self.wait_for(view.summary_button.isEnabled)
        self.assertFalse(view.export_button.isEnabled())
        view.search.failures.setChecked(True)
        view.types.setCurrentItem(view.types.findItems("PTR", Qt.MatchFlag.MatchExactly)[0])
        self.assertFalse(view.export_button.isEnabled())
        self.wait_for(view.export_button.isEnabled)
        self.assertEqual(view.model.rowCount(), 108)
        view.search.site.setText("0")
        self.assertFalse(view.export_button.isEnabled())
        view.search.site.clear()
        view.table.selectRow(80)
        self.wait_for(lambda: view.table.currentIndex().data() is not None and view.fields.rowCount() > 3)
        selected = view.table.currentIndex().data()
        with (
            patch.object(QFileDialog, "getSaveFileName", return_value=(str(target), "")) as picker,
            patch("stdf_edit_tool.model.Search", wraps=Search) as searches,
        ):
            view.context_button.click()
            self.wait_for(lambda: view.model.rowCount() == 59_890)
            self.assertFalse(view.export_button.isEnabled())
            view.context_button.click()
            self.wait_for(view.export_button.isEnabled)
            view.export_button.click()
            self.assertTrue(dialog.isVisible())
            self.assertIn("108", dialog.heading.text())
            self.assertIn("PTR", dialog.filters.text())
            self.assertIn("Failures only", dialog.filters.text())
            dialog.close_button.click()
            picker.assert_not_called()
            view.export_button.click()
            dialog.choose_button.click()
            self.wait_for(lambda: dialog.close_button.text() == "Close")
            self.assertIn("Exported 108", dialog.status.text())
            dialog.close_button.click()
            searches.assert_not_called()
        self.assertEqual(view.table.currentIndex().data(), selected)
        self.wait_for(lambda: view.model.index(0, 0).data() == 463)
        with target.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.reader(stream))[1:]
        self.assertEqual([int(row[0]) for row in rows], [view.model.index(i, 0).data() for i in range(108)])
        self.assertTrue(all(len(row) == 9 and row[1] == "PTR" and row[8] == "Fail" for row in rows))

    def _open_note_export(self):
        self.path.write_bytes(FAR + b"\x05\x00\x32\x1e\x04note")
        view = self.viewer
        view.open_path(self.path)
        self.wait_for(view.summary_button.isEnabled)
        view.types.setCurrentItem(view.types.findItems("DTR", Qt.MatchFlag.MatchExactly)[0])
        self.wait_for(view.export_button.isEnabled)
        view.export_button.click()

    def test_csv_cleanup_failure_reports_a_completed_export_with_a_warning(self):
        self._open_note_export()
        target = self.path.with_suffix(".csv")
        dialog = self.viewer.export_dialog
        cleanup = TemporaryDirectory.cleanup

        def busy_folder(folder):
            cleanup(folder)
            raise PermissionError("Folder in use")

        with (
            patch.object(TemporaryDirectory, "cleanup", busy_folder),
            patch.object(QFileDialog, "getSaveFileName", return_value=(str(target), "")),
        ):
            dialog.choose_button.click()
            self.wait_for(lambda: dialog.close_button.text() == "Close")
        with target.open(encoding="utf-8-sig", newline="") as stream:
            header, row = csv.reader(stream)
        self.assertEqual(len(header), 9)
        self.assertEqual(row, ["2", "DTR", "", "", "", "note", "", "", ""])
        self.assertIn("Exported 1 record", dialog.status.text())
        self.assertIn("Warning", dialog.status.text())
        self.assertIn("Folder in use", dialog.status.text())
        self.assertFalse(dialog.choose_button.isVisible())

    def test_csv_long_filename_and_error_message_are_not_clipped(self):
        self._open_note_export()
        dialog = self.viewer.export_dialog
        target = self.path.with_name("W" * 120 + "-last.csv")

        def check_message(ending):
            self.wait_for(lambda: dialog.close_button.text() == "Close")
            QApplication.processEvents()
            label = dialog.status
            self.assertTrue(label.text().endswith(ending))
            self.assertGreaterEqual(label.width(), label.minimumSizeHint().width())
            self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()))

        with self.subTest(message="filename"), patch.object(
            QFileDialog, "getSaveFileName", return_value=(str(target), ""),
        ):
            dialog.choose_button.click()
            check_message(target.name)
        dialog.close_button.click()
        self.viewer.export_button.click()
        with (
            self.subTest(message="error"),
            patch.object(QFileDialog, "getSaveFileName", return_value=(str(self.path.with_suffix(".csv")), "")),
            patch("tempfile.mkdtemp", side_effect=PermissionError("Access denied in " * 60 + "last folder")),
        ):
            dialog.choose_button.click()
            check_message("last folder")

    def test_csv_can_retry_a_rejected_folder_or_filename_in_the_same_review(self):
        root = self.path.parent
        synced = root / "OneDrive - synthetic"
        synced.mkdir()
        self.path = synced / self.path.name
        existing = root / "other.csv"
        existing.write_bytes(b"keep")
        target = root / "new.csv"
        self._open_note_export()
        dialog = self.viewer.export_dialog
        choices = [synced / "blocked.csv", existing, root / "wrong.txt", target]
        with patch.object(QFileDialog, "getSaveFileName", side_effect=[(str(p), "") for p in choices]) as picker:
            for reason in ("local folder", "overwritten", ".csv filename"):
                dialog.choose_button.click()
                self.wait_for(lambda: dialog.close_button.text() == "Close")
                self.assertIn(reason, dialog.status.text())
                self.assertTrue(dialog.choose_button.isVisible())
                self.assertNotEqual(Path(picker.call_args.args[2]).parent, synced)
            dialog.choose_button.click()
            self.wait_for(lambda: "Exported 1 record" in dialog.status.text())
        self.assertFalse(dialog.choose_button.isVisible())
        self.assertEqual(existing.read_bytes(), b"keep")
        self.assertEqual(list(synced.iterdir()), [self.path])
        with target.open(encoding="utf-8-sig", newline="") as stream:
            self.assertEqual(list(csv.reader(stream))[1][5], "note")

    def test_csv_uses_original_text_and_keeps_pending_edit(self):
        def record(typ, sub, body):
            return pack("<HBB", len(body), typ, sub) + body

        original = (
            FAR + record(1, 10, bytes(15) + b"\x01L\x01P\x01N\x01T\x01J")
            + record(50, 30, b"\x08old note") + record(1, 30, bytes(6)) + record(1, 20, bytes(4))
        )
        self.path.write_bytes(original)
        target = self.path.with_suffix(".csv")
        view, bar, dialog = self.viewer, self.viewer.editor, self.viewer.export_dialog
        view.open_path(self.path)
        self.wait_for(bar.mode.isEnabled)
        with (
            patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes),
            patch.object(QInputDialog, "getText", side_effect=[("new note", True), ("", False)]) as edit,
            patch.object(QFileDialog, "getSaveFileName", return_value=(str(target), "")),
        ):
            bar.mode.click()
            view.search.text.setText("old note")
            view.search.apply.emit()
            self.wait_for(lambda: view.export_button.isEnabled() and bar.edit.isEnabled())
            bar.edit.click()
            self.wait_for(bar.review.isEnabled)
            try:
                view.export_button.click()
                self.assertIn("old note", dialog.filters.text())
                dialog.choose_button.click()
                self.wait_for(lambda: dialog.close_button.text() == "Close")
                dialog.close_button.click()
                with target.open(encoding="utf-8-sig", newline="") as stream:
                    self.assertEqual(list(csv.reader(stream))[1][5], "old note")
                self.assertTrue(bar.review.isEnabled())
                bar.edit.click()
                self.assertEqual(edit.call_args.kwargs["text"], "new note")
                self.assertEqual(self.path.read_bytes(), original)
            finally:
                view.close()

    def test_csv_cancellation_and_queued_filter_change_prevent_publication(self):
        self.path.write_bytes(FAR + pack("<HBBIBBBBf", 12, 15, 10, 42, 1, 0, 0, 0, 1.5) * 10_005)
        target = self.path.with_suffix(".csv")
        view, dialog = self.viewer, self.viewer.export_dialog
        view.open_path(self.path)
        self.wait_for(view.summary_button.isEnabled)
        view.types.setCurrentItem(view.types.findItems("PTR", Qt.MatchFlag.MatchExactly)[0])
        self.wait_for(view.export_button.isEnabled)
        verify = RecordIndex.verify_source

        def pause(index, progress):
            started.set()
            if not resume.wait(5):
                raise TimeoutError("CSV worker was not released")
            verify(index, progress)

        for action in ("Cancel", "Find again"):
            started, resume = Event(), Event()
            with (
                self.subTest(action=action),
                patch.object(RecordIndex, "verify_source", pause),
                patch.object(QFileDialog, "getSaveFileName", return_value=(str(target), "")),
            ):
                view.export_button.click()
                dialog.choose_button.click()
                try:
                    self.wait_for(started.is_set)
                    self.assertTrue(dialog.progress.isVisible())
                    self.assertFalse(target.exists())
                    if action == "Cancel":
                        dialog.close_button.click()
                    else:
                        view.search.apply.emit()
                        self.assertFalse(dialog.isVisible())
                        self.assertFalse(view.export_button.isEnabled())
                finally:
                    resume.set()
                if action == "Cancel":
                    self.wait_for(lambda: "cancelled" in dialog.status.text())
                    dialog.close_button.click()
                self.wait_for(view.export_button.isEnabled)
                self.assertEqual(list(self.path.parent.iterdir()), [self.path])
                self.assertEqual(view.model.rowCount(), 10_005)

    def test_csv_rejects_unseen_type_filter_damage_and_blocks_known_errors_or_no_matches(self):
        point = pack("<HBBIBBBBf", 12, 15, 10, 42, 1, 0, 0, 0, 1.5)
        self.path.write_bytes(FAR + point * 160 + b"\x01\x00\x0f\x0a\x01")
        target = self.path.with_suffix(".csv")
        view, dialog = self.viewer, self.viewer.export_dialog
        view.open_path(self.path)
        self.wait_for(view.summary_button.isEnabled)
        view.types.setCurrentItem(view.types.findItems("PTR", Qt.MatchFlag.MatchExactly)[0])
        self.wait_for(view.export_button.isEnabled)
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(target), "")):
            view.export_button.click()
            dialog.choose_button.click()
            self.wait_for(lambda: dialog.close_button.text() == "Close")
            self.assertIn("#162", dialog.status.text())
            self.assertFalse(dialog.choose_button.isVisible())
            dialog.close_button.click()
        self.assertFalse(view.export_button.isEnabled())
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        view.search.site.setText("0")
        view.search.apply.emit()
        self.wait_for(lambda: "decoding errors" in view.status.text())
        self.assertEqual(view.model.rowCount(), 160)
        self.assertFalse(view.export_button.isEnabled())
        view.search.failures.setChecked(True)
        view.search.apply.emit()
        self.wait_for(lambda: "No matches" in view.status.text())
        self.assertFalse(view.export_button.isEnabled())

    def test_csv_cannot_use_partial_matches_after_search_cancellation(self):
        point = pack("<HBBIBBBBf", 12, 15, 10, 42, 1, 0, 0, 0, 1.5)
        self.path.write_bytes(FAR + point * 50_000)
        view = self.viewer
        view.open_path(self.path)
        self.wait_for(view.summary_button.isEnabled)
        view.search.site.setText("0")
        view.search.apply.emit()
        self.wait_for(lambda: view.model.rowCount() > 0 and view.cancel.isVisible())
        self.assertFalse(view.export_button.isEnabled())
        view.cancel.click()
        self.wait_for(lambda: "Search cancelled" in view.status.text())
        self.assertGreater(view.model.rowCount(), 0)
        self.assertFalse(view.export_button.isEnabled())

    def test_summary_from_filtered_results_keeps_rank_selection_and_search(self):
        view, summary, dut = self.viewer, self.viewer.summary, self.viewer.dut
        self.assertFalse(view.summary_button.isEnabled())
        view.open_path(DEMO)
        self.wait_for(view.summary_button.isEnabled)
        view.search.failures.setChecked(True)
        view.types.setCurrentItem(view.types.findItems("PTR", Qt.MatchFlag.MatchExactly)[0])
        self.wait_for(lambda: view.model.rowCount() == 108 and view.table.currentIndex().data() == 463)
        with patch("stdf_edit_tool.model.Search", wraps=Search) as searches:
            view.summary_button.click()
            self.wait_for(lambda: summary.attempts.model().rowCount() == 1619)
            self.assertIn("85.11%", summary.pass_rate.text())
            self.assertIn("44.81%", summary.coverage.text())
            self.assertIn("241", summary.counts[Verdict.FAIL].text())
            summary.pareto.sortByColumn(4, Qt.SortOrder.AscendingOrder)
            model = summary.pareto.model()
            last = model.rowCount() - 1
            self.assertEqual(model.index(last, 0).data(), 1)
            self.assertEqual(model.index(last, 4).data(), 22)
            self.assertEqual(model.index(last, 6).data(), f"{22 / 241:.2%}")
            summary.pareto.setCurrentIndex(model.index(last, 4))
            attempts = summary.attempts
            self.wait_for(lambda: attempts.model().rowCount() == 22)
            attempts.selectRow(1)
            failure = attempts.model().index(1, 6).data()
            summary.pareto.sortByColumn(4, Qt.SortOrder.DescendingOrder)
            self.assertEqual(summary.pareto.currentIndex().row(), 0)
            self.assertEqual(model.index(0, 0).data(), 1)
            self.assertEqual(attempts.currentIndex().row(), 1)
            QTest.keyClick(summary.pareto, Qt.Key.Key_Return)
            self.assertFalse(dut.isVisible())
            summary.dut_button.click()
            self.wait_for(lambda: dut.table.currentIndex().data() == failure)
            dut.file_button.click()
            self.wait_for(lambda: view.table.currentIndex().data() == failure and not summary.isVisible())
            self.assertEqual(view.context_button.text(), "Back to summary")
            view.context_button.click()
            self.wait_for(lambda: summary.isVisible() and view.table.currentIndex().data() == 463)
            self.assertEqual(summary.pareto.currentIndex().row(), 0)
            self.assertEqual(attempts.currentIndex().row(), 1)
            summary.evidence[Evidence.NO_TESTS].click()
            self.wait_for(lambda: attempts.model().rowCount() == 133)
            prr = attempts.currentIndex().data()
            summary.dut_button.click()
            self.wait_for(lambda: dut.table.currentIndex().data() == prr)
            self.assertIn("No test records logged", dut.summary.text())
            dut.close_button.click()
            QTest.keyClick(summary, Qt.Key.Key_Escape)
            self.assertEqual(view.model.rowCount(), 108)
            self.assertTrue(view.search.failures.isChecked())
            self.assertEqual(view.table.currentIndex().data(), 463)
            searches.assert_not_called()

    def test_summary_scopes_counts_and_contributors_without_rescanning(self):
        def prr(site, flags, hard, soft):
            return pack("<HBBBBBHHH", 9, 5, 20, 1, site, flags, 1, hard, soft)

        def point(flags, name):
            return pack("<HBBIBBBBfB", 14, 15, 10, 42, 1, 0, flags, 0, 2.5, 1) + name

        first = b"\x02\x00\x05\x0a\x01\x00"
        second = b"\x02\x00\x05\x0a\x01\x01"
        self.path.write_bytes(
            FAR + first + point(128, b"A") + prr(0, 8, 0, 7) + first + point(128, b"B") + prr(0, 8, 0, 7)
            + first + point(128, b"A") + prr(0, 0, 1, 7) + first + point(0, b"A") + prr(0, 8, 0, 7)
            + second + prr(1, 8, 0, 0) + prr(1, 8, 0, 65535) + second + prr(1, 16, 1, 65535)
            + first + point(0, b"C") + b"\x02\x00\x05\x14\x01\x00"
        )
        view, summary = self.viewer, self.viewer.summary
        view.open_path(self.path)
        self.wait_for(view.summary_button.isEnabled)

        def check_rows(*numbers):
            self.wait_for(lambda: not summary.progress.isVisible())
            model = summary.attempts.model()
            self.assertEqual([model.index(i, 0).data() for i in range(model.rowCount())], list(numbers))

        with patch("stdf_edit_tool.model.collect_attempts", wraps=collect_attempts) as scans:
            view.summary_button.click()
            check_rows(4, 7, 10, 13, 15, 16, 18)
            self.assertIn("Incomplete PIRs: 1", summary.warnings.text())
            self.assertIn("Unreadable: 1", summary.warnings.text())
            self.assertIn("Unassigned tests: 1", summary.warnings.text())
            self.assertIn("Names differ", summary.pareto.model().index(0, 3).data())
            summary.counts[Verdict.FAIL].click()
            check_rows(4, 7, 13, 15, 16)
            summary.conflicts.click()
            check_rows(10)
            summary.pareto.selectRow(0)
            check_rows(4, 7)
            summary.tabs.setCurrentWidget(summary.sites)
            summary.sites.setCurrentIndex(summary.sites.model().index(0, 4))
            check_rows(4, 7, 13)
            summary.tabs.setCurrentWidget(summary.pareto)
            summary.pareto.selectRow(0)
            check_rows(4, 7)
            summary.tabs.setCurrentWidget(summary.hard_bins)
            summary.hard_bins.setCurrentIndex(summary.hard_bins.model().index(0, 1))
            check_rows(4, 7, 13, 15, 16)
            summary.tabs.setCurrentWidget(summary.soft_bins)
            summary.soft_bins.setCurrentIndex(summary.soft_bins.model().index(0, 1))
            check_rows(15)
            summary.site.setCurrentText("1/0")
            summary.bin.setCurrentText("Soft bin: 7")
            check_rows(4, 7, 10, 13)
            self.assertIn("25.00%", summary.pass_rate.text())
            self.assertIn("66.67%", summary.coverage.text())
            summary.evidence[Evidence.NO_FAILURE].click()
            check_rows(13)
            summary.site.setCurrentText("1/1")
            summary.bin.setCurrentText("Soft bin: Not stored")
            check_rows(16, 18)
            self.assertIn("0.00%", summary.coverage.text())
            summary.bin.setCurrentText("Hard bin: 1")
            check_rows(18)
            self.assertIn("N/A", summary.pass_rate.text())
            self.assertIn("N/A", summary.coverage.text())
            self.assertEqual(summary.pareto.model().rowCount(), 0)
            summary.reset.click()
            check_rows(4, 7, 10, 13, 15, 16, 18)
            scans.assert_called_once()

    def test_summary_unpaired_prr_returns_to_file_context_and_pending_edit(self):
        def record(typ, sub, body):
            return pack("<HBB", len(body), typ, sub) + body

        original = (
            FAR + record(1, 10, bytes(15) + b"\x01L\x01P\x01N\x01T\x01J")
            + record(5, 10, b"\x01\x02") + record(5, 20, pack("<BBBHH", 1, 2, 0, 1, 1))
            + record(5, 20, pack("<BBBHH", 1, 2, 8, 1, 4))
            + record(1, 30, bytes(6)) + record(1, 20, bytes(4))
        )
        self.path.write_bytes(original)
        view, summary, bar = self.viewer, self.viewer.summary, self.viewer.editor
        view.open_path(self.path)
        self.wait_for(bar.mode.isEnabled)
        with (
            patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes),
            patch.object(QInputDialog, "getText", side_effect=[("pending", True), ("", False)]) as edit,
        ):
            bar.mode.click()
            view.types.setCurrentItem(view.types.findItems("PRR", Qt.MatchFlag.MatchExactly)[0])
            self.wait_for(lambda: view.table.currentIndex().data() == 4 and bar.edit.isEnabled())
            bar.edit.click()
            self.wait_for(bar.review.isEnabled)
            try:
                view.context_button.click()
                self.wait_for(lambda: view.model.rowCount() == 7 and view.table.currentIndex().data() == 4)
                view.summary_button.click()
                self.wait_for(lambda: summary.attempts.model().rowCount() == 2)
                summary.evidence[Evidence.UNRELIABLE].click()
                self.wait_for(lambda: summary.attempts.currentIndex().data() == 5)
                self.assertIn("No matching PIR", summary.status.text())
                self.assertFalse(summary.dut_button.isEnabled())
                summary.file_button.click()
                self.wait_for(lambda: view.table.currentIndex().data() == 5)
                view.context_button.click()
                self.wait_for(summary.isVisible)
                self.assertEqual(summary.attempts.currentIndex().data(), 5)
                summary.close_button.click()
                self.assertEqual(view.table.currentIndex().data(), 4)
                self.assertEqual(view.context_button.text(), "Back to results")
                view.context_button.click()
                self.wait_for(lambda: view.model.rowCount() == 2 and bar.edit.isEnabled())
                self.assertEqual(view.table.currentIndex().data(), 4)
                bar.edit.click()
                self.assertEqual(edit.call_args.kwargs["text"], "pending")
                self.assertEqual(self.path.read_bytes(), original)
            finally:
                view.close()

    def test_summary_can_cancel_mid_scan_and_reopen_without_stale_rows(self):
        view, summary = self.viewer, self.viewer.summary
        view.open_path(DEMO)
        self.wait_for(view.summary_button.isEnabled)
        started, resume = Event(), Event()
        payload = RecordIndex.payload

        def pause(index, header):
            if header.number == 463 and not started.is_set():
                started.set()
                if not resume.wait(5):
                    raise TimeoutError("Summary worker was not released")
            return payload(index, header)

        with patch.object(RecordIndex, "payload", pause):
            view.summary_button.click()
            try:
                self.wait_for(started.is_set)
                self.assertTrue(summary.progress.isVisible())
                summary.close_button.click()
                view.summary_button.click()
                self.assertEqual(summary.attempts.model().rowCount(), 0)
            finally:
                resume.set()
            self.wait_for(lambda: summary.attempts.model().rowCount() == 1619)
            self.assertEqual(summary.site.currentIndex(), 0)
            self.assertEqual(summary.bin.currentIndex(), 0)
            self.assertEqual(view.model.rowCount(), 59_890)

    def test_large_summary_sort_retains_attempt_and_ignores_superseded_results(self):
        pir = b"\x02\x00\x05\x0a\x01\x00"
        self.path.write_bytes(FAR + b"".join(
            pir + pack("<HBBIBBBBf", 12, 15, 10, i, 1, 0, 128, 0, 2.5)
            + pack("<HBBBBBHHH", 9, 5, 20, 1, 0, 8, 1, i, i)
            for i in range(5000)
        ))
        view, summary = self.viewer, self.viewer.summary
        view.open_path(self.path)
        self.wait_for(view.summary_button.isEnabled)
        view.summary_button.click()
        self.wait_for(lambda: summary.attempts.model().rowCount() == 5000)
        self.assertEqual(summary.bin.count(), 10001)
        self.assertEqual(summary.bin.itemData(10000), ("soft", 4999))
        table = summary.pareto
        table.selectRow(2)
        self.wait_for(lambda: summary.attempts.currentIndex().data() == 10)
        table.sortByColumn(2, Qt.SortOrder.DescendingOrder)
        self.wait_for(lambda: table.model().index(0, 2).data() == 4999)
        self.assertEqual(table.currentIndex().row(), 4997)
        self.assertEqual(table.model().index(4997, 0).data(), 3)
        self.assertEqual(summary.attempts.currentIndex().data(), 10)
        table.sortByColumn(2, Qt.SortOrder.AscendingOrder)
        table.sortByColumn(2, Qt.SortOrder.DescendingOrder)
        summary.bin.setCurrentIndex(10000)
        self.wait_for(lambda: summary.attempts.currentIndex().data() == 15001)
        self.assertEqual(table.model().rowCount(), 1)
        self.assertEqual(table.model().index(0, 0).data(), 1)

    def test_summary_drops_cached_counts_if_the_source_changes(self):
        data = FAR + b"\x02\x00\x05\x0a\x01\x00" + pack("<HBBBBBHH", 7, 5, 20, 1, 0, 8, 0, 1)
        self.path.write_bytes(data)
        view, summary = self.viewer, self.viewer.summary
        view.open_path(self.path)
        self.wait_for(view.summary_button.isEnabled)
        view.summary_button.click()
        self.wait_for(lambda: summary.attempts.model().rowCount() == 1)
        self.path.write_bytes(data + b"\x00\x00\x14\x14")
        summary.site.setCurrentIndex(1)
        self.wait_for(lambda: "Reopen" in summary.status.text())
        self.assertEqual(summary.attempts.model().rowCount(), 0)
        self.assertEqual(summary.sites.model().rowCount(), 0)
        self.assertFalse(summary.file_button.isEnabled())
        self.assertFalse(summary.dut_button.isEnabled())

    def test_summary_rechecks_source_on_file_jump_return_and_nested_dut(self):
        data = FAR + b"\x02\x00\x05\x0a\x01\x00" + pack("<HBBBBBHH", 7, 5, 20, 1, 0, 8, 0, 1)
        view, summary, dut = self.viewer, self.viewer.summary, self.viewer.dut
        for action in ("Show in file", "Back to summary", "Show DUT", "Jump from DUT"):
            with self.subTest(action=action):
                self.path.write_bytes(data)
                view.open_path(self.path)
                self.wait_for(view.summary_button.isEnabled)
                view.summary_button.click()
                self.wait_for(lambda: summary.attempts.currentIndex().data() == 3)
                if action == "Back to summary":
                    summary.file_button.click()
                    self.wait_for(lambda: view.table.currentIndex().data() == 3 and not summary.isVisible())
                elif action == "Jump from DUT":
                    summary.dut_button.click()
                    self.wait_for(lambda: dut.table.currentIndex().data() == 3)
                self.path.write_bytes(data + b"\x00\x00\x14\x14")
                if action == "Show in file":
                    summary.file_button.click()
                elif action == "Back to summary":
                    view.context_button.click()
                elif action == "Show DUT":
                    summary.dut_button.click()
                    self.wait_for(lambda: "Reopen" in dut.summary.text())
                    dut.close_button.click()
                else:
                    dut.file_button.click()
                self.wait_for(lambda: "Reopen" in summary.status.text() and summary.isVisible())
                self.assertEqual(summary.attempts.model().rowCount(), 0)
                self.assertFalse(summary.dut_button.isEnabled())
                self.assertFalse(summary.file_button.isEnabled())
                if action != "Back to summary":
                    self.assertEqual(view.table.currentIndex().data(), 1)
                summary.close_button.click()

    def test_dut_from_filtered_test_preserves_search_and_jumps_to_original(self):
        view, dut = self.viewer, self.viewer.dut
        view.open_path(DEMO)
        self.wait_for(view.editor.mode.isEnabled)
        self.assertFalse(view.dut_button.isEnabled())
        view.search.failures.setChecked(True)
        view.types.setCurrentItem(view.types.findItems("PTR", Qt.MatchFlag.MatchExactly)[0])
        self.wait_for(lambda: view.model.rowCount() == 108 and "#463" in view.title.text())
        view.dut_button.click()
        self.wait_for(lambda: dut.table.currentIndex().data() == 463)
        self.assertIn("PIR #410 to PRR #464", dut.summary.text())
        self.assertIn("Test records: 51", dut.summary.text())
        self.assertEqual(dut.model.rowCount(), 53)
        QTest.keyClick(dut, Qt.Key.Key_Escape)
        self.assertFalse(dut.isVisible())
        self.assertEqual(view.table.currentIndex().data(), 463)

        view.dut_button.click()
        self.wait_for(lambda: dut.model.index(0, 0).data() == 410)
        dut.table.selectRow(0)
        dut.file_button.click()
        self.wait_for(lambda: view.table.currentIndex().data() == 410)
        self.assertFalse(dut.isVisible())
        self.assertEqual(view.context_button.text(), "Back to results")
        view.context_button.click()
        self.wait_for(lambda: view.table.currentIndex().data() == 463)
        self.assertEqual(view.model.rowCount(), 108)
        self.assertTrue(view.search.failures.isChecked())

    def test_dut_distinguishes_empty_pair_from_standalone_prr_after_cancel(self):
        pir = b"\x02\x00\x05\x0a\x01\x00"
        prr = pack("<HBBBBBHHHhhI", 19, 5, 20, 1, 0, 8, 9, 4, 7, -32768, -32768, 12) + b"\x01A"
        self.path.write_bytes(FAR + pir + prr + prr)
        view, dut = self.viewer, self.viewer.dut
        view.open_path(self.path)
        self.wait_for(lambda: view.model.rowCount() == 4)
        view.table.selectRow(3)
        self.wait_for(view.dut_button.isEnabled)
        view.dut_button.click()
        dut.close_button.click()
        view.table.selectRow(1)
        self.wait_for(lambda: "#2" in view.title.text())
        view.dut_button.click()
        self.wait_for(lambda: dut.model.index(1, 0).data() == 3)
        self.assertIn("No test records logged", dut.summary.text())
        self.assertIn("PART_ID: A", dut.summary.text())
        self.assertIn("PRR: Fail", dut.summary.text())
        self.assertIn("HB 4  SB 7", dut.summary.text())
        self.assertNotIn("X/Y", dut.summary.text())
        dut.table.doubleClicked.emit(dut.model.index(1, 1))
        self.assertEqual(view.table.currentIndex().data(), 3)

        view.table.selectRow(3)
        self.wait_for(lambda: "#4" in view.title.text())
        view.dut_button.click()
        self.wait_for(lambda: "No matching PIR" in dut.summary.text())
        self.assertEqual(dut.model.rowCount(), 0)
        self.assertFalse(dut.file_button.isEnabled())
        self.assertFalse(dut.copy_button.isEnabled())

    def test_dut_cancel_mid_lookup_stops_reading_and_allows_another_attempt(self):
        pir = b"\x02\x00\x05\x0a\x01\x00"
        ptr = pack("<HBBIBBBBf", 12, 15, 10, 42, 1, 0, 0, 0, 1.5)
        prr = pack("<HBBBBBHH", 7, 5, 20, 1, 0, 0, 4096, 1)
        self.path.write_bytes(FAR + pir + ptr * 4096 + prr + pir + prr)
        view, dut = self.viewer, self.viewer.dut
        view.open_path(self.path)
        self.wait_for(lambda: view.model.rowCount() == 4101)
        view.table.selectRow(1)
        self.wait_for(view.dut_button.isEnabled)
        started, resume, read_after_cancel = Event(), Event(), Event()
        payload = RecordIndex.payload

        def pause(index, header):
            if header.number == 1024:
                started.set()
                if not resume.wait(5):
                    raise TimeoutError("DUT lookup was not released")
            if header.number == 3000:
                read_after_cancel.set()
            return payload(index, header)

        with patch.object(RecordIndex, "payload", pause):
            view.dut_button.click()
            try:
                self.wait_for(started.is_set)
                self.assertEqual(dut.model.rowCount(), 0)
                dut.close_button.click()
            finally:
                resume.set()
            view.jump.setText("4101")
            view.go.click()
            self.wait_for(lambda: view.table.currentIndex().data() == 4101)
            view.dut_button.click()
            self.wait_for(lambda: dut.table.currentIndex().data() == 4101)
            self.assertEqual(dut.model.rowCount(), 2)
            self.assertFalse(read_after_cancel.is_set())

    def test_dut_copy_keeps_pending_edit_and_original_selection(self):
        def record(typ, sub, body):
            return pack("<HBB", len(body), typ, sub) + body

        original = (
            FAR + record(1, 10, bytes(15) + b"\x01L\x01P\x01N\x01T\x01J")
            + record(5, 10, b"\x01\x02") + record(15, 10, pack("<IBBBBf", 42, 1, 2, 0, 0, 2.5))
            + record(5, 20, pack("<BBBHHHhhI", 1, 2, 0, 1, 1, 7, 12, -1, 30) + b"\x01A\x03old")
            + record(1, 30, bytes(6)) + record(1, 20, bytes(4))
        )
        self.path.write_bytes(original)
        view, dut, bar = self.viewer, self.viewer.dut, self.viewer.editor
        view.open_path(self.path)
        self.wait_for(bar.mode.isEnabled)
        with (
            patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes),
            patch.object(QInputDialog, "getText", side_effect=[("pending note", True), ("", False)]) as edit,
            patch.object(QApplication, "clipboard") as clipboard,
        ):
            bar.mode.click()
            view.table.selectRow(4)
            self.wait_for(bar.edit.isEnabled)
            bar.edit.click()
            self.wait_for(bar.review.isEnabled)
            view.dut_button.click()
            self.wait_for(lambda: dut.table.currentIndex().data() == 5)
            dut.copy_button.click()
            write = clipboard.return_value.setMimeData
            self.wait_for(lambda: write.called)
            dut.close_button.click()
            self.assertIn("5\tPRR\t1/2\t\tA\t", write.call_args.args[0].text())
            self.assertEqual(view.table.currentIndex().data(), 5)
            self.assertTrue(bar.review.isEnabled())
            bar.edit.click()
            self.assertEqual(edit.call_args.kwargs["text"], "pending note")
            bar.undo.click()
            self.wait_for(lambda: bar.edit.isEnabled() and not bar.undo.isEnabled())
        self.assertEqual(self.path.read_bytes(), original)

    def test_dut_changed_source_asks_to_reopen_without_suggesting_edits(self):
        data = FAR + b"\x02\x00\x05\x0a\x01\x00" + pack("<HBBBBBHH", 7, 5, 20, 1, 0, 0, 0, 1)
        self.path.write_bytes(data)
        view, dut = self.viewer, self.viewer.dut
        view.open_path(self.path)
        self.wait_for(lambda: view.model.rowCount() == 3)
        view.table.selectRow(1)
        self.wait_for(view.dut_button.isEnabled)
        self.path.write_bytes(data + b"\x00\x00\x14\x14")
        view.dut_button.click()
        self.wait_for(lambda: "Reopen" in dut.summary.text())
        self.assertNotIn("editing", dut.summary.text())
        self.assertFalse(dut.copy_button.isEnabled())

    def test_dut_table_only_copies_on_explicit_copy_shortcuts(self):
        pir = b"\x02\x00\x05\x0a\x01\x00"
        prr = pack("<HBBBBBHH", 7, 5, 20, 1, 0, 0, 0, 1)
        self.path.write_bytes(FAR + pir + prr)
        view, dut = self.viewer, self.viewer.dut
        view.open_path(self.path)
        self.wait_for(lambda: view.model.rowCount() == 3)
        view.table.selectRow(1)
        self.wait_for(view.dut_button.isEnabled)
        view.dut_button.click()
        self.wait_for(lambda: dut.table.currentIndex().data() == 2 and dut.table.hasFocus())
        dut.table.selectAll()
        with patch.object(QApplication, "clipboard") as clipboard:
            for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                with self.subTest(key=key):
                    clipboard.reset_mock()
                    QTest.keyClick(dut.table, key)
                    self.wait_for(dut.copy_button.isEnabled)
                    self.assertTrue(dut.isVisible())
                    clipboard.assert_not_called()
            for key in (Qt.Key.Key_C, Qt.Key.Key_Insert):
                with self.subTest(key=key):
                    clipboard.reset_mock()
                    QTest.keyClick(dut.table, key, Qt.KeyboardModifier.ControlModifier)
                    self.wait_for(dut.copy_button.isEnabled)
                    write = clipboard.return_value.setMimeData
                    write.assert_called_once()
                    data = write.call_args.args[0]
                    self.assertEqual([line.split("\t")[0] for line in data.text().splitlines()], ["Record #", "2", "3"])
                    self.assertTrue(data.hasHtml())

    def test_dut_shortcut_copies_off_page_rows_in_file_order_as_safe_cells(self):
        name = b"=1+2\tA\r\nB<&"
        ptr = pack("<IBBBBfB", 42, 1, 2, 0, 0, -2.5, len(name)) + name
        mpr = pack("<IBBBBHHfff", 43, 1, 2, 0, 0, 0, 3, 1.0, 2.0, 3.0)
        prr = pack("<HBBBBBHHHhhI", 23, 5, 20, 1, 2, 0, 130, 1, 7, 0, 0, 1) + b"\x0500042"
        self.path.write_bytes(
            FAR + b"\x02\x00\x05\x0a\x01\x02" + (pack("<HBB", len(ptr), 15, 10) + ptr) * 129
            + pack("<HBB", len(mpr), 15, 15) + mpr + prr
        )
        view, dut = self.viewer, self.viewer.dut
        view.open_path(self.path)
        self.wait_for(lambda: view.model.rowCount() == 133)
        view.table.selectRow(1)
        self.wait_for(view.dut_button.isEnabled)
        view.dut_button.click()
        self.wait_for(lambda: dut.model.rowCount() == 132 and dut.table.hasFocus())
        selection = dut.table.selectionModel()
        flags = QItemSelectionModel.SelectionFlag
        selection.select(dut.model.index(130, 0), flags.ClearAndSelect | flags.Rows)
        selection.select(dut.model.index(1, 0), flags.Select | flags.Rows)
        selection.select(dut.model.index(131, 0), flags.Select | flags.Rows)
        with patch.object(QApplication, "clipboard") as clipboard:
            QTest.keyClick(dut.table, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
            self.wait_for(lambda: "Copied" in dut.status.text())
            write = clipboard.return_value.setMimeData
            write.assert_called_once()
            data = write.call_args.args[0]
        self.assertEqual(
            data.text(),
            "Record #\tType\tHead/Site\tTest #\tName / ID\tResult / Bin\tP/F\n"
            "3\tPTR\t1/2\t42\t'=1+2\\tA\\r\\nB<&\t-2.5\tPass\n"
            "132\tMPR\t1/2\t43\t\t1, 2 (+1)\tPass\n"
            "133\tPRR\t1/2\t\t00042\tHB 1  SB 7\tPass",
        )
        rows = ElementTree.fromstring(data.html()).findall("tr")
        self.assertEqual([len(row) for row in rows], [7, 7, 7, 7])
        for cell, original in ((rows[1][2], "1/2"), (rows[1][4], "=1+2\\tA\\r\\nB<&"), (rows[3][4], "00042")):
            self.assertEqual(cell.text, original)
            self.assertIn(r'mso-number-format:"\@"', cell.get("style", ""))
        self.assertNotIn("mso-number-format", rows[1][5].get("style", ""))
        self.assertEqual(rows[3][5].text, "HB 1  SB 7")

    def test_dut_copy_preserves_negative_measurements_but_protects_formula_like_text(self):
        ptr = RecordHeader(3, 0, 0, 15, 10)
        mpr = RecordHeader(4, 0, 0, 15, 15)
        flags = {"TEST_FLG": 0, "PARM_FLG": 0}
        rows = [
            RecordRow.from_fields(ptr, {**flags, "RESULT": -0.66, "UNITS": "v", "TEST_TXT": "-0.66 v"}),
            RecordRow.from_fields(mpr, {**flags, "RTN_RSLT": (-2e-6, 1.5, 3.0), "TEST_TXT": "-1+2"}, ("A", 2)),
            RecordRow.from_fields(ptr, {**flags, "RESULT": -1.0, "UNITS": "+2"}),
        ]
        text, html = self.viewer.dut.model.clipboard_formats(rows)
        cells = [line.split("\t") for line in text.splitlines()[1:]]
        self.assertEqual(cells[0][4:6], ["'-0.66 v", "-0.66 v"])
        self.assertEqual(cells[1][4:6], ["'-1+2", "-2e-06, 1.5 (+1) A"])
        self.assertEqual(cells[2][5], "'-1 +2")
        result = ElementTree.fromstring(html).findall("tr")[1][5]
        self.assertEqual(result.text, "-0.66 v")
        self.assertIn(r'mso-number-format:"\@"', result.get("style", ""))

    def test_dut_copy_limit_does_not_truncate_the_view_or_replace_the_clipboard(self):
        point = pack("<HBBIBBBBf", 12, 15, 10, 42, 1, 0, 0, 0, 1.5)
        self.path.write_bytes(
            FAR + b"\x02\x00\x05\x0a\x01\x00" + point * 10_000
            + pack("<HBBBBBHH", 7, 5, 20, 1, 0, 0, 10_000, 1)
        )
        view, dut = self.viewer, self.viewer.dut
        view.open_path(self.path)
        self.wait_for(lambda: view.model.rowCount() == 10_003)
        view.table.selectRow(1)
        self.wait_for(view.dut_button.isEnabled)
        view.dut_button.click()
        self.wait_for(lambda: dut.model.index(10_001, 0).data() == 10_003)
        dut.table.selectAll()
        selection = dut.table.selectionModel()
        flags = QItemSelectionModel.SelectionFlag
        with patch.object(QApplication, "clipboard") as clipboard:
            write = clipboard.return_value.setMimeData
            selection.select(dut.model.index(0, 0), flags.Deselect | flags.Rows)
            dut.copy_button.click()
            self.assertIn("10,000", dut.status.text())
            write.assert_not_called()
            selection.select(dut.model.index(10_001, 0), flags.Deselect | flags.Rows)
            dut.copy_button.click()
            self.wait_for(lambda: write.called)
            write.assert_called_once()
            lines = write.call_args.args[0].text().splitlines()
            self.assertEqual(len(lines), 10_001)
            self.assertTrue(lines[1].startswith("3\tPTR\t"))
            self.assertTrue(lines[-1].startswith("10002\tPTR\t"))

    def test_cancel_leaves_a_browsable_prefix_and_reopening_resets_it(self):
        view = self.viewer
        point = pack("<HBBIBBBBf", 12, 15, 10, 123, 1, 0, 0, 0, 1.5)
        self.path.write_bytes(FAR + point * 1_000_000)
        view.open_path(self.path)
        self.wait_for(lambda: view.model.index(1, 5).data() == "1.5")
        self.assertTrue(view.cancel.isVisible())
        view.cancel.click()
        self.wait_for(lambda: "Cancelled" in view.status.text())
        self.assertIn("Partial", view.status.text())
        self.assertFalse(view.editor.mode.isEnabled())
        self.assertFalse(view.summary_button.isEnabled())
        self.assertLess(view.model.rowCount(), 1_000_001)
        view.jump.setText("2")
        view.go.click()
        self.wait_for(lambda: "PTR" in view.title.text())
        self.assertFalse(view.dut_button.isEnabled())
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

    def test_gzip_recovery_is_visibly_read_only_even_with_a_complete_mrr(self):
        view = self.viewer
        path = self.path.with_suffix(".std.gz")
        path.write_bytes(gzip.compress(DEMO.read_bytes(), compresslevel=1)[:-4])
        view.open_path(path)
        self.wait_for(lambda: "Partial" in view.status.text() or "Could not read" in view.status.text())
        self.assertEqual(view.model.rowCount(), 59_890)
        self.assertFalse(view.editor.mode.isEnabled())
        self.assertFalse(view.summary_button.isEnabled())
        self.assertIn("unverified", view.recovery_warning.text().lower())
        self.assertTrue(view.recovery_warning.isVisible())
        view.jump.setText("12")
        view.go.click()
        self.wait_for(lambda: "PTR" in view.title.text())
        self.assertFalse(view.dut_button.isEnabled())
        view.types.setCurrentItem(view.types.findItems("PTR", Qt.MatchFlag.MatchExactly)[0])
        self.wait_for(lambda: view.model.rowCount() == 54_123)
        self.assertFalse(view.export_button.isEnabled())
        view.open_path(DEMO)
        self.wait_for(view.editor.mode.isEnabled)
        self.assertFalse(view.recovery_warning.isVisible())

    def test_combined_search_joins_each_test_to_its_own_site(self):
        def record(typ, sub, data):
            return pack("<HBB", len(data), typ, sub) + data

        def test(site, flags):
            return record(15, 10, pack("<IBBBBf", 42, 1, site, flags, 0, 2.5) + b"\x03VDD")

        def part(site, part_id):
            return record(5, 20, pack("<BBBHHHhhI", 1, site, 8, 2, 4, 5, 0, 0, 10) + b"\x01" + part_id)

        self.path.write_bytes(
            FAR + record(5, 10, b"\x01\x00") + record(5, 10, b"\x01\x01")
            + test(0, 0x80) + test(1, 0x80) + test(0, 0xC0) + test(1, 0)
            + part(1, b"B") + part(0, b"A")
        )
        view = self.viewer
        view.open_path(self.path)
        self.wait_for(lambda: view.model.rowCount() == 9)
        view.search.text.setText("vdd")
        view.search.test.setText("42")
        view.search.head.setText("1")
        view.search.part.setText("A")
        view.search.hard_bin.setText("4")
        view.search.soft_bin.setText("5")
        view.search.failures.setChecked(True)
        QTest.keyClick(view.search.text, Qt.Key.Key_Return)
        self.wait_for(lambda: view.model.rowCount() == 1 and view.model.index(0, 0).data() == 4)
        self.assertEqual(view.model.index(0, 6).data(), "Fail")
        view.context_button.click()
        self.wait_for(lambda: view.table.currentIndex().row() == 3 and view.model.rowCount() == 9)
        view.context_button.click()
        self.wait_for(lambda: view.model.rowCount() == 1 and view.model.index(0, 0).data() == 4)
        self.assertEqual(view.search.part.text(), "A")
        view.search.site.setText("1")
        QTest.keyClick(view.search.site, Qt.Key.Key_Return)
        self.wait_for(lambda: "No matches" in view.status.text())
        self.assertEqual(view.model.rowCount(), 0)

    def test_confirm_stage_undo_and_review_before_saving(self):
        view = self.viewer
        bar = view.editor
        original = DEMO.with_name("a595.stdf").read_bytes()
        source = self.path.with_name("source.std")
        source.write_bytes(original)
        view.open_path(source)
        self.wait_for(bar.mode.isEnabled)
        self.assertTrue(bar.isHidden())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
            bar.mode.click()
            self.assertTrue(bar.isHidden())

        with (
            patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes),
            patch.object(QMessageBox, "warning") as warning,
            patch.object(QMessageBox, "information") as saved,
            patch.object(QInputDialog, "getText", return_value=("New note", True)),
            patch.object(QFileDialog, "getSaveFileName", return_value=(str(self.path), "")) as save_as,
        ):
            bar.mode.click()
            view.jump.setText("143")
            view.go.click()
            self.wait_for(bar.delete.isEnabled)
            bar.delete.click()
            self.wait_for(bar.undo.isEnabled)
            bar.undo.click()
            self.wait_for(lambda: bar.edit.isEnabled() and not bar.review.isEnabled())
            bar.edit.click()
            self.wait_for(bar.review.isEnabled)
            with patch.object(QDialog, "exec", return_value=QDialog.DialogCode.Rejected):
                bar.review.click()
            save_as.assert_not_called()
            self.assertFalse(self.path.exists())
            with patch.object(QDialog, "exec", return_value=QDialog.DialogCode.Accepted):
                bar.review.click()
            self.wait_for(lambda: saved.called or warning.called)
            warning.assert_not_called()
            self.assertTrue(bar.isHidden())
        with open_index(self.path) as index:
            index.scan()
            self.assertEqual(len(index), 40_651)
            changed = index.record(143)
            self.assertEqual(index.payload(changed), b"\x08New note")
        self.assertEqual(source.read_bytes(), original)
        with open_index(source) as index:
            index.scan(143)
            old = index.record(143)
        saved = self.path.read_bytes()
        self.assertEqual(saved[:changed.offset], original[:old.offset])
        self.assertEqual(saved[changed.offset + 4 + changed.rec_len:], original[old.offset + 4 + old.rec_len:])

    def test_review_cannot_be_used_after_dtr_content_changes(self):
        def record(typ, sub, data):
            return pack("<HBB", len(data), typ, sub) + data

        self.path.write_bytes(
            FAR + record(1, 10, bytes(15) + b"\x01L\x01P\x01N\x01T\x01J")
            + record(50, 30, b"\x01A") + record(50, 30, b"\x01B")
            + record(1, 30, bytes(6)) + record(1, 20, bytes(4))
        )
        target = self.path.with_name("copy.std")
        view, bar = self.viewer, self.viewer.editor
        view.open_path(self.path)
        self.wait_for(bar.mode.isEnabled)
        with (
            patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes),
            patch.object(QMessageBox, "warning") as warning,
            patch.object(QMessageBox, "information") as success,
            patch.object(QFileDialog, "getSaveFileName", return_value=(str(target), "")),
            patch.object(QDialog, "exec", return_value=QDialog.DialogCode.Accepted),
        ):
            bar.mode.click()
            view.jump.setText("3")
            view.go.click()
            self.wait_for(bar.delete.isEnabled)
            bar.delete.click()
            self.wait_for(bar.review.isEnabled)
            before = self.path.stat()
            data = self.path.read_bytes()
            self.path.write_bytes(data.replace(b"\x01A", b"\x01B", 1))
            os.utime(self.path, ns=(before.st_atime_ns, before.st_mtime_ns))
            bar.review.click()
            self.wait_for(lambda: success.called or warning.called)
            bar.mode.click()
            success.assert_not_called()
            warning.assert_called_once()
            self.assertFalse(target.exists())
