import os
from PyQt5.QtWidgets import QFrame
from PyQt5.QtCore import Qt, pyqtSignal
from src.config import SUPPORTED_EXTENSIONS


class DropZoneFrame(QFrame):
    """Quadro interativo para seleção de 1 ou vários arquivos via clique ou arrastar e soltar."""
    clicked = pyqtSignal()
    file_dropped = pyqtSignal(str)
    files_dropped = pyqtSignal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setCursor(Qt.PointingHandCursor)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)

    def _extract_valid_paths(self, mime_data):
        if not mime_data or not mime_data.hasUrls():
            return []
        valid = []
        for url in mime_data.urls():
            path = url.toLocalFile()
            if path and os.path.isfile(path):
                ext = os.path.splitext(path)[1].lower()
                if ext in SUPPORTED_EXTENSIONS:
                    valid.append(path)
        return valid

    def dragEnterEvent(self, event):
        if self._extract_valid_paths(event.mimeData()):
            event.acceptProposedAction()
            return
        event.ignore()

    def dropEvent(self, event):
        paths = self._extract_valid_paths(event.mimeData())
        if paths:
            self.files_dropped.emit(paths)
            if len(paths) == 1:
                self.file_dropped.emit(paths[0])
            event.acceptProposedAction()
