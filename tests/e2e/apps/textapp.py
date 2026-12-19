"""A window with one multi-line text field, in GTK 3, GTK 4 or Qt 6. It writes what the field holds to OUT on every
change, and creates READY once the field has keyboard focus, so a test types only into a window that takes it.

Usage: textapp.py gtk3|gtk4|qt6 OUT READY
"""

import sys

toolkit, out, ready = sys.argv[1:4]


def save(text):
    with open(out, "w") as f:
        f.write(text)


def mark_ready():
    open(ready, "w").close()


if toolkit in ("gtk3", "gtk4"):
    import gi

    gi.require_version("Gtk", "3.0" if toolkit == "gtk3" else "4.0")
    from gi.repository import Gio, GLib, Gtk

    def build(window):
        view = Gtk.TextView()
        buffer = view.get_buffer()
        buffer.connect(
            "changed", lambda b: save(b.get_text(b.get_start_iter(), b.get_end_iter(), False))
        )
        # Ready once the window is the active one and the field has focus
        def check(*_):
            if window.is_active() and view.has_focus():
                mark_ready()
        window.connect("notify::is-active", check)
        view.connect("notify::has-focus", check)
        GLib.idle_add(check)
        return view

    if toolkit == "gtk3":
        window = Gtk.Window(title="imtype-test")
        view = build(window)
        window.add(view)
        window.connect("destroy", Gtk.main_quit)
        window.show_all()
        view.grab_focus()
        Gtk.main()
    else:
        app = Gtk.Application(application_id="net.arhipov.imtype.test", flags=Gio.ApplicationFlags.NON_UNIQUE)

        def activate(app):
            window = Gtk.ApplicationWindow(application=app, title="imtype-test")
            view = build(window)
            window.set_child(view)
            window.present()
            view.grab_focus()

        app.connect("activate", activate)
        app.run([])
else:
    from PySide6.QtWidgets import QApplication, QPlainTextEdit

    class Edit(QPlainTextEdit):
        def focusInEvent(self, event):
            super().focusInEvent(event)
            mark_ready()

    app = QApplication([])
    edit = Edit()
    edit.setWindowTitle("imtype-test")
    edit.textChanged.connect(lambda: save(edit.toPlainText()))
    edit.show()
    edit.activateWindow()
    edit.setFocus()
    app.exec()
