import re
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QImageReader, QPixmap
from PySide6.QtWidgets import (
    QColorDialog, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QHBoxLayout, QLabel, QPushButton, QVBoxLayout,
)


COLORS = {
    "surface": "Canvas",
    "panel": "Cards",
    "hero_start": "Header start",
    "hero_end": "Header end",
    "text": "Text",
    "emphasis": "Accent",
}


def read_styles(value):
    if not isinstance(value, dict):
        return {}
    styles = {}
    for scope, settings in value.items():
        if not isinstance(scope, str) or not isinstance(settings, dict):
            continue
        colors = {key: value for key, value in settings.items()
                  if key in COLORS and isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", value)}
        image = settings.get("background_image")
        if isinstance(image, str) and (not image or Path(image).is_absolute()):
            colors["background_image"] = image
        if colors:
            styles[scope] = colors
    return styles


def export_style(theme, styles, scope):
    choices = {**styles.get("default", {}), **styles.get(scope, {})}
    background = choices.pop("background_image", "")
    if "panel" in choices:
        choices["alternate"] = choices["panel"]
        choices["control"] = choices["panel"]
    if "text" in choices:
        choices["muted"] = choices["text"]
    return replace(theme, **choices) if choices else theme, background


def read_background(path):
    reader = QImageReader(path)
    reader.setAutoTransform(True)
    size = reader.size()
    if size.isValid() and (size.width() > 2400 or size.height() > 2400):
        reader.setScaledSize(size.scaled(QSize(2400, 2400), Qt.AspectRatioMode.KeepAspectRatio))
    image = reader.read()
    if image.isNull():
        raise OSError(f"Could not open the PNG background image: {reader.errorString()}")
    return image


class PngAppearanceDialog(QDialog):
    def __init__(self, parent, styles, sections, theme, preview):
        super().__init__(parent)
        self.setWindowTitle("PNG appearance")
        self.styles = read_styles(styles)
        self.theme = theme
        self.make_preview = preview
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.scope = QComboBox()
        self.scope.addItem("All PNGs", "default")
        self.scope.addItem("Full rewind only", "full")
        for key, title in sections:
            self.scope.addItem(title, key)
        form.addRow("Apply to", self.scope)
        self.swatches = {}
        for key, title in COLORS.items():
            button = QPushButton()
            button.clicked.connect(lambda checked=False, field=key: self.choose_color(field))
            self.swatches[key] = button
            form.addRow(title, button)
        self.background = QLabel()
        self.background.setWordWrap(True)
        form.addRow("Background", self.background)
        layout.addLayout(form)
        controls = QHBoxLayout()
        for title, callback in (
            ("Choose image…", self.choose_image), ("No image", self.clear_image),
            ("Reset overrides", self.reset_scope), ("Preview", self.preview),
        ):
            button = QPushButton(title)
            button.clicked.connect(callback)
            controls.addWidget(button)
        layout.addLayout(controls)
        self.preview_image = QLabel()
        self.preview_image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.preview_image)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.scope.currentIndexChanged.connect(self.refresh)
        self.refresh()

    def refresh(self):
        key = self.scope.currentData()
        theme, image = export_style(self.theme, self.styles, key)
        overrides = self.styles.get(key, {})
        for field, button in self.swatches.items():
            color = getattr(theme, field)
            button.setText(color if field in overrides else f"{color} · inherited")
            ink = "#ffffff" if QColor(color).lightnessF() < 0.48 else "#111111"
            button.setStyleSheet(f"QPushButton {{ background: {color}; color: {ink}; }}")
        self.background.setText(Path(image).name if image else "No image")
        self.preview_image.clear()
        self.status.clear()

    def choose_color(self, field):
        key = self.scope.currentData()
        theme, _ = export_style(self.theme, self.styles, key)
        color = QColorDialog.getColor(QColor(getattr(theme, field)), self, f"Choose {COLORS[field].lower()} color")
        if color.isValid():
            self.styles.setdefault(key, {})[field] = color.name()
            self.refresh()

    def choose_image(self):
        selected, _ = QFileDialog.getOpenFileName(self, "Choose PNG background", "",
                                                  "Image files (*.png *.jpg *.jpeg *.webp *.bmp)")
        if selected:
            self.styles.setdefault(self.scope.currentData(), {})["background_image"] = selected
            self.refresh()

    def clear_image(self):
        self.styles.setdefault(self.scope.currentData(), {})["background_image"] = ""
        self.refresh()

    def reset_scope(self):
        self.styles.pop(self.scope.currentData(), None)
        self.refresh()

    def preview(self):
        try:
            image = self.make_preview(self.scope.currentData(), self.styles)
            pixmap = QPixmap.fromImage(image).scaled(QSize(400, 280), Qt.AspectRatioMode.KeepAspectRatio,
                                                     Qt.TransformationMode.SmoothTransformation)
            self.preview_image.setPixmap(pixmap)
            self.status.clear()
        except OSError as error:
            self.status.setText(str(error))
