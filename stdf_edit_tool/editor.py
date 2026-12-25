"""Explicit edit mode, pending changes and confirmation before Save As."""

from pathlib import Path
from threading import Event

from PySide6.QtCore import Signal, Slot
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QInputDialog,
    QLabel, QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget,
)

from .edits import EDITABLE, Change
from .fields import Field
from .index import FILE_FILTER, RecordHeader
from .model import FileWorker


class EditBar(QWidget):
    review_requested = Signal(object)
    save_requested = Signal(object, object, object)
    busy_changed = Signal(bool)

    def __init__(self) -> None:
        super().__init__()
        self.mode = QPushButton("Enable editing...")
        self.mode.clicked.connect(self._toggle)
        self.field = QComboBox()
        self.field.setAccessibleName("Editable text field")
        self.edit = QPushButton("Edit text...")
        self.edit.clicked.connect(self._edit_text)
        self.insert = QPushButton("Add DTR after...")
        self.insert.clicked.connect(self._insert)
        self.delete = QPushButton("Delete DTR")
        self.delete.clicked.connect(self._delete)
        self.undo = QPushButton("Undo")
        self.undo.clicked.connect(self._undo)
        self.review = QPushButton("Review and save copy...")
        self.review.clicked.connect(self._review)
        self.cancel = QPushButton("Cancel save")
        self.cancel.clicked.connect(self._cancel_save)
        self.status = QLabel()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        for control in (self.field, self.edit, self.insert, self.delete):
            layout.addWidget(control)
        layout.addWidget(self.status, 1)
        for control in (self.undo, self.review, self.cancel):
            layout.addWidget(control)
        self._changes: list[Change] = []
        self._review_lines: list[str] = []
        self._values: dict[str, str] = {}
        self._header: RecordHeader | None = None
        self._available = False
        self._busy = False
        self._cancel: Event | None = None
        self._reset()

    def bind(self, worker: FileWorker) -> None:
        self._path = worker.path
        self._reset()
        self.review_requested.connect(worker.review)
        self.save_requested.connect(worker.save)
        worker.reviewed.connect(self._reviewed)
        worker.edit_error.connect(self._error)
        worker.saving.connect(self._saving)
        worker.saved.connect(self._saved)

    def _reset(self) -> None:
        self.hide()
        self._changes = []
        self._review_lines = []
        self.mode.setText("Read only - Enable editing...")
        self._refresh()

    def set_available(self, available: bool, reason: str = "") -> None:
        self._available = available and not reason
        self.mode.setToolTip(reason or "Text editing requires a complete file with FAR, MIR, PCR and MRR records.")
        self._refresh()

    def select(self, header: RecordHeader | None, fields: list[Field]) -> None:
        self._header = header
        allowed = EDITABLE.get(header.name, ()) if header else ()
        self._values = {f.name: str(f.value or "") for f in fields if f.name in allowed}
        self.field.clear()
        self.field.addItems(list(self._values) or ["No editable text"])
        self._refresh()

    def _refresh(self) -> None:
        enabled = self._available and not self._busy
        self.mode.setEnabled(enabled)
        self.edit.setEnabled(enabled and bool(self._values))
        self.field.setEnabled(self.edit.isEnabled())
        self.insert.setEnabled(enabled and self._header is not None)
        self.delete.setEnabled(enabled and self._header is not None and self._header.name == "DTR")
        self.undo.setEnabled(enabled and bool(self._changes))
        self.review.setEnabled(self.undo.isEnabled())
        self.cancel.setVisible(self._cancel is not None)
        if not self._busy:
            self.status.setText(f"Original view  |  {len(self._changes)} pending")

    def can_leave(self) -> bool:
        if self._busy:
            return False
        if not self._changes:
            return True
        return QMessageBox.question(
            self, "Discard changes?", "Discard all pending edits without saving a copy?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes

    @Slot()
    def _toggle(self) -> None:
        if not self.isHidden():
            if self.can_leave():
                self._reset()
            return
        answer = QMessageBox.question(
            self.window(), "Enable text editing?",
            "Stage descriptions and DTR text changes for a new copy?\n"
            "You will still see the original records. Test results and bins stay read-only.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.mode.setText("Exit edit mode")
            self.show()

    @Slot()
    def _edit_text(self) -> None:
        if not self._header:
            return
        number = self._header.number
        field = self.field.currentText()
        current = next((c.text for c in reversed(self._changes) if c.number == number and c.field == field),
                       self._values[field])
        value, ok = QInputDialog.getText(
            self, f"Edit #{number} {self._header.name}.{field}", "Text (up to 255 ASCII bytes):", text=current,
        )
        if ok and value != current:
            self._preview([*self._changes, Change(number, "edit", value, field)])

    @Slot()
    def _insert(self) -> None:
        if self._header:
            number = self._header.number
            value, ok = QInputDialog.getText(self, f"Add DTR after #{number}", "Text (up to 255 ASCII bytes):")
            if ok:
                self._preview([*self._changes, Change(number, "insert", value)])

    @Slot()
    def _delete(self) -> None:
        if not self._header:
            return
        number = self._header.number
        answer = QMessageBox.question(
            self, "Delete DTR?", f"Remove DTR #{number} from the copy?\n"
            "DTRs can contain alarm or diagnostic messages. Review the text before saving.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self._preview([*self._changes, Change(number, "delete")])

    @Slot()
    def _undo(self) -> None:
        self._preview(self._changes[:-1])

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        if not busy:
            self._cancel = None
        self._refresh()
        self.busy_changed.emit(busy)

    def _preview(self, changes: list[Change]) -> None:
        self._set_busy(True)
        self.review_requested.emit(changes)

    @Slot(object, object)
    def _reviewed(self, changes: list[Change], messages: list[str]) -> None:
        self._changes = changes
        self._review_lines = messages
        self._set_busy(False)

    @Slot()
    def _review(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Review changes to the copy")
        dialog.resize(620, 320)
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel("Original record numbers are shown. The original file will not change."))
        text = QPlainTextEdit()
        text.setReadOnly(True)
        text.setPlainText("\n\n".join(self._review_lines))
        layout.addWidget(text)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Save new copy...")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setDefault(True)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        dialog.deleteLater()
        if not accepted:
            return
        suffix = self._path.suffix
        if suffix.lower() == ".gz":
            suffix = self._path.with_suffix("").suffix + suffix
        name = self._path.name.removesuffix(suffix) + "_edited" + suffix
        target, _ = QFileDialog.getSaveFileName(
            self, "Save new copy", str(self._path.with_name(name)), FILE_FILTER,
            options=QFileDialog.Option.DontConfirmOverwrite,
        )
        if target:
            self._cancel = Event()
            self._set_busy(True)
            self._saving(0)
            self.save_requested.emit(self._changes, Path(target), self._cancel)

    @Slot()
    def _cancel_save(self) -> None:
        if self._cancel:
            self._cancel.set()

    @Slot(int)
    def _saving(self, percent: int) -> None:
        self.status.setText(f"Writing copy: {percent * 2}%" if percent < 50 else f"Verifying: {percent * 2 - 100}%")

    @Slot(str)
    def _error(self, message: str) -> None:
        self._set_busy(False)
        QMessageBox.warning(self, "Edit not applied", message)

    @Slot(object)
    def _saved(self, target: Path) -> None:
        self._set_busy(False)
        self._reset()
        QMessageBox.information(self.window(), "Copy verified", f"Saved and verified:\n{target}\n\nThe original is still open.")
