"""A small AppKit window in its own process: ``python window_app.py <title> <file for the field's text>``.

Save writes the field's text to the file, so the file proves that a press and a typed text arrived.
"""

from __future__ import annotations

import sys
from pathlib import Path

import AppKit
import objc
from Foundation import NSMakeRect, NSObject, NSTimer

LIFETIME_S = 180


class Controller(NSObject):
    @objc.IBAction
    def save_(self, sender):
        Path(self.marker).write_text(str(self.field.stringValue()), encoding="utf-8")

    def applicationShouldTerminateAfterLastWindowClosed_(self, app):
        return True


def button(controller, title: str, x: int, enabled: bool = True):
    made = AppKit.NSButton.buttonWithTitle_target_action_(title, controller, "save:")
    made.setFrame_(NSMakeRect(x, 20, 120, 32))
    made.setEnabled_(enabled)
    return made


def main(title: str, marker: str) -> None:
    app = AppKit.NSApplication.sharedApplication()
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyRegular)
    controller = Controller.alloc().init()
    controller.marker = marker
    app.setDelegate_(controller)
    style = AppKit.NSWindowStyleMaskTitled | AppKit.NSWindowStyleMaskClosable
    window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
        NSMakeRect(200, 300, 420, 240), style, AppKit.NSBackingStoreBuffered, False
    )
    window.setReleasedWhenClosed_(False)
    window.setTitle_(title)
    controller.field = AppKit.NSTextField.alloc().initWithFrame_(NSMakeRect(20, 190, 300, 24))
    controller.field.setAccessibilityLabel_("Field")
    notes = AppKit.NSTextView.alloc().initWithFrame_(NSMakeRect(20, 70, 300, 100))
    notes.setString_("read only")
    notes.setEditable_(False)
    notes.setAccessibilityLabel_("Notes")
    views = [controller.field, notes, button(controller, "Save", 20), button(controller, "Off", 160, enabled=False)]
    for view in views:
        window.contentView().addSubview_(view)
    window.setLevel_(AppKit.NSFloatingWindowLevel)
    window.makeKeyAndOrderFront_(None)
    app.activateIgnoringOtherApps_(True)
    NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(LIFETIME_S, app, "terminate:", None, False)
    app.run()


if __name__ == "__main__":
    main(*sys.argv[1:3])
