"""A GTK 4 window with one multi-line text field, which writes what the field holds to a file on every change."""
import sys

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402

out = sys.argv[1]


def activate(app):
    window = Gtk.ApplicationWindow(application=app, title="imtype-gtk")
    view = Gtk.TextView()
    buffer = view.get_buffer()

    def changed(_):
        with open(out, "w") as f:
            f.write(buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False))

    buffer.connect("changed", changed)
    window.set_child(view)
    window.present()
    view.grab_focus()


app = Gtk.Application(application_id="net.arhipov.imtype.lab")
app.connect("activate", activate)
app.run([])
