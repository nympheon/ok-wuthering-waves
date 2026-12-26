"""Common spacing and wrapping controls for EchoDesk's scrollable Qt pages."""

from ok.ui.qt.kit.layout import FlowLayout


def compact_page(page, *, nested=False):
    margins = (0, 0, 0, 0) if nested else (24, 18, 24, 18)
    page.vBoxLayout.setContentsMargins(*margins)
    page.vBoxLayout.setSpacing(14)


def compact_card(page, title, widget, stretch=0):
    card = page.add_card(title, widget, stretch)
    card.vBoxLayout.setSpacing(8)
    card.cardLayout.setContentsMargins(16, 12, 16, 12)
    card.cardLayout.setSpacing(8)
    return card


def flow_row(*widgets):
    row = FlowLayout()
    for widget in widgets:
        row.addWidget(widget)
    return row
