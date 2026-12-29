"""Marshal tray callbacks to Tk via the application's queue."""
import threading
import pystray
from PIL import Image
from appearance import ICON


class Tray:
    def __init__(self, events, names):
        def send(action):
            def callback(icon, item):
                events.put(("tray", action, 0))
            return callback

        items = [pystray.MenuItem("显示主窗口", send("show"), default=True)]
        if names:
            menu = pystray.Menu(*(pystray.MenuItem(name, send("switch:" + name)) for name in names))
            items.append(pystray.MenuItem("切换方案", menu))
        items.append(pystray.MenuItem("退出程序", send("quit")))
        with Image.open(ICON) as image:
            bitmap = image.copy()
        self.closed = False
        self.icon = pystray.Icon("AutoClicker", bitmap, "连点器 · 已停止", pystray.Menu(*items))
        self.ready = False

        def setup(icon):
            icon.visible = True
            self.ready = True
            if self.closed:
                icon.stop()
            else:
                events.put(("tray", self, 0))

        threading.Thread(target=self.icon.run, args=(setup,), daemon=True).start()

    def close(self):
        self.closed = True
        if self.ready:
            self.icon.stop()
