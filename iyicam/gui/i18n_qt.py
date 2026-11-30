"""The window in another language: every text that goes to Qt to be shown is translated on its way (:func:`install`).

The program itself keeps its English words: what Qt is given is translated, and what the program reads back from
Qt (an action's text, a combo box's current text, an item's text ...) is the English it gave, so a menu path, a
comparison or a saved setting is the same in every language. A text the person typed is theirs: it is not touched
(line edits and text editors are not translated at all).

Qt's own words (OK, Cancel, the file dialog ...) come from Qt's translations (``qtbase_<lang>.qm``)."""
from __future__ import annotations

import functools

from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt

from .. import i18n
from ..i18n import tr

ROLE = int(Qt.ItemDataRole.UserRole) + 0x4E5      # (an item's English text, under its shown one)
_installed = False
_keep: list = []                                   # (the translators: Qt does not own them)


def _t(v):
    return tr(v) if isinstance(v, str) else v


def _ts(v):
    """A text, or a list of texts, translated."""
    if isinstance(v, str):
        return tr(v)
    if isinstance(v, (list, tuple)) and v and all(isinstance(x, str) for x in v):
        return type(v)(tr(x) for x in v)
    return v


def _remember(obj, prop: str, en) -> None:
    if isinstance(en, str) and tr(en) != en:
        obj.setProperty(prop, en)
    elif obj.property(prop) is not None:
        obj.setProperty(prop, None)


def _english(obj, prop: str, shown):
    en = obj.property(prop)
    return en if isinstance(en, str) and shown == tr(en) else shown


def _text_pair(cls, setter: str, getter: str | None, prop: str) -> None:
    """``cls.setter(text, ...)`` shows ``text`` translated; ``cls.getter()`` gives the English back."""
    o_set = getattr(cls, setter)

    @functools.wraps(o_set)
    def s(self, text, *a, **k):
        if isinstance(text, str):
            _remember(self, prop, text)
            return o_set(self, tr(text), *a, **k)
        return o_set(self, text, *a, **k)
    setattr(cls, setter, s)
    if getter:
        o_get = getattr(cls, getter)

        @functools.wraps(o_get)
        def g(self, *a, **k):
            return _english(self, prop, o_get(self, *a, **k))
        setattr(cls, getter, g)


def _init(cls, prop: str | None = None, after=None) -> None:
    """``cls(...)``: its texts translated (the English one kept in ``prop`` for its getter)."""
    o = cls.__init__

    @functools.wraps(o)
    def init(self, *a, **k):
        en = next((x for x in a if isinstance(x, str)), None)
        if en is None:
            en = next((v for kk, v in k.items() if kk in ("text", "title") and isinstance(v, str)), None)
        o(self, *[_ts(x) for x in a], **{kk: _ts(v) for kk, v in k.items()})
        if en is not None:
            if prop:
                _remember(self, prop, en)
            if after:
                after(self, en)
    cls.__init__ = init


def _first_text(a):
    """The index of the first text in the arguments (after an icon, a widget or an index)."""
    for i, x in enumerate(a):
        if isinstance(x, str):
            return i
    return None


def _menu_action_english(menu, en) -> None:
    """A menu's entry in the menu above it reads the menu's title: it is the English too (the menu paths)."""
    if menu is not None and hasattr(menu, "menuAction"):
        _remember(menu.menuAction(), "_en_text", en)


def _adding(cls, name: str, mark=None) -> None:
    """``cls.name(..., text, ...)`` that makes something (an action, a menu ...): its text translated, the English kept."""
    o = getattr(cls, name)

    @functools.wraps(o)
    def f(self, *a, **k):
        i = _first_text(a)
        if i is None:
            return o(self, *a, **{kk: _ts(v) for kk, v in k.items()})
        en = a[i]
        out = o(self, *a[:i], tr(en), *a[i + 1:], **k)
        if mark is not None and out is not None:
            try:
                mark(out, en)
            except (RuntimeError, AttributeError, TypeError):
                pass
        return out
    setattr(cls, name, f)


def _mark_action(act, en) -> None:
    if isinstance(act, QtGui.QAction):
        _remember(act, "_en_text", en)
    elif isinstance(act, QtWidgets.QMenu):
        _remember(act, "_en_title", en)
        _menu_action_english(act, en)


