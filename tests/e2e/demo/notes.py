"""A small GTK 4 notes window for the README's recordings: a header and a roomy text field, dark.

Usage: notes.py TITLE [--no-im]
"""

import sys

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, Gtk  # noqa: E402

title = sys.argv[1]
CSS = b"""
textview, textview text { font: 17px "Noto Sans"; padding: 22px 26px; background: #1d1f27; color: #e6e8ef; }
headerbar { background: #262935; }
"""


def activate(app):
    Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", True)
    provider = Gtk.CssProvider()
    provider.load_from_data(CSS)
    Gtk.StyleContext.add_provider_for_display(
        Gtk.Widget.get_display(Gtk.Label()), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    window = Gtk.ApplicationWindow(application=app, title=title)
    header = Gtk.HeaderBar()
    header.set_title_widget(Gtk.Label(label=title))
    window.set_titlebar(header)
    view = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR)
    window.set_child(view)
    window.present()
    view.grab_focus()


app = Gtk.Application(application_id="net.arhipov.imtype.notes", flags=Gio.ApplicationFlags.NON_UNIQUE)
app.connect("activate", activate)
app.run([])
