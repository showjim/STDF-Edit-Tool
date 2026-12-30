"""Review one completed main-table filter before choosing a new CSV file."""

from pathlib import Path
from threading import Event

from PySide6.QtCore import QStandardPaths, Qt, Signal, Slot
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QFrame, QGroupBox, QHBoxLayout, QProgressBar, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from .csv_export import CsvSelection
from .model import FileWorker
from .search import Query
from .storage import local_directory
from .widgets import plain_label


def _suggested_file(source: Path) -> str:
    if source.suffix.lower() == ".gz":
        source = source.with_suffix("")
    name = source.stem + "_filtered.csv"
    directory = local_directory(source.parent)
    if directory is None:
        for location in (QStandardPaths.StandardLocation.DownloadLocation, QStandardPaths.StandardLocation.HomeLocation):
            candidate = QStandardPaths.writableLocation(location)
            if candidate and (directory := local_directory(Path(candidate))) is not None:
                break
    return str(directory / name) if directory else name


def _describe(query: Query) -> str:
    parts = [f"Type: {query.kind or 'All'}"]
    if query.text:
        scope = "Values and field names" if query.include_names else "Values"
        parts.append(f"{scope}: {query.text!r}")
    if query.part_id:
        parts.append(f"Part ID: {query.part_id!r}")
    for label, value in (("Test #", query.test), ("Head", query.head), ("Site", query.site),
                         ("Hard bin", query.hard_bin), ("Soft bin", query.soft_bin)):
        if value is not None:
            parts.append(f"{label}: {value}")
    if query.failures:
        parts.append("Failures only")
    return "  |  ".join(parts)


class CsvDialog(QDialog):
    requested = Signal(object, object, object)

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("Export CSV")
        self.setMinimumWidth(460)
        self._selection: CsvSelection | None = None
        self._cancel: Event | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(12)
        self.heading = plain_label()
        self.heading.setWordWrap(True)
        self.heading.setStyleSheet("font-size: 16px; font-weight: 600;")
        layout.addWidget(self.heading)
        group = QGroupBox("Applied filter")
        self.filters = plain_label()
        self.filters.setWordWrap(True)
        QVBoxLayout(group).addWidget(self.filters)
        layout.addWidget(group)
        layout.addWidget(plain_label("Original records only. Pending edits are not included."))
        self.status = plain_label()
        self.status.setWordWrap(True)
        self.status.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.status.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        self._messages = QScrollArea()
        self._messages.setFrameShape(QFrame.Shape.NoFrame)
        self._messages.setWidgetResizable(True)
        self._messages.setWidget(self.status)
        layout.addWidget(self._messages)
        self.progress = QProgressBar()
        layout.addWidget(self.progress)
        buttons = QHBoxLayout()
        buttons.addStretch()
        self.choose_button = QPushButton("Choose file...")
        self.choose_button.clicked.connect(self._choose)
        self.close_button = QPushButton("Cancel")
        self.close_button.setDefault(True)
        self.close_button.clicked.connect(self.reject)
        buttons.addWidget(self.choose_button)
        buttons.addWidget(self.close_button)
        layout.addLayout(buttons)

    def bind(self, worker: FileWorker) -> None:
        self._source = worker.path
        self.requested.connect(worker.export)
        worker.csv_progress.connect(self._progress)
        worker.csv_finished.connect(self._finished)

    def review(self, selection: CsvSelection) -> None:
        self._selection = selection
        noun = "record" if selection.count == 1 else "records"
        self.heading.setText(f"{selection.count:,} matching {noun} from {self._source.name}")
        self.filters.setText(_describe(selection.query))
        self.status.setText("Choose a new CSV file in a local, non-synced folder.")
        self._messages.setMaximumHeight(self.status.sizeHint().height())
        self.progress.hide()
        self.choose_button.show()
        self.close_button.setText("Cancel")
        self.close_button.setEnabled(True)
        self.adjustSize()
        self.open()

    @Slot()
    def _choose(self) -> None:
        selection = self._selection
        if selection is None:
            return
        target, _ = QFileDialog.getSaveFileName(
            self, "Export filtered records", _suggested_file(self._source),
            "CSV files (*.csv)", options=QFileDialog.Option.DontConfirmOverwrite,
        )
        if not target or selection is not self._selection:
            return
        self._cancel = Event()
        self.choose_button.hide()
        self.close_button.setText("Cancel")
        self.progress.show()
        self._progress(self._cancel, 0)
        self.requested.emit(selection, Path(target), self._cancel)

    @Slot(object, int)
    def _progress(self, cancel: Event, percent: int) -> None:
        if cancel is self._cancel and not cancel.is_set():
            self.progress.setValue(percent)
            self.status.setText("Writing filtered records..." if percent < 90 else "Verifying the original file...")

    @Slot(object, str, bool)
    def _finished(self, cancel: Event, message: str, retry: bool) -> None:
        if cancel is self._cancel:
            self._cancel = None
            self.progress.hide()
            self.status.setText(message)
            self._messages.setMaximumHeight(6 * self.status.fontMetrics().lineSpacing())
            self.choose_button.setVisible(retry)
            self.close_button.setText("Close")
            self.close_button.setEnabled(True)
            self.adjustSize()

    def reject(self) -> None:
        if self._cancel is not None:
            self._cancel.set()
            self.close_button.setEnabled(False)
            self.status.setText("Cancelling export...")
        else:
            self._selection = None
            super().reject()

    @Slot()
    def reset(self) -> None:
        # A new filter or file can be queued while the worker is still writing.
        if self._cancel is not None:
            self._cancel.set()
            self._cancel = None
        if self._selection is not None:
            self.reject()