# -- items (they are not objects of their own: their English is a role of theirs) ------------------------------------

def _items() -> None:
    TW = QtWidgets.QTreeWidgetItem
    o_tinit, o_tset, o_tget = TW.__init__, TW.setText, TW.text

    def t_init(self, *a, **k):
        texts = None
        a = list(a)
        for i, x in enumerate(a):
            if isinstance(x, (list, tuple)) and all(isinstance(s, str) for s in x):
                texts = list(x)
                a[i] = [tr(s) for s in x]
                break
        o_tinit(self, *a, **k)
        if texts:
            for c, s in enumerate(texts):
                if tr(s) != s:
                    self.setData(c, ROLE, s)

    def t_set(self, col, text):
        if isinstance(text, str):
            self.setData(col, ROLE, text if tr(text) != text else None)
            return o_tset(self, col, tr(text))
        return o_tset(self, col, text)

    def t_get(self, col):
        shown = o_tget(self, col)
        en = self.data(col, ROLE)
        return en if isinstance(en, str) and shown == tr(en) else shown
    t_get.__wrapped__ = o_tget
    TW.__init__, TW.setText, TW.text = t_init, t_set, t_get
    _text_tip(TW, col=True)

    for cls in (QtWidgets.QListWidgetItem, QtWidgets.QTableWidgetItem):
        _item_class(cls, lambda it, v: it.setData(ROLE, v))
    _item_class(QtGui.QStandardItem, lambda it, v: it.setData(v, ROLE))


def _text_tip(cls, col: bool) -> None:
    o = cls.setToolTip
    if col:
        cls.setToolTip = lambda self, c, t: o(self, c, _t(t))
    else:
        cls.setToolTip = lambda self, t: o(self, _t(t))


def _item_class(cls, put) -> None:
    o_init, o_set, o_get = cls.__init__, cls.setText, cls.text

    def init(self, *a, **k):
        i = _first_text(a)
        en = a[i] if i is not None else None
        if i is not None:
            a = (*a[:i], tr(en), *a[i + 1:])
        o_init(self, *a, **k)
        if en is not None and tr(en) != en:
            put(self, en)

    def st(self, text):
        if isinstance(text, str):
            put(self, text if tr(text) != text else None)
            return o_set(self, tr(text))
        return o_set(self, text)

    def gt(self):
        shown = o_get(self)
        en = self.data(ROLE)
        return en if isinstance(en, str) and shown == tr(en) else shown
    gt.__wrapped__ = o_get
    cls.__init__, cls.setText, cls.text = init, st, gt
    _text_tip(cls, col=False)


def _combo() -> None:
    C = QtWidgets.QComboBox
    o_add, o_adds, o_ins, o_inss = C.addItem, C.addItems, C.insertItem, C.insertItems
    o_set, o_get, o_cur, o_find, o_setcur = C.setItemText, C.itemText, C.currentText, C.findText, C.setCurrentText

    def mark(self, i, en):
        if isinstance(en, str) and tr(en) != en:
            self.setItemData(i, en, ROLE)

    def add(self, *a, **k):
        i = _first_text(a)
        if i is None:
            return o_add(self, *a, **k)
        o_add(self, *a[:i], tr(a[i]), *a[i + 1:], **k)
        mark(self, self.count() - 1, a[i])

    def adds(self, texts):
        n = self.count()
        texts = list(texts)
        o_adds(self, [tr(t) for t in texts])
        for j, t in enumerate(texts):
            mark(self, n + j, t)

    def ins(self, index, *a, **k):
        i = _first_text(a)
        if i is None:
            return o_ins(self, index, *a, **k)
        o_ins(self, index, *a[:i], tr(a[i]), *a[i + 1:], **k)
        at = index if 0 <= index < self.count() else self.count() - 1
        mark(self, at, a[i])

    def inss(self, index, texts):
        texts = list(texts)
        o_inss(self, index, [tr(t) for t in texts])
        for j, t in enumerate(texts):
            mark(self, index + j, t)

    def setit(self, i, text):
        self.setItemData(i, text if isinstance(text, str) and tr(text) != text else None, ROLE)
        return o_set(self, i, _t(text))

    def english(self, i, shown):
        en = self.itemData(i, ROLE)
        return en if isinstance(en, str) and shown == tr(en) else shown

    def get(self, i):
        return english(self, i, o_get(self, i))

    def cur(self):
        shown = o_cur(self)
        i = self.currentIndex()
        return english(self, i, shown) if i >= 0 and shown == o_get(self, i) else shown

    def find(self, text, *a, **k):
        j = o_find(self, text, *a, **k)
        if j >= 0:
            return j
        return o_find(self, tr(text), *a, **k) if isinstance(text, str) else j

    def setcur(self, text):
        if isinstance(text, str) and not self.isEditable():
            j = find(self, text)
            if j >= 0:
                return self.setCurrentIndex(j)
        return o_setcur(self, text)
    get.__wrapped__, cur.__wrapped__ = o_get, o_cur
    C.addItem, C.addItems, C.insertItem, C.insertItems = add, adds, ins, inss
    C.setItemText, C.itemText, C.currentText, C.findText, C.setCurrentText = setit, get, cur, find, setcur


