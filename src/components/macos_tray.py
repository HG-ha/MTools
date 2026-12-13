"""Menu bar item hosted by the existing AppKit event loop."""

from AppKit import NSApplication, NSImage, NSMenu, NSMenuItem, NSObject, NSStatusBar, NSVariableStatusItemLength
from Foundation import NSData, NSOperationQueue


class MToolsTrayTarget(NSObject):
    def performAction_(self, sender):
        action = self.actions.get(sender.representedObject())
        if action:
            action()

    def menuNeedsUpdate_(self, menu):
        self.rebuild(menu)

    def restoreWindow_(self, sender):
        self.restore()

    def quitApplication_(self, sender):
        self.quit_app()


class MacMenuBarItem:
    def __init__(self, icon_path, restore, quit_app, on_ready, on_error, menu_provider=None, mcp_running: bool = False):
        self._item = None
        self._target = None
        self._stopped = False
        self.ready = False
        self._window = None
        self._menu = None
        self._menu_provider = menu_provider
        self._icon_path = icon_path
        self._mcp_running = bool(mcp_running)

        def install():
            if self._stopped:
                return
            try:
                self._target = MToolsTrayTarget.alloc().init()
                self._target.restore = restore
                self._target.quit_app = quit_app
                menu = NSMenu.alloc().initWithTitle_("MTools")
                self._menu = menu
                self._target.actions = {}
                self._target.rebuild = self._rebuild_menu
                menu.setDelegate_(self._target)
                menu.setAutoenablesItems_(False)
                self._restore = restore
                self._quit = quit_app
                self._rebuild_menu(menu)
                self._item = NSStatusBar.systemStatusBar().statusItemWithLength_(NSVariableStatusItemLength)
                self._apply_button_icon(self._mcp_running, tooltip="MTools · MCP 运行中" if self._mcp_running else "MTools")
                self._item.setMenu_(menu)
                self.ready = True
                on_ready()
            except Exception as exc:
                self.stop()
                on_error(exc)

        NSOperationQueue.mainQueue().addOperationWithBlock_(install)

    def _apply_button_icon(self, mcp_running: bool, tooltip: str = "MTools") -> None:
        if self._item is None:
            return
        button = self._item.button()
        if button is None:
            return
        image = None
        try:
            from components.tray_menu import compose_tray_icon_png_bytes
            png_bytes = compose_tray_icon_png_bytes(self._icon_path, mcp_running=mcp_running, size=72)
            ns_data = NSData.dataWithBytes_length_(png_bytes, len(png_bytes))
            if ns_data is not None:
                image = NSImage.alloc().initWithData_(ns_data)
        except Exception:
            image = None
        if image is None and self._icon_path:
            image = NSImage.alloc().initWithContentsOfFile_(self._icon_path)
        if image:
            image.setSize_((18, 18))
            button.setImage_(image)
        else:
            button.setTitle_("M●" if mcp_running else "M")
        button.setToolTip_(tooltip)
        button.setAccessibilityLabel_(tooltip)

    def set_mcp_running(self, running: bool, tooltip: str = "MTools") -> None:
        self._mcp_running = bool(running)

        def _upd():
            if not self._stopped and self._item is not None:
                self._apply_button_icon(self._mcp_running, tooltip=tooltip)

        NSOperationQueue.mainQueue().addOperationWithBlock_(_upd)

    def _rebuild_menu(self, menu):
        from components.tray_menu import TrayAction
        entries = self._menu_provider() if self._menu_provider else [
            TrayAction("show", "显示窗口", self._restore), TrayAction("quit", "退出应用", self._quit)]
        menu.removeAllItems()
        self._target.actions = {}
        for entry in entries:
            if entry is None:
                menu.addItem_(NSMenuItem.separatorItem())
                continue
            action = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(entry.label, "performAction:" if entry.action else None, "")
            action.setTarget_(self._target)
            action.setRepresentedObject_(entry.key)
            action.setEnabled_(entry.enabled)
            if entry.checked is not None:
                action.setState_(1 if entry.checked else 0)
            self._target.actions[entry.key] = entry.action
            menu.addItem_(action)

    def refresh_menu(self):
        def refresh():
            if self.ready and self._menu is not None:
                self._rebuild_menu(self._menu)
        NSOperationQueue.mainQueue().addOperationWithBlock_(refresh)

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
                self._item = self._target = self._menu = None

        NSOperationQueue.mainQueue().addOperationWithBlock_(remove)
