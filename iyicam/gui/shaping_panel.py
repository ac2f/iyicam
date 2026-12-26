"""Shaping, all in one place: the panel with the tools of Vectors > Shaping (and Order, Colours) as buttons with their icons.
The menu, the right-click menu and this panel show the same commands in the same groups (``builtins.commands.SHAPE_ORDER``)."""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QGridLayout, QLabel, QSizePolicy, QToolButton, QVBoxLayout

from ..i18n import tr
from .icons import command_icon
from .panels import DocPanel

GROUPS = (
    ("One shape of several", (("edit.weld", "Weld"), ("shape.trim", "Trim"), ("edit.intersect", "Intersect"),
                              ("edit.subtract", "Subtract"), ("shape.simplify", "Simplify"), ("shape.exclude", "Exclude"),
                              ("shape.front_minus_back", "Front − back"), ("shape.back_minus_front", "Back − front"),
                              ("shape.divide", "Divide"), ("shape.knife", "Knife"))),
    ("Round it and inside it", (("shape.boundary", "Boundary"), ("shape.contour", "Contour"), ("edit.offset", "Offset"),
                                ("shape.outline", "Line to shape"))),
    ("Together and apart", (("shape.combine", "Combine"), ("shape.break_apart", "Break apart"),
                            ("shape.separate", "Inside / outside"), ("edit.group", "Group"), ("edit.ungroup", "Ungroup"),
                            ("edit.group_nested", "Group in / out"))),
    ("Order", (("order.front", "To the front"), ("order.back", "To the back"), ("order.forward", "One forward"),
               ("order.backward", "One back"))),
    ("Colours", (("colour.fill", "Fill"), ("colour.line", "Outline"), ("colour.none", "No colours"),
                 ("colour.copy", "Take over"), ("colour.select", "Select same"), ("colour.layers", "To layers"))),
    ("Pictures", (("shape.picture_in", "Into a shape"), ("shape.picture_out", "Out of it"))),
)
COLUMNS = 3


class ShapingPanel(DocPanel):
    signals = ("selection_changed", "changed")

    def __init__(self, ctrl, run, parent=None):
        super().__init__(parent)
        self.ctrl, self._run = ctrl, run
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(3)
        self.shape_buttons: dict[str, QToolButton] = {}
        for title, items in GROUPS:
            lay.addWidget(QLabel(f"<b>{tr(title)}</b>"))
            grid = QGridLayout()
            grid.setSpacing(2)
            for k, (cid, text) in enumerate(items):
                b = QToolButton()
                b.setText(text)
                b.setIconSize(QSize(22, 22))
                b.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
                b.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
                b.setAutoRaise(True)
                b.clicked.connect(lambda _c=False, cid=cid: self._shape(cid))
                grid.addWidget(b, k // COLUMNS, k % COLUMNS)
                self.shape_buttons[cid] = b
            for c in range(COLUMNS):
                grid.setColumnStretch(c, 1)
            lay.addLayout(grid)
        lay.addStretch(1)
        self.themed()
        self._connect(ctrl)
        self.refresh()

    def themed(self) -> None:
        """The icons in the colours of the theme."""
        for cid, b in self.shape_buttons.items():
            b.setIcon(command_icon(cid))

    def _shape(self, cid: str) -> None:
        cmd = self.ctrl.registry.commands.get(cid)
        if cmd is not None:
            self._run(cmd)

    def refresh(self) -> None:
        n = len(self.ctrl.selected_objects())
        for cid, b in self.shape_buttons.items():
            cmd = self.ctrl.registry.commands.get(cid)
            b.setVisible(cmd is not None)
            if cmd is not None:
                b.setEnabled(n >= max(0 if cid == "colour.layers" else 1, cmd.min_selection))
                tip = cmd.tooltip or cmd.label.rstrip(".")
                b.setToolTip(f"{tip} ({cmd.shortcut})" if cmd.shortcut and "(" not in tip else tip)