def _list_widget() -> None:
    L = QtWidgets.QListWidget
    o_add, o_adds, o_ins = L.addItem, L.addItems, L.insertItem

    def add(self, item):
        if isinstance(item, str):
            o_add(self, tr(item))
            if tr(item) != item:
                self.item(self.count() - 1).setData(ROLE, item)
            return None
        return o_add(self, item)

    def adds(self, texts):
        for t in texts:
            add(self, t)

    def ins(self, row, item):
        if isinstance(item, str):
            o_ins(self, row, tr(item))
            if tr(item) != item and self.item(row) is not None:
                self.item(row).setData(ROLE, item)
            return None
        return o_ins(self, row, item)
    L.addItem, L.addItems, L.insertItem = add, adds, ins


def _headers() -> None:
    T = QtWidgets.QTreeWidget
    o1, o2 = T.setHeaderLabels, T.setHeaderLabel
    T.setHeaderLabels = lambda self, labels: o1(self, [_t(x) for x in labels])
    T.setHeaderLabel = lambda self, label: o2(self, _t(label))
    TB = QtWidgets.QTableWidget
    o3, o4 = TB.setHorizontalHeaderLabels, TB.setVerticalHeaderLabels
    TB.setHorizontalHeaderLabels = lambda self, labels: o3(self, [_t(x) for x in labels])
    TB.setVerticalHeaderLabels = lambda self, labels: o4(self, [_t(x) for x in labels])
    M = QtGui.QStandardItemModel
    o5 = M.setHorizontalHeaderLabels
    M.setHorizontalHeaderLabels = lambda self, labels: o5(self, [_t(x) for x in labels])


def _tabs() -> None:
    for cls in (QtWidgets.QTabWidget, QtWidgets.QTabBar, QtWidgets.QToolBox):
        for name in ("addTab", "insertTab", "addItem", "insertItem"):
            if hasattr(cls, name):
                _adding(cls, name)
        for name in ("setTabText", "setTabToolTip", "setItemText", "setItemToolTip"):
            if hasattr(cls, name):
                o = getattr(cls, name)
                setattr(cls, name, (lambda oo: lambda self, i, t: oo(self, i, _t(t)))(o))


