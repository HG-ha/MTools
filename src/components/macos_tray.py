"""Menu bar item hosted by the existing AppKit event loop."""

from AppKit import NSApplication, NSImage, NSMenu, NSMenuItem, NSObject, NSStatusBar, NSVariableStatusItemLength
from Foundation import NSOperationQueue


class MToolsTrayTarget(NSObject):
    def restoreWindow_(self, sender):
        self.restore()

    def quitApplication_(self, sender):
        self.quit_app()


class MacMenuBarItem:
    def __init__(self, icon_path, restore, quit_app, on_ready, on_error):
        self._item = None
        self._target = None
        self._stopped = False
        self.ready = False
        self._window = None

        def install():
            if self._stopped:
                return
            try:
                self._target = MToolsTrayTarget.alloc().init()
                self._target.restore = restore
                self._target.quit_app = quit_app
                menu = NSMenu.alloc().initWithTitle_("MTools")
                for label, selector in (("显示窗口", "restoreWindow:"), ("退出应用", "quitApplication:")):
                    action = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(label, selector, "")
                    action.setTarget_(self._target)
                    menu.addItem_(action)
                self._item = NSStatusBar.systemStatusBar().statusItemWithLength_(NSVariableStatusItemLength)
                button = self._item.button()
                image = NSImage.alloc().initWithContentsOfFile_(icon_path)
                if image:
                    image.setSize_((18, 18))
                    button.setImage_(image)
                else:
                    button.setTitle_("M")
                button.setToolTip_("MTools")
                button.setAccessibilityLabel_("MTools")
                self._item.setMenu_(menu)
                self.ready = True
                on_ready()
            except Exception as exc:
                self.stop()
                on_error(exc)

        NSOperationQueue.mainQueue().addOperationWithBlock_(install)

    def hide_window(self, fallback):
        def hide():
            app = NSApplication.sharedApplication()
            self._window = app.mainWindow() or app.keyWindow() or self._window
            if self._window is None:
                fallback()
                return
            app.hide_(None)

        NSOperationQueue.mainQueue().addOperationWithBlock_(hide)

    def show_window(self, fallback):
        def show():
            if self._window is None:
                fallback()
                return
            app = NSApplication.sharedApplication()
            app.unhide_(None)
            if self._window.isMiniaturized():
                self._window.deminiaturize_(None)
            self._window.makeKeyAndOrderFront_(None)
            app.activateIgnoringOtherApps_(True)

        NSOperationQueue.mainQueue().addOperationWithBlock_(show)

    def stop(self):
        self.ready = False
        self._stopped = True

        def remove():
            if self._item is not None:
                NSStatusBar.systemStatusBar().removeStatusItem_(self._item)
                self._item = self._target = None

        NSOperationQueue.mainQueue().addOperationWithBlock_(remove)