def _dialogs() -> None:
    MB = QtWidgets.QMessageBox
    for name in ("information", "warning", "critical", "question", "about"):
        o = getattr(MB, name)

        def f(*a, _o=o, **k):
            a = list(a)
            for j, x in enumerate(a[:4]):
                if isinstance(x, str):
                    a[j] = tr(x)
            return _o(*a, **{kk: _ts(v) for kk, v in k.items()})
        setattr(MB, name, staticmethod(f))
    _init(MB)
    for name in ("setText", "setInformativeText"):
        _text_pair(MB, name, None, "_en_" + name)
    _adding(MB, "addButton", lambda b, en: _remember(b, "_en_text", en) if isinstance(b, QtCore.QObject) else None)
    _adding(QtWidgets.QDialogButtonBox, "addButton",
            lambda b, en: _remember(b, "_en_text", en) if isinstance(b, QtCore.QObject) else None)

    ID = QtWidgets.QInputDialog
    for name in ("getText", "getInt", "getDouble", "getMultiLineText"):
        o = getattr(ID, name)

        def f(*a, _o=o, **k):
            a = list(a)
            for j in (1, 2):
                if j < len(a) and isinstance(a[j], str):
                    a[j] = tr(a[j])
            for kk in ("title", "label"):
                if kk in k:
                    k[kk] = _t(k[kk])
            return _o(*a, **k)
        setattr(ID, name, staticmethod(f))
    o_item = ID.getItem

    def get_item(*a, **k):
        a = list(a)
        for j in (1, 2):
            if j < len(a) and isinstance(a[j], str):
                a[j] = tr(a[j])
        items = list(a[3] if len(a) > 3 else k.get("items", []))
        back = {tr(x): x for x in items}
        if len(a) > 3:
            a[3] = [tr(x) for x in items]
        else:
            k["items"] = [tr(x) for x in items]
        for kk in ("title", "label"):
            if kk in k:
                k[kk] = _t(k[kk])
        text, ok = o_item(*a, **k)
        return back.get(text, text), ok
    ID.getItem = staticmethod(get_item)
    for name in ("setLabelText", "setWindowTitle"):
        if hasattr(ID, name):
            o = getattr(ID, name)
            setattr(ID, name, (lambda oo: lambda self, t: oo(self, _t(t)))(o))
    o_items = ID.setComboBoxItems
    ID.setComboBoxItems = lambda self, items: o_items(self, [_t(x) for x in items])

    FD = QtWidgets.QFileDialog

    def filters(f):
        if not isinstance(f, str) or not f:
            return f, {}
        out, back = [], {}
        for part in f.split(";;"):
            i = part.rfind("(")
            shown = (tr(part[:i].rstrip()) + " " + part[i:]) if i > 0 else tr(part)
            out.append(shown)
            back[shown] = part
        return ";;".join(out), back

    for name in ("getOpenFileName", "getOpenFileNames", "getSaveFileName", "getExistingDirectory",
                 "getOpenFileUrl", "getSaveFileUrl"):
        if not hasattr(FD, name):
            continue
        o = getattr(FD, name)

        def f(*a, _o=o, _n=name, **k):
            a = list(a)
            if len(a) > 1 and isinstance(a[1], str):
                a[1] = tr(a[1])
            if "caption" in k:
                k["caption"] = _t(k["caption"])
            back = {}
            if _n != "getExistingDirectory":
                if len(a) > 3:
                    a[3], back = filters(a[3])
                elif "filter" in k:
                    k["filter"], back = filters(k["filter"])
                if len(a) > 4 and isinstance(a[4], str):
                    a[4] = filters(a[4])[0]
                elif isinstance(k.get("selectedFilter"), str):
                    k["selectedFilter"] = filters(k["selectedFilter"])[0]
            out = _o(*a, **k)
            if isinstance(out, tuple) and len(out) == 2 and isinstance(out[1], str):
                return out[0], back.get(out[1], out[1])
            return out
        setattr(FD, name, staticmethod(f))
    o_nf = FD.setNameFilter
    FD.setNameFilter = lambda self, f: o_nf(self, filters(f)[0])

    PD = QtWidgets.QProgressDialog
    _init(PD)
    for name in ("setLabelText", "setCancelButtonText"):
        o = getattr(PD, name)
        setattr(PD, name, (lambda oo: lambda self, t: oo(self, _t(t)))(o))


def _painting() -> None:
    P = QtGui.QPainter
    o_draw = P.drawText

    def draw(self, *a, **k):
        return o_draw(self, *[_t(x) for x in a], **k)
    P.drawText = draw
    for cls in (QtGui.QFontMetrics, QtGui.QFontMetricsF):
        for name in ("horizontalAdvance", "boundingRect", "tightBoundingRect", "size", "elidedText", "width"):
            if hasattr(cls, name):
                o = getattr(cls, name)
                setattr(cls, name, (lambda oo: lambda self, *a, **k: oo(self, *[_t(x) for x in a], **k))(o))
    o_path = QtGui.QPainterPath.addText
    QtGui.QPainterPath.addText = lambda self, *a: o_path(self, *[_t(x) for x in a])


def _qt_translations(lang: str) -> None:
    """Qt's own words (the buttons of the standard boxes, the file dialog, the text editing menu ...)."""
    app = QtCore.QCoreApplication.instance()
    if app is None:
        return
    from PySide6.QtCore import QLibraryInfo, QLocale, QTranslator
    import os
    import sys
    where = [QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)]
    base = getattr(sys, "_MEIPASS", None)
    if base:
        where += [os.path.join(base, "PySide6", "translations"), os.path.join(base, "translations")]
    for name in ("qtbase", "qt"):
        t = QTranslator(app)
        for d in where:
            if d and t.load(QLocale(lang), name, "_", d):
                app.installTranslator(t)
                _keep.append(t)
                break
        else:
            continue
        break


def install(lang: str) -> None:
    """Show the window in ``lang`` (the language comes from the settings: :func:`iyicam.i18n.resolve`)."""
    global _installed
    i18n.set_language(lang)
    if i18n.language() == "en":
        return
    _qt_translations(i18n.language())
    if _installed:
        return
    _installed = True
    W = QtWidgets
    _text_pair(W.QWidget, "setWindowTitle", "windowTitle", "_en_title")
    _text_pair(W.QWidget, "setToolTip", "toolTip", "_en_tip")
    _text_pair(W.QWidget, "setStatusTip", None, "_en_status")
    _text_pair(W.QWidget, "setWhatsThis", None, "_en_whats")
    _text_pair(W.QLabel, "setText", "text", "_en_text")
    _init(W.QLabel, "_en_text")
    _text_pair(W.QAbstractButton, "setText", "text", "_en_text")
    for cls in (W.QPushButton, W.QCheckBox, W.QRadioButton, W.QCommandLinkButton):
        _init(cls, "_en_text")
    _text_pair(W.QGroupBox, "setTitle", "title", "_en_title")
    _init(W.QGroupBox, "_en_title")
    A = QtGui.QAction
    _text_pair(A, "setText", "text", "_en_text")
    _text_pair(A, "setToolTip", "toolTip", "_en_tip")
    _text_pair(A, "setStatusTip", None, "_en_status")
    _text_pair(A, "setIconText", None, "_en_icontext")
    _init(A, "_en_text")
    _text_pair(W.QMenu, "setTitle", "title", "_en_title")

    def set_title(self, t, _o=W.QMenu.setTitle):
        _o(self, t)
        _menu_action_english(self, t)
    W.QMenu.setTitle = set_title
    _init(W.QMenu, "_en_title", after=_menu_action_english)
    for cls in (W.QMenu, W.QMenuBar, W.QToolBar, W.QWidget):
        _adding(cls, "addAction", _mark_action)
    for cls in (W.QMenu, W.QMenuBar):
        _adding(cls, "addMenu", _mark_action)
    _adding(W.QMenu, "addSection", _mark_action)
    _init(W.QDockWidget, "_en_title")
    _init(W.QToolBar, "_en_title")
    _text_pair(W.QLineEdit, "setPlaceholderText", None, "_en_ph")
    _text_pair(W.QTextEdit, "setPlaceholderText", None, "_en_ph")
    _text_pair(W.QPlainTextEdit, "setPlaceholderText", None, "_en_ph")
    _text_pair(W.QAbstractSpinBox, "setSpecialValueText", None, "_en_special")
    for cls in (W.QSpinBox, W.QDoubleSpinBox):
        _text_pair(cls, "setSuffix", None, "_en_suffix")
        _text_pair(cls, "setPrefix", None, "_en_prefix")
    FL = W.QFormLayout
    for name in ("addRow", "insertRow"):
        o = getattr(FL, name)
        setattr(FL, name, (lambda oo: lambda self, *a: oo(self, *[_t(x) for x in a]))(o))
    o_msg = W.QStatusBar.showMessage
    W.QStatusBar.showMessage = lambda self, text, *a: o_msg(self, _t(text), *a)
    o_tip = W.QToolTip.showText
    W.QToolTip.showText = staticmethod(lambda pos, text, *a, **k: o_tip(pos, _t(text), *a, **k))
    _items()
    _combo()
    _list_widget()
    _headers()
    _tabs()
    _dialogs()
    _painting()
